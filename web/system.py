"""Section Système : état de la machine (lu dans /proc, sans dépendance) et erreurs récentes du journal."""
from __future__ import annotations

import logging
import shutil
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from runlog import Incident, Run, RunLog, incidents

log = logging.getLogger(__name__)
STARTED = time.time()   # démarrage du processus du bot


@dataclass(frozen=True)
class Machine:
    mem_total_mb: int | None
    mem_used_mb: int | None
    swap_total_mb: int | None
    swap_used_mb: int | None
    load1: float | None
    uptime_s: int | None
    bot_rss_mb: int | None
    bot_uptime_s: int
    disk_total_gb: float
    disk_used_gb: float


def _kb_fields(path: Path) -> dict[str, int]:
    out: dict[str, int] = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            key, _, rest = line.partition(":")
            parts = rest.split()
            if parts and parts[0].isdigit():
                out[key.strip()] = int(parts[0])
    except OSError:
        pass
    return out


def _first_float(path: Path) -> float | None:
    try:
        return float(path.read_text(encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        return None


def _mb(kb: int) -> int:
    return round(kb / 1024)


def machine(proc: Path = Path("/proc"), disk_path: str = "/") -> Machine:
    """Valeurs illisibles (Windows, conteneur) : None, jamais d'exception."""
    mem = _kb_fields(proc / "meminfo")
    total, avail = mem.get("MemTotal"), mem.get("MemAvailable")
    swap_total, swap_free = mem.get("SwapTotal"), mem.get("SwapFree")
    up = _first_float(proc / "uptime")
    rss = _kb_fields(proc / "self" / "status").get("VmRSS")
    du = shutil.disk_usage(disk_path)
    return Machine(
        mem_total_mb=_mb(total) if total is not None else None,
        mem_used_mb=_mb(total - avail) if total is not None and avail is not None else None,
        swap_total_mb=_mb(swap_total) if swap_total is not None else None,
        swap_used_mb=_mb(swap_total - swap_free) if swap_total is not None and swap_free is not None else None,
        load1=_first_float(proc / "loadavg"),
        uptime_s=int(up) if up is not None else None,
        bot_rss_mb=_mb(rss) if rss is not None else None,
        bot_uptime_s=int(time.time() - STARTED),
        disk_total_gb=round(du.total / 1e9, 1),
        disk_used_gb=round(du.used / 1e9, 1))


@dataclass
class ErrorEntry:
    logger: str
    level: str
    message: str
    count: int
    first: float
    last: float
    trace: str = ""


class ErrorLog(logging.Handler):
    """Garde en mémoire les derniers messages WARNING+ ; un même message est compté, pas répété."""

    def __init__(self, limit: int = 50) -> None:
        super().__init__(level=logging.WARNING)
        self.limit = limit
        self._items: OrderedDict[tuple[str, str], ErrorEntry] = OrderedDict()
        self._mutex = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = record.getMessage()[:200]
        except Exception:  # noqa: BLE001 - un message mal formé ne doit pas casser la journalisation
            msg = str(record.msg)[:200]
        trace = ""
        try:
            if record.exc_text:
                trace = record.exc_text
            elif record.exc_info and record.exc_info[0] is not None:
                trace = logging.Formatter().formatException(record.exc_info)
        except Exception:  # noqa: BLE001
            trace = ""
        key = (record.name, msg)
        with self._mutex:
            e = self._items.pop(key, None)
            if e is None:
                e = ErrorEntry(record.name, record.levelname, msg, 0, record.created, record.created)
            e.count += 1
            e.last = record.created
            if trace:
                e.trace = trace[-3000:]
            self._items[key] = e
            while len(self._items) > self.limit:
                self._items.popitem(last=False)

    def entries(self) -> list[ErrorEntry]:
        with self._mutex:
            return list(reversed(self._items.values()))   # la plus récemment vue d'abord (l'ordre d'insertion = récence)


@dataclass(frozen=True)
class ServiceRow:
    key: str
    label: str
    state: str                      # "ko" | "ok" | "idle" (aucun passage encore)
    reason: str                     # raison en clair de la panne, "" si ok
    since: datetime | None          # début de la panne en cours
    fails: int
    last_run: Run | None
    last_ok: datetime | None
    next_run: datetime | None
    history: list[bool]             # 24 derniers passages, du plus ancien au plus récent
    trace: str                      # trace du dernier échec, "" sinon
    can_run: bool                   # le planificateur connaît ce service (bouton « Relancer »)
    history_at: list[datetime] = field(default_factory=list)   # heure de chaque passage de `history`, même ordre


@dataclass(frozen=True)
class SystemView:
    headline: str
    services: list[ServiceRow]      # en panne d'abord, puis par libellé
    incidents: list[Incident]       # 7 derniers jours, le plus récent d'abord, 20 au plus
    errors: list[ErrorEntry]        # 20 au plus
    machine: Machine
    quota: str


def _headline(failing: list[str]) -> str:
    if not failing:
        return "Tout fonctionne."
    names = ", ".join(failing)
    return f"1 service en panne : {names}." if len(failing) == 1 else f"{len(failing)} services en panne : {names}."


def system_view(components: list, runlog: RunLog | None, next_runs: dict[str, datetime | None],
                errors: ErrorLog, machine: Machine, quota: str, now: datetime) -> SystemView:
    last: dict[str, Run] = {}
    if runlog is not None:
        try:
            last = runlog.last()
        except Exception:  # noqa: BLE001 - un journal illisible ne doit pas emporter la page
            log.warning("journal des passages illisible : page Système sans historique", exc_info=True)
            runlog = None
    rows: list[ServiceRow] = []
    all_runs: list[Run] = []
    for c in components:
        runs: list[Run] = []
        if runlog is not None:
            try:
                runs = runlog.recent(c.component, 200)   # le plus récent d'abord
            except Exception:  # noqa: BLE001
                log.warning("journal des passages illisible : page Système sans historique", exc_info=True)
                runlog, last = None, {}
        all_runs += runs
        last_run = last.get(c.component) or (runs[0] if runs else None)
        # la santé et le journal peuvent désigner des clés différentes (erreur Google, IA : describe() aiguille
        # l'échec ailleurs) : un dernier passage en échec suffit à mettre la ligne en panne
        last_failed = last_run is not None and not last_run.ok
        ko = not c.ok or last_failed
        since = trace = None
        fails = c.fails
        reason = ""
        if ko:
            opened = next((i for i in incidents(runs) if i.end is None), None)
            since = opened.start if opened else None
            fails = max(c.fails, opened.fails if opened else 0)
            trace = next((r.trace for r in runs if not r.ok), "")
            reason = ((last_run.error if last_failed else "") or c.last_error or "")
        rows.append(ServiceRow(
            key=c.component, label=c.label,
            state="ko" if ko else ("ok" if runs or c.component in last or c.last_ok else "idle"),
            reason=reason, since=since, fails=fails,
            last_run=last_run, last_ok=c.last_ok,
            next_run=next_runs.get(c.component), history=[r.ok for r in reversed(runs[:24])],
            trace=trace or "", can_run=c.component in next_runs,
            history_at=[r.started for r in reversed(runs[:24])]))
    rows.sort(key=lambda r: (r.state != "ko", r.label.lower()))
    cutoff = now - timedelta(days=7)
    recent = [i for i in incidents(all_runs) if i.end is None or i.start >= cutoff][:20]
    failing = [r.label for r in rows if r.state == "ko"]
    return SystemView(_headline(failing), rows, recent, errors.entries()[:20], machine, quota)

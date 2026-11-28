"""Journal des passages des tâches de fond : durée, résultat ou erreur détaillée, gardés quelques jours."""
from __future__ import annotations

import logging
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from health import TZ

log = logging.getLogger("runlog")


@dataclass(frozen=True)
class Run:
    component: str
    started: datetime
    seconds: float
    ok: bool
    result: str = ""      # résumé du retour : int -> "3", str -> 80 premiers caractères, sinon ""
    error: str = ""       # raison en clair
    trace: str = ""       # traceback, 4 000 derniers caractères


@dataclass(frozen=True)
class Incident:
    component: str
    start: datetime
    end: datetime | None   # None = en cours
    fails: int
    reason: str


def _utc(dt: datetime) -> datetime:
    return (dt if dt.tzinfo else dt.replace(tzinfo=TZ)).astimezone(timezone.utc)


class RunLog:
    def __init__(self, path: Path = Path("data") / "runs.sqlite", keep_days: int = 7) -> None:
        self.keep = timedelta(days=keep_days)
        self._lock = threading.Lock()
        self._last_purge: datetime | None = None
        self._last_warn: datetime | None = None
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        with self._lock:
            self._db.execute("CREATE TABLE IF NOT EXISTS runs(component TEXT NOT NULL, started TEXT NOT NULL, "
                             "seconds REAL, ok INTEGER, result TEXT, error TEXT, trace TEXT)")
            self._db.execute("CREATE INDEX IF NOT EXISTS runs_started ON runs(started)")
            self._db.commit()

    def record(self, run: Run) -> None:
        try:
            with self._lock:
                self._db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?,?)",
                                 (run.component, _utc(run.started).isoformat(), run.seconds, int(run.ok),
                                  run.result, run.error, run.trace[-4000:]))
                now = datetime.now(timezone.utc)
                if self._last_purge is None or now - self._last_purge >= timedelta(hours=1):
                    self._db.execute("DELETE FROM runs WHERE started < ?", ((now - self.keep).isoformat(),))
                    self._last_purge = now
                self._db.commit()
        except Exception:  # noqa: BLE001 - le journal ne doit jamais gêner une tâche
            now = datetime.now(timezone.utc)
            if self._last_warn is None or now - self._last_warn >= timedelta(hours=1):   # une fois par heure
                self._last_warn = now
                log.warning("journal des passages : %s non enregistré", run.component, exc_info=True)

    @staticmethod
    def _row(r: tuple) -> Run:
        return Run(r[0], datetime.fromisoformat(r[1]).astimezone(TZ), r[2], bool(r[3]), r[4] or "", r[5] or "", r[6] or "")

    def recent(self, component: str | None = None, limit: int = 50) -> list[Run]:
        sql, args = "SELECT component,started,seconds,ok,result,error,trace FROM runs", []
        if component:
            sql, args = sql + " WHERE component=?", [component]
        with self._lock:
            rows = self._db.execute(sql + " ORDER BY started DESC LIMIT ?", args + [limit]).fetchall()
        return [self._row(r) for r in rows]

    def last(self) -> dict[str, Run]:
        with self._lock:
            rows = self._db.execute(
                "SELECT component,started,seconds,ok,result,error,trace FROM runs r WHERE started = "
                "(SELECT MAX(started) FROM runs WHERE component=r.component) GROUP BY component").fetchall()
        return {r[0]: self._row(r) for r in rows}


def incidents(runs: list[Run]) -> list[Incident]:
    """Échecs consécutifs d'un même service = un incident, clos par le succès suivant."""
    out: list[Incident] = []
    open_: dict[str, list] = {}   # service -> [début, nombre d'échecs, raison]
    for run in sorted(runs, key=lambda r: _utc(r.started)):
        cur = open_.get(run.component)
        if not run.ok:
            if cur is None:
                open_[run.component] = [run.started, 1, run.error]
            else:
                cur[1] += 1
        elif cur is not None:
            out.append(Incident(run.component, cur[0], run.started, cur[1], cur[2]))
            del open_[run.component]
    out += [Incident(c, s, None, n, why) for c, (s, n, why) in open_.items()]
    return sorted(out, key=lambda i: _utc(i.start), reverse=True)


def open_runlog(path: Path = Path("data") / "runs.sqlite") -> RunLog | None:
    """Ouvre le journal ; s'il est inutilisable, None (les tâches tournent quand même, sans journal)."""
    try:
        return RunLog(path)
    except Exception:  # noqa: BLE001
        import logging
        logging.getLogger("runlog").warning("journal des passages indisponible", exc_info=True)
        return None

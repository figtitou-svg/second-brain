"""Accueil « tableau de bord » : ce qui demande l'attention (alertes, À voir, rappel à l'ordre) et la semaine
en un coup d'œil. Fonctions pures autant que possible : elles reçoivent ce que l'accueil a déjà calculé."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from coach import fmt

CAROUSEL_MESSAGES = 8
CAROUSEL_NOTES = 4
NOTES_HOURS = 48
ALERT_FAILS = 2              # un composant n'est signalé qu'après 2 échecs de suite (une panne passagère se tait)


@dataclass(frozen=True)
class Alert:
    label: str
    why: str


def alerts(components) -> list[Alert]:
    """Composants en panne (santé du bot), pour le bandeau rouge de l'accueil."""
    out = []
    for c in components or []:
        if not c.ok and (c.fails >= ALERT_FAILS or c.component == "google_auth"):
            out.append(Alert(c.label, (c.last_error or "").strip()[:160]))
    return out


@dataclass(frozen=True)
class VCard:
    """Une carte du carrousel « À voir » : message du bot non lu, ou note récente."""
    kind: str            # msg | note
    icon: str
    title: str
    sub: str
    href: str
    ref: str = ""        # id du message (marquage lu)
    unread: bool = False


def carousel(feed_items, notes: list[dict], now: datetime) -> list[VCard]:
    cards = [VCard("msg", i.icon, i.title, f"{i.label} · {fmt.when(i.at)}", "/a-voir", str(i.id), True)
             for i in feed_items[:CAROUSEL_MESSAGES]]
    since = now - timedelta(hours=NOTES_HOURS)
    kept = 0
    for d in notes or []:
        at = d.get("created_at")
        if not isinstance(at, datetime):
            continue
        if at.tzinfo is None:
            at = at.replace(tzinfo=now.tzinfo)
        if at < since:
            continue
        doc_id = str(d.get("id", ""))
        cards.append(VCard("note", "🗒️", (d.get("title") or "Note").strip()[:80], f"Note · {fmt.when(at)}",
                           "/notes/" + doc_id.replace("/", "%2F")))
        kept += 1
        if kept >= CAROUSEL_NOTES:
            break
    return cards


@dataclass(frozen=True)
class DayLoad:
    day: date
    label: str           # « lun. »
    num: int             # 27
    minutes: int         # occupé dans la plage du jour
    pct: int             # 0..100
    today: bool


def day_load(day: date, today: date, window: tuple[datetime, datetime],
             busy: list[tuple[datetime, datetime]]) -> DayLoad:
    """Part occupée de la plage du jour (chevauchements fusionnés)."""
    ws, we = window
    spans = sorted((max(s, ws), min(e, we)) for s, e in busy if e > ws and s < we)
    total, cur_s, cur_e = 0.0, None, None
    for s, e in spans:
        if cur_e is None or s > cur_e:
            if cur_e is not None:
                total += (cur_e - cur_s).total_seconds()
            cur_s, cur_e = s, e
        else:
            cur_e = max(cur_e, e)
    if cur_e is not None:
        total += (cur_e - cur_s).total_seconds()
    span = max((we - ws).total_seconds(), 1)
    return DayLoad(day, fmt.day_short(ws).split(" ")[0], day.day, int(total // 60), min(100, round(total * 100 / span)),
                   day == today)


@dataclass(frozen=True)
class Nudge:
    """Rappel à l'ordre : une phrase du coach et au plus deux actions (bouton du bot ou lien)."""
    text: str
    tone: str = "warn"                       # warn | push | calm
    buttons: list[tuple[str, str]] = field(default_factory=list)   # (libellé, callback du bot)
    link: tuple[str, str] | None = None                            # (libellé, adresse)


def pick_nudge(now: datetime, score, rings, focus, blocks_left_today: int) -> Nudge | None:
    """La chose la plus pressante, dans cet ordre : tâche en retard, projet qui stagne, série en jeu le soir,
    semaine où l'on repousse plus qu'on ne tient, tâche repoussée plusieurs fois."""
    slipping = list(getattr(score, "slipping", []) or [])
    late = next((s for s in slipping if s.why.startswith("en retard")), None)
    if late:
        return Nudge(f"« {late.title} » est {late.why}. On s'y met 25 minutes maintenant ?", "warn",
                     [("Maintenant", f"nudgego:{late.task_id}"), ("Demain", f"tpo:{late.task_id}")])
    stalled = next((r for r in rings or [] if r.alert), None)
    if stalled:
        line = (stalled.alert_line or "il n'avance plus").rstrip(".")
        return Nudge(f"{stalled.name} : {line}.", "warn", link=("Voir le projet", f"/projets/{stalled.project_id}"))
    streak = getattr(score, "streak", 0) or 0
    if streak > 0 and now.hour >= 18 and blocks_left_today > 0 and focus:
        return Nudge(f"Ta série de {streak} jour{'s' if streak > 1 else ''} est en jeu : "
                     f"tiens encore ton prochain bloc aujourd'hui.", "push",
                     [("Je m'y mets", f"nudgego:{focus[0].task_id}")])
    kept, pushed = getattr(score, "kept", 0) or 0, getattr(score, "pushed", 0) or 0
    if pushed >= 3 and pushed > kept:
        return Nudge(f"Cette semaine : {pushed} blocs repoussés pour {kept} tenu{'s' if kept > 1 else ''}. "
                     f"Garde au moins le prochain, même court.", "push",
                     [("Je m'y mets", f"nudgego:{focus[0].task_id}")] if focus else [])
    again = next((s for s in slipping if s.why.startswith("repoussée")), None)
    if again:
        return Nudge(f"« {again.title} » a été {again.why}. La couper en plus petit, ou la faire demain matin ?",
                     "calm", [("Demain", f"tpo:{again.task_id}")],
                     link=("Ouvrir la tâche", f"/taches/{again.task_id}"))
    return None


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def greeting(now: datetime) -> str:
    h = now.hour
    return "Bonjour" if 5 <= h < 12 else "Bon après-midi" if h < 18 else "Bonsoir" if h < 23 else "Bonne nuit"


def jarvis_line(home, alerts) -> str:
    """La phrase de Jarvis en tête de l'accueil : ce qui compte maintenant, en une phrase simple."""
    parts: list[str] = []
    if alerts:
        parts.append(f"{alerts[0].label} est en panne")
    c = getattr(home, "now_card", None)
    if c is not None and c.current:
        parts.append(f"tu es sur « {c.title} » encore {_plural(c.minutes_left, 'minute', 'minutes')}")
    elif c is not None and c.start.astimezone(home.now.tzinfo).date() == home.now.date():
        parts.append(f"prochain créneau : « {c.title} » à {c.start.astimezone(home.now.tzinfo):%Hh%M}")
    left = getattr(home, "left_today", 0) or 0
    if left > (1 if c is not None else 0):
        parts.append(f"{_plural(left, 'bloc reste', 'blocs restent')} aujourd'hui")
    if getattr(home, "review", None) is not None:
        parts.append("c'est l'heure de la revue du soir")
    unread = getattr(home, "unread", 0) or 0
    if unread:
        parts.append(f"{_plural(unread, 'message', 'messages')} à voir")
    head = greeting(home.now)
    if not parts:
        return f"{head}. Rien ne presse : c'est le moment d'avancer sur ta priorité."
    body = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " et " + parts[-1]
    return f"{head}. {body[0].upper()}{body[1:]}."

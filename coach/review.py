"""Revue du soir (à partir de 21 h) : répondre aux blocs du jour restés sans réponse, choisir la priorité de
demain, puis « Terminé ». Une carte en haut de l'accueil du site, et un message court à 21 h."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time

from coach import fmt, work_quota

START = time(21, 0)
CHOICES = 3


def key(day) -> str:
    return f"review:{day.isoformat()}"


@dataclass(frozen=True)
class PendingBlock:
    block_id: str
    title: str
    start: datetime
    color: str


@dataclass(frozen=True)
class Review:
    pending: list[PendingBlock]
    choices: list          # web.data.FocusTile : les premières priorités


def is_time(now: datetime) -> bool:
    return now.time() >= START


def build(db, now: datetime, color_of, choices: list) -> Review | None:
    """La carte de la revue, ou None (avant 21 h, ou déjà faite aujourd'hui)."""
    if not is_time(now) or db.has_notification(key(now.date())):
        return None
    tasks = {t.id: t for t in db.list_tasks()}
    pending = []
    for b in sorted(db.list_blocks(open_only=True), key=lambda b: b.start):
        t = tasks.get(b.task_id)
        if t is None or work_quota.is_quota(t) or t.status in ("done", "dropped"):
            continue
        local = b.start.astimezone(now.tzinfo)
        if local.date() == now.date() and b.end <= now:
            pending.append(PendingBlock(b.id, t.title, local, color_of(t.project_id)))
    return Review(pending, list(choices)[:CHOICES])


def done(db, now: datetime) -> str:
    db.claim_notification(key(now.date()))
    return "🌙 Revue faite. Bonne soirée !"


def pick(db, sched, task_id: str) -> str:
    """⭐ Priorité de demain : la tâche passe en tête (importance maximale) et elle est placée demain."""
    t = db.get_task(task_id)
    if t is None or t.status in ("done", "dropped"):
        return "Tâche introuvable (déjà faite ?)."
    db.set_task_boost(task_id, 2)
    placed = sched.postpone_task(task_id, "tomorrow")
    return f"⭐ <b>{fmt.esc(t.title)}</b> sera ta priorité de demain.\n{placed}"


def ping(db, now: datetime, notify, url: str | None) -> bool:
    """À 21 h, une fois par jour : un message court qui renvoie vers la carte du site."""
    if not is_time(now) or db.has_notification(key(now.date())):
        return False
    if not db.claim_notification(f"reviewping:{now.date().isoformat()}"):
        return False
    link = f' <a href="{url}/">Ouvrir le site</a>' if url else ""
    notify(f"🌙 <b>Revue du soir</b> : 2 minutes pour clore la journée et choisir la priorité de demain.{link}", None)
    return True

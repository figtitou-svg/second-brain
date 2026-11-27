"""Fil « À voir » : les messages du bot en cartes (type, titre, lu ou non), les plus récents d'abord."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from coach import fmt
from web import shorten

# (type, icône, libellé) — l'ordre compte : le premier motif trouvé au début du message l'emporte
KINDS = (
    ("alerte", "⚠️", "Alerte", ("⚠️", "🔴", "🟠", "🛑", "❌")),
    ("rappel", "⏰", "Rappel", ("⏰", "🎯", "🔥")),
    ("agenda", "📅", "Agenda", ("📅", "🔀", "🗓")),
    ("info", "📌", "Info", ("📌", "ℹ️", "📧", "📥", "📁", "🔄")),
    ("bilan", "📊", "Bilan", ("☀️", "📊", "🌙", "🏁", "✅")),
)
OTHER = ("autre", "💬", "Message")
WINDOW_DAYS = 30


def kind_of(text: str) -> tuple[str, str, str]:
    head = (text or "").lstrip()[:12]
    for key, icon, label, marks in KINDS:
        if any(head.startswith(m) for m in marks):
            return key, icon, label
    return OTHER


@dataclass(frozen=True)
class FeedItem:
    id: int
    at: datetime
    kind: str
    icon: str
    label: str
    title: str
    text: str
    buttons: list
    read: bool
    delivered: bool

    @property
    def when(self) -> str:
        return fmt.when(self.at)


def _item(n, tz) -> FeedItem:
    key, icon, label = kind_of(n.text)
    title = shorten.title_of(n.text)
    for mark in (icon, *next((k[3] for k in KINDS if k[0] == key), ())):
        if title.startswith(mark):
            title = title[len(mark):].strip()
            break
    return FeedItem(n.id, n.sent_at.astimezone(tz), key, icon, label, title or label, n.text, n.buttons,
                    n.read, n.delivered)


def items(db, tz, now: datetime, limit: int = 150, unread_only: bool = False) -> list[FeedItem]:
    out = [_item(n, tz) for n in db.list_notifications(limit, now - timedelta(days=WINDOW_DAYS))]
    return [i for i in out if not i.read] if unread_only else out


def unread(db, now: datetime) -> int:
    return db.unread_notifications(now - timedelta(days=WINDOW_DAYS))

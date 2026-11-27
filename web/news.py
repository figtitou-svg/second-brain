"""Actus de l'accueil : quelques titres de flux RSS/Atom publics (tech, monde), relus en tâche de fond.

L'accueil ne fait jamais de lecture réseau : il prend la dernière valeur connue (`NewsCache.get`). `refresh` est
appelé par la tâche de fond toutes les heures ; une source en panne garde ses anciens titres."""
from __future__ import annotations

import logging
import os
import threading
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Callable

log = logging.getLogger("web.news")

DEFAULT_FEEDS = (("Tech", "https://www.numerama.com/feed/"),
                 ("Monde", "https://www.lemonde.fr/international/rss_full.xml"))
PER_FEED = 3
MAX_BYTES = 2_000_000
TIMEOUT = 10
AGENT = "Mozilla/5.0 (compatible; SecondBrainReader/1.0)"
ATOM = "{http://www.w3.org/2005/Atom}"


@dataclass(frozen=True)
class Item:
    title: str
    url: str
    at: datetime | None = None
    age: str = ""


@dataclass(frozen=True)
class Feed:
    name: str
    items: list[Item]


def feeds_from_env(env: dict | None = None) -> list[tuple[str, str]]:
    """`NEWS_FEEDS="Nom|url,Nom|url"` ; vide ou absent : les flux par défaut ; « off » : aucun."""
    env = os.environ if env is None else env
    raw = (env.get("NEWS_FEEDS") or "").strip()
    if not raw:
        return list(DEFAULT_FEEDS)
    if raw.lower() in ("off", "non", "0", "false"):
        return []
    out = []
    for part in raw.split(","):
        name, _, url = part.partition("|")
        if url.strip().startswith(("http://", "https://")):
            out.append((name.strip() or "Actus", url.strip()))
    return out


def _date(text: str | None) -> datetime | None:
    if not text:
        return None
    text = text.strip()
    try:
        d = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _safe_url(url: str | None) -> str | None:
    url = (url or "").strip()
    return url if url.startswith(("https://", "http://")) else None


def parse(xml_bytes: bytes, limit: int = PER_FEED) -> list[Item]:
    """Titres d'un flux RSS 2.0 ou Atom (les plus récents d'abord, tels que la source les donne)."""
    root = ET.fromstring(xml_bytes)
    out: list[Item] = []
    for it in root.iter("item"):
        title, url = (it.findtext("title") or "").strip(), _safe_url(it.findtext("link"))
        if title and url:
            out.append(Item(" ".join(title.split())[:160], url, _date(it.findtext("pubDate"))))
        if len(out) >= limit:
            return out
    for e in root.iter(f"{ATOM}entry"):
        title = (e.findtext(f"{ATOM}title") or "").strip()
        link = next((l.get("href") for l in e.findall(f"{ATOM}link") if l.get("rel") in (None, "alternate")), None)
        url = _safe_url(link)
        if title and url:
            out.append(Item(" ".join(title.split())[:160], url,
                            _date(e.findtext(f"{ATOM}updated") or e.findtext(f"{ATOM}published"))))
        if len(out) >= limit:
            break
    return out


def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": "application/rss+xml, application/xml"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:     # noqa: S310 - adresses http(s) fixées par la config
        return r.read(MAX_BYTES)


def age(at: datetime | None, now: datetime) -> str:
    if at is None:
        return ""
    mins = int((now - at).total_seconds() // 60)
    if mins < 0:
        return ""
    if mins < 60:
        return f"il y a {max(mins, 1)} min"
    if mins < 48 * 60:
        return f"il y a {mins // 60} h"
    return f"il y a {mins // 1440} j"


class NewsCache:
    def __init__(self, feeds: list[tuple[str, str]] | None = None, fetcher: Callable[[str], bytes] = fetch,
                 clock: Callable[[], datetime] | None = None) -> None:
        self.feeds = feeds_from_env() if feeds is None else feeds
        self.fetcher = fetcher
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._items: dict[str, list[Item]] = {}
        self._lock = threading.Lock()

    def refresh(self) -> int:
        """Relit chaque flux ; une source en panne garde ses anciens titres. Retourne le nombre de titres."""
        failed = []
        for name, url in self.feeds:
            try:
                items = parse(self.fetcher(url))
            except Exception as exc:  # noqa: BLE001 - réseau, XML invalide : la source garde ses titres
                log.warning("actus %s illisibles : %s", name, exc)
                failed.append(name)
                continue
            with self._lock:
                self._items[name] = items
        if failed and len(failed) == len(self.feeds):
            raise RuntimeError("aucune source d'actus n'a répondu : " + ", ".join(failed))
        return sum(len(v) for v in self._items.values())

    def get(self) -> list[Feed]:
        now = self.clock()
        with self._lock:
            snap = dict(self._items)
        return [Feed(name, [Item(i.title, i.url, i.at, age(i.at, now)) for i in snap[name]])
                for name, _ in self.feeds if snap.get(name)]

"""Actus de l'accueil : quelques titres de flux RSS/Atom publics (tech, monde), relus en tâche de fond.

L'accueil ne fait jamais de lecture réseau : il prend la dernière valeur connue (`NewsCache.get`). `refresh` est
appelé par la tâche de fond toutes les heures ; une source en panne garde ses anciens titres."""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Callable

log = logging.getLogger("web.news")

DEFAULT_FEEDS = (("Tech", "https://www.numerama.com/feed/"),
                 ("Monde", "https://www.lemonde.fr/international/rss_full.xml"),
                 ("Cyber", "https://www.cert.ssi.gouv.fr/feed/"))     # CERT-FR : alertes et avis de sécurité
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


@dataclass(frozen=True)
class Brief:
    """Résumé du jour : 3 phrases courtes écrites par l'IA à partir des titres des flux."""
    day: str                     # AAAA-MM-JJ
    lines: list[str]
    sources: list[str]           # noms des flux utilisés


BRIEF_PATH = Path("data") / "news_brief.json"
BRIEF_FROM = 6                   # heure locale à partir de laquelle on écrit le résumé du jour
BRIEF_TITLES = 10                # titres par flux donnés à l'IA
BRIEF_MAX_AGE = timedelta(days=2)   # un titre plus ancien n'est plus « l'actu du jour »
BRIEF_PROMPT = (
    "Voici les titres d'actualité récents, par rubrique.\n{titles}\n\n"
    "Écris un résumé du jour en EXACTEMENT 3 lignes, en français simple, sans markdown ni puce ni numéro : "
    "une ligne cybersécurité (d'après la rubrique Cyber du CERT-FR si elle existe : la faille ou l'alerte la plus "
    "importante, en nommant le produit touché ; sinon la meilleure info sécurité ou informatique), une ligne monde "
    "(géopolitique), et une ligne tech ou science. Chaque ligne fait au plus 22 mots, commence par un emoji qui la "
    "résume, et dit l'essentiel (qui, quoi) sans formule d'introduction. Ignore complètement les promotions, "
    "bons plans, soldes, réductions et tests d'achat : ce ne sont pas des actualités."
)


def _clean_line(line: str) -> str:
    line = re.sub(r"^\s*(?:[-•*]+|\d+[.)])\s*", "", line).strip()
    return " ".join(line.replace("**", "").split())[:220]


# titres commerciaux (promos, bons plans) : jamais donnés à l'IA, ce n'est pas de l'actualité
PROMO = re.compile(r"black friday|cyber monday|bons? plans?|promos?\b|promotions?|soldes|r[ée]ductions?|\bdeals?\b"
                   r"|codes? promo|prix (?:cass|bas|fou)|meilleurs? prix|à prix|moins cher|-\s?\d+\s?%|\d+\s?%\s+de r"
                   r"|offre (?:sp[ée]ciale|limit)|vente flash|French Days|Prime Day", re.I)


def is_promo(title: str) -> bool:
    return PROMO.search(title or "") is not None


def write_brief(feeds: list[Feed], llm: Callable[[str], str], day: str,
                now: datetime | None = None) -> Brief | None:
    """Demande le résumé à l'IA (sans les promos ni les titres de plus de 2 jours) ; None si rien à résumer ou
    réponse inutilisable."""
    def fresh(i: Item) -> bool:
        return now is None or i.at is None or now - i.at <= BRIEF_MAX_AGE
    kept = [(f.name, [i for i in f.items if fresh(i) and not is_promo(i.title)][:BRIEF_TITLES]) for f in feeds]
    parts = [f"[{name}]\n" + "\n".join(f"- {i.title}" for i in items) for name, items in kept if items]
    if not parts:
        return None
    raw = llm(BRIEF_PROMPT.format(titles="\n\n".join(parts))) or ""
    lines = [l for l in (_clean_line(x) for x in raw.splitlines()) if len(l) > 8 and not is_promo(l)][:3]
    return Brief(day, lines, [name for name, items in kept if items]) if lines else None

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
    """Titres d'un flux RSS 2.0 ou Atom, les plus récents d'abord (certaines sources, comme le CERT-FR, les
    donnent du plus ancien au plus récent : on trie par date ; un titre sans date garde sa place relative)."""
    root = ET.fromstring(xml_bytes)
    out: list[Item] = []
    for it in root.iter("item"):
        title, url = (it.findtext("title") or "").strip(), _safe_url(it.findtext("link"))
        if title and url:
            out.append(Item(" ".join(title.split())[:160], url, _date(it.findtext("pubDate"))))
    for e in root.iter(f"{ATOM}entry"):
        title = (e.findtext(f"{ATOM}title") or "").strip()
        link = next((l.get("href") for l in e.findall(f"{ATOM}link") if l.get("rel") in (None, "alternate")), None)
        url = _safe_url(link)
        if title and url:
            out.append(Item(" ".join(title.split())[:160], url,
                            _date(e.findtext(f"{ATOM}updated") or e.findtext(f"{ATOM}published"))))
    if any(i.at for i in out):
        floor = datetime.min.replace(tzinfo=timezone.utc)
        out.sort(key=lambda i: i.at or floor, reverse=True)
    return out[:limit]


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
        self.brief_path: Path | None = None
        self._brief: Brief | None = None

    # --- résumé du jour -------------------------------------------------------------------------------------
    def load_brief(self, path: Path = BRIEF_PATH) -> None:
        """Le résumé déjà écrit aujourd'hui survit au redémarrage du bot."""
        self.brief_path = path
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            self._brief = Brief(str(d["day"]), [str(x) for x in d["lines"]][:3], [str(x) for x in d.get("sources", [])])
        except (OSError, ValueError, KeyError, TypeError):
            self._brief = None

    def brief(self, today: str | None = None) -> Brief | None:
        b = self._brief
        return b if b is not None and (today is None or b.day == today) else None

    def update_brief(self, llm: Callable[[str], str], now: datetime) -> bool:
        """Une fois par jour (à partir de BRIEF_FROM h) : le résumé est écrit puis gardé. True s'il vient d'être écrit."""
        day = now.date().isoformat()
        if now.hour < BRIEF_FROM or self.brief(day) is not None:
            return False
        b = write_brief(self.get(), llm, day, now)
        if b is None:
            return False
        self._brief = b
        if self.brief_path is not None:
            try:
                self.brief_path.parent.mkdir(parents=True, exist_ok=True)
                self.brief_path.write_text(json.dumps(b.__dict__, ensure_ascii=False), encoding="utf-8")
            except OSError:
                log.warning("résumé du jour : enregistrement impossible", exc_info=True)
        return True

    def refresh(self) -> int:
        """Relit chaque flux ; une source en panne garde ses anciens titres. Retourne le nombre de titres."""
        failed = []
        for name, url in self.feeds:
            try:
                items = parse(self.fetcher(url), BRIEF_TITLES)   # le résumé du jour lit jusqu'à 10 titres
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

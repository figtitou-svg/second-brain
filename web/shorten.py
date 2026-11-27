"""Messages Telegram courts : le titre et deux lignes, puis « Voir sur le site » ; le site garde le texte complet.

Le texte est du HTML Telegram (<b>, <i>, <a>…). On coupe par lignes entières ; si les balises gardées ne
sont pas équilibrées (balise ouverte sur une ligne, fermée plus loin), on renvoie la version en texte brut."""
from __future__ import annotations

import html
import os
import re
from typing import Any, Callable

MAX_LINES = 3
MAX_CHARS = 350
_TAG = re.compile(r"<(/?)([a-zA-Z-]+)[^>]*>")
_PAIRED = {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "code", "pre", "a", "blockquote",
           "tg-spoiler", "span"}


def site_url(env: dict | None = None) -> str:
    env = os.environ if env is None else env
    url = (env.get("WEB_PUBLIC_URL") or "").strip().rstrip("/")
    if url:
        return url
    host = (env.get("WEB_HOST") or "127.0.0.1").strip() or "127.0.0.1"
    port = (env.get("WEB_PORT") or "8080").strip() or "8080"
    return f"http://{host}:{port}"


def plain(text: str) -> str:
    """HTML Telegram -> texte lisible (balises retirées, entités décodées)."""
    return html.unescape(_TAG.sub("", text or ""))


def balanced(text: str) -> bool:
    stack: list[str] = []
    for closing, name in _TAG.findall(text):
        name = name.lower()
        if name not in _PAIRED:
            continue
        if not closing:
            stack.append(name)
        elif not stack or stack.pop() != name:
            return False
    return not stack


def title_of(text: str) -> str:
    """Première ligne non vide, en texte brut (titre d'une carte du fil « À voir »)."""
    for line in (text or "").splitlines():
        p = " ".join(plain(line).split())
        if p:
            return p[:140]
    return ""


def shorten(text: str, url: str | None, max_lines: int = MAX_LINES, max_chars: int = MAX_CHARS) -> str:
    """Le message tel quel s'il est déjà court ; sinon ses `max_lines` premières lignes non vides (≤ `max_chars`
    caractères visibles) suivies de « … Voir sur le site »."""
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    if len(lines) <= max_lines and len(plain(text)) <= max_chars:
        return text
    kept: list[str] = []
    size = 0
    for ln in lines[:max_lines]:
        visible = len(plain(ln))
        if kept and size + visible > max_chars:
            break
        kept.append(ln)
        size += visible
    short = "\n".join(kept)
    if not balanced(short) or len(plain(short)) > max_chars:
        flat = " ".join(" ".join(plain(ln).split()) for ln in kept)
        short = html.escape(flat[: max_chars - 1].rstrip() + ("…" if len(flat) >= max_chars else ""), quote=False)
    more = f'<a href="{html.escape(url)}/a-voir">Voir sur le site</a>' if url else "(la suite sur le site)"
    return f"{short}\n… {more}"


def shortened(notify: Callable[..., Any], url: str | None) -> Callable[..., Any]:
    """Enveloppe l'envoi Telegram : seul ce qui part sur Telegram est raccourci (les boutons restent)."""
    def send(text: str, buttons: Any = None) -> Any:
        try:
            short = shorten(text, url)
        except Exception:  # noqa: BLE001 - jamais de message perdu à cause du raccourci
            short = text
        return notify(short, buttons)
    return send

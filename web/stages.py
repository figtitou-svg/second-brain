"""Page « Stages » du site : la recherche de stage, lue dans la copie de Notion que tient le service stage-page
(~/stage-page/data/snapshot.json, relue toutes les 15 min par ce service). Lecture seule : rien n'est écrit, ni
dans ce fichier ni dans Notion. Le bouton « Relire Notion » demande une relecture au service (127.0.0.1:8082)."""
from __future__ import annotations

import json
import logging
import os
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

log = logging.getLogger("web.stages")

ORDRE = ["Réponse reçue", "Échange prévu", "Relance", "Message envoyé", "À contacter", "Sans réponse", "Terminé"]
RELANCES_JOURS = 14
REFRESH_URL = "http://127.0.0.1:8082/refresh"


def snapshot_path(env: dict | None = None) -> Path:
    env = os.environ if env is None else env
    raw = (env.get("STAGE_SNAPSHOT") or "").strip()
    return Path(raw) if raw else Path.home() / "stage-page" / "data" / "snapshot.json"


def full_page_url(env: dict | None = None) -> str:
    """Adresse de la page complète du service (port 8081 sur la même machine)."""
    env = os.environ if env is None else env
    raw = (env.get("STAGE_PAGE_URL") or "").strip()
    if raw:
        return raw
    host = (env.get("WEB_HOST") or "127.0.0.1").strip() or "127.0.0.1"
    return f"http://{host}:8081"


@dataclass(frozen=True)
class Contact:
    nom: str
    entreprise: str
    poste: str
    statut: str
    canal: str
    priorite: str
    dernier_envoi: date | None
    derniere_reponse: date | None
    prochaine_relance: date | None
    url: str | None


@dataclass(frozen=True)
class Relance:
    contact: Contact
    day: date
    state: str          # late | today | soon


@dataclass(frozen=True)
class StageView:
    maj: datetime | None
    seance: date | None                 # prochaine séance
    seance_notes: str
    seance_late: bool
    attente: list[str]                  # ce qui attend de toi (dernière séance)
    attente_de: date | None
    kpis: list[tuple[str, str]]
    reponses: list[Contact]
    echanges: list[Contact]
    relances: list[Relance]
    a_preparer: list[tuple[str, date | None, str | None]]   # (tâche, date, lien)
    contacts: list[Contact]             # filtrés par statut
    chips: list[tuple[str, int]]        # (statut, nombre)
    statut: str | None
    stale: bool = False                 # copie de plus d'une heure : le service ne relit peut-être plus
    full_url: str = ""
    entreprises: int = 0
    note: str = field(default="")


def _d(raw: object) -> date | None:
    try:
        return date.fromisoformat(str(raw)[:10]) if raw else None
    except ValueError:
        return None


def _contact(c: dict) -> Contact:
    url = c.get("url") if str(c.get("url") or "").startswith(("http://", "https://")) else None
    return Contact(str(c.get("nom") or "?"), str(c.get("entreprise") or ""), str(c.get("poste") or ""),
                   str(c.get("statut") or ""), str(c.get("canal") or ""), str(c.get("priorite") or ""),
                   _d(c.get("dernier_envoi")), _d(c.get("derniere_reponse")), _d(c.get("prochaine_relance")), url)


def read(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.warning("stages : copie de Notion illisible (%s)", path, exc_info=True)
        return None


def build(snap: dict | None, today: date, statut: str | None = None, now: datetime | None = None,
          full_url: str = "") -> StageView | None:
    if not snap or not isinstance(snap.get("donnees"), dict):
        return None
    d = snap["donnees"]
    maj = None
    try:
        maj = datetime.fromisoformat(snap["maj"]) if snap.get("maj") else None
    except ValueError:
        pass
    cs = [_contact(c) for c in d.get("contacts") or [] if isinstance(c, dict)]
    echeances = [x for x in d.get("echeances") or [] if isinstance(x, dict)]

    seances = sorted((x for x in echeances if str(x.get("cle") or "").startswith("seance:")
                      and x.get("statut") != "terminé" and _d(x.get("date"))), key=lambda x: str(x["date"]))
    nxt = seances[0] if seances else None
    seance = _d(nxt["date"]) if nxt else None

    last = (d.get("seances") or [None])[0]
    attente = [l.strip() for l in str((last or {}).get("attente") or "").splitlines() if l.strip()]

    contactes = [c for c in cs if c.statut != "À contacter"]
    repondu = [c for c in contactes if c.derniere_reponse or c.statut in ("Réponse reçue", "Échange prévu")]
    echanges = [c for c in cs if c.statut == "Échange prévu"]
    kpis = [("À contacter", str(len(cs) - len(contactes))), ("Contactés", str(len(contactes))),
            ("Réponses", str(len(repondu))),
            ("Taux de réponse", f"{round(100 * len(repondu) / len(contactes))} %" if contactes else "—"),
            ("Échanges prévus", str(len(echanges))),
            ("Sans réponse", str(sum(1 for c in cs if c.statut == "Sans réponse")))]

    horizon = today + timedelta(days=RELANCES_JOURS)
    relances = [Relance(c, c.prochaine_relance, "late" if c.prochaine_relance < today
                        else "today" if c.prochaine_relance == today else "soon")
                for c in sorted((c for c in cs if c.prochaine_relance and c.prochaine_relance <= horizon
                                 and c.statut not in ("Terminé", "Sans réponse")),
                                key=lambda c: (c.prochaine_relance, c.nom))]

    a_preparer = [(str(x.get("tache") or ""), _d(x.get("date")),
                   x.get("url") if str(x.get("url") or "").startswith("http") else None)
                  for x in sorted((x for x in echeances if x.get("statut") != "terminé" and x.get("cle")
                                   and not str(x["cle"]).startswith("seance:")), key=lambda x: str(x.get("date") or ""))]

    extra = sorted({c.statut for c in cs} - set(ORDRE))       # statut inconnu de la liste : en fin de pastilles
    counts = {s: sum(1 for c in cs if c.statut == s) for s in [*ORDRE, *extra]}
    statut = statut if counts.get(statut or "") else None
    rank = {s: i for i, s in enumerate(ORDRE)}
    shown = sorted((c for c in cs if statut is None or c.statut == statut),
                   key=lambda c: (rank.get(c.statut, 99), c.entreprise.lower(), c.nom.lower()))
    stale = bool(maj and now and now - maj > timedelta(hours=1))
    return StageView(maj, seance, str((nxt or {}).get("notes") or "").strip(), bool(seance and seance < today),
                     attente, _d((last or {}).get("date")), kpis,
                     [c for c in cs if c.statut == "Réponse reçue"], echanges, relances, a_preparer, shown,
                     [(s, n) for s, n in counts.items() if n], statut, stale, full_url,
                     len(d.get("entreprises") or {}))


def refresh(url: str = REFRESH_URL, timeout: float = 30) -> str:
    """Demande au service de relire Notion tout de suite ; renvoie un message pour le bandeau."""
    try:
        req = urllib.request.Request(url, data=b"", method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as r:   # noqa: S310 - adresse locale fixe
            answer = r.read(200).decode("utf-8", "replace").strip()
    except Exception as exc:  # noqa: BLE001 - service arrêté : on le dit simplement
        log.warning("stages : relecture impossible", exc_info=True)
        return f"Le service de suivi des stages ne répond pas ({type(exc).__name__}). La page montre la dernière copie."
    if answer.startswith("ok"):
        return "Notion relu : la page est à jour."
    return f"Relecture de Notion en échec : {answer[:120]}"

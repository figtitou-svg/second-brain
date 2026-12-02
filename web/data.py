# web/data.py
"""Données structurées de la page web (lecture seule) : accueil « coup d'œil »."""
from __future__ import annotations

import colorsys
import hashlib
import logging
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Callable

from coach import focus as coach_focus
from coach import agenda_rules, courses, fmt, priorities, work_quota
from coach import project_service, project_watch, projects
from coach import review as coach_review
from coach.db import Database
from coach.models import Suggestion, Task
from web import dashboard, feed

log = logging.getLogger("web.data")

PALETTE = ("#9B8CFF", "#3CC7A6", "#FFA25C", "#5CB8FF", "#F27BC0", "#C7D94B", "#FFD166", "#7FD8E8")
COURSE = "#55607E"      # cours, rendez-vous
NO_PROJECT = "#8FA3C8"  # tâche hors projet
ALERT_TODAY = "#FF5470"  # groupe « Aujourd'hui » de la vue Maintenant

AgendaFn = Callable[[datetime, datetime], list[tuple[datetime, datetime, str]]]


def project_color(project_id: str | None) -> str:
    if not project_id:
        return NO_PROJECT
    return PALETTE[int(hashlib.sha1(project_id.encode()).hexdigest(), 16) % len(PALETTE)]


def project_colors(db: Database) -> dict[str, str]:
    """Une couleur fixe par projet : rang de création parmi TOUS les projets (tout statut), donc distincte pour
    les 8 premiers et inchangée quand un autre projet est terminé ; au-delà, la palette recommence."""
    ranked = sorted(db.list_projects(), key=lambda p: (p.created_at, p.id))
    return {p.id: PALETTE[i % len(PALETTE)] for i, p in enumerate(ranked)}


def category_color(code: str) -> str:
    """Couleur propre à une catégorie de tâche (le préfixe `[Esp]` du titre) : teinte stable tirée du code, la
    même partout et d'une session à l'autre (« Esp » et « esp » ont la même)."""
    hue = int(hashlib.sha1(projects.fold(code).encode()).hexdigest(), 16) % 360
    r, g, b = colorsys.hls_to_rgb(hue / 360, 0.66, 0.62)
    return f"#{round(r * 255):02X}{round(g * 255):02X}{round(b * 255):02X}"


def split_category(title: str) -> tuple[str | None, str]:
    """(catégorie, titre sans le préfixe) : « [Esp] Fiche 3 » -> ("Esp", "Fiche 3") ; sans préfixe, (None, titre)."""
    m = coach_focus.SUBJECT_RE.match(title)
    rest = title[m.end():].strip() if m else ""
    return (m.group(1).strip(), rest) if m and m.group(1).strip() and rest else (None, title)


def category_label(code: str) -> str:
    """Nom complet de la catégorie quand course_names.yaml le donne, sinon le code tel quel (jamais deviné)."""
    names = {k.casefold(): v for k, v in courses.course_names().items()}
    return names.get(code.strip().casefold(), code)


def _color(colors: dict[str, str], project_id: str | None) -> str:
    if not project_id:
        return NO_PROJECT
    return colors.get(project_id) or project_color(project_id)


class AgendaCache:
    """Agenda Google lu au plus une fois toutes les `ttl` secondes par plage ; panne = dernière valeur connue."""

    def __init__(self, fn: AgendaFn, ttl: float = 300, clock: Callable[[], float] = time.monotonic,
                 retry: float = 60) -> None:
        self.fn, self.ttl, self.clock, self.retry = fn, ttl, clock, retry
        self._cache: dict[tuple[datetime, datetime], tuple[float, list]] = {}   # plage -> (expire à, valeur)
        self._mutex = threading.Lock()

    def get(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime, str]]:
        key = (start, end)
        with self._mutex:
            hit = self._cache.get(key)
        if hit and self.clock() < hit[0]:
            return hit[1]
        try:
            value = list(self.fn(start, end))
            expires = self.clock() + self.ttl
        except Exception:  # noqa: BLE001 - Google en panne : l'accueil s'affiche quand même
            log.warning("agenda Google illisible pour la page web", exc_info=True)
            value = hit[1] if hit else []
            expires = self.clock() + self.retry   # l'échec est mémorisé : pas de nouvel appel à chaque rechargement
        with self._mutex:
            now = self.clock()
            for k in [k for k, (exp, _) in self._cache.items() if k != key and exp <= now]:
                del self._cache[k]   # plages périmées (jours passés) : le dict ne grossit pas indéfiniment
            self._cache[key] = (expires, value)
        return value


@dataclass(frozen=True)
class Segment:
    kind: str        # block | course | event
    title: str
    color: str
    start: datetime
    end: datetime
    left: float      # % depuis le début de la plage
    width: float     # % de la plage


@dataclass(frozen=True)
class NowCard:
    current: bool    # vrai : bloc en cours ; faux : prochain bloc
    title: str
    color: str
    start: datetime
    end: datetime
    minutes_left: int        # en cours : minutes restantes ; sinon minutes avant le début
    total_minutes: int
    block_id: str
    next_title: str | None
    next_start: datetime | None


@dataclass(frozen=True)
class FocusTile:
    """Accueil, « Priorités » : un domaine (projet ou catégorie) et sa seule prochaine tâche."""
    rank: int
    title: str
    color: str
    task_id: str
    domain: str = ""
    why: str = ""
    more: int = 0
    minutes: int = 0

    @property
    def dur(self) -> str:
        return fmt.dur(self.minutes) if self.minutes else ""


@dataclass(frozen=True)
class Streak:
    """Score et séries : blocs tenus / repoussés cette semaine, jours réussis d'affilée, tâches qui glissent."""
    kept: int
    pushed: int
    streak: int
    slipping: list["FocusTile"]


@dataclass(frozen=True)
class Ring:
    project_id: str
    name: str
    color: str
    percent: int
    days_left: int | None
    alert: bool
    alert_line: str | None
    step: str = ""            # « Étape 3/4 » : plus parlant qu'un pourcentage


@dataclass(frozen=True)
class Counters:
    open_tasks: int
    overdue: int
    suggestions: int


@dataclass(frozen=True)
class Home:
    now: datetime
    day_start: datetime
    day_end: datetime
    now_pct: float
    now_card: NowCard | None
    segments: list[Segment]
    focus: list[FocusTile]
    rings: list[Ring]
    counters: Counters
    score: "Streak | None" = None
    week: list = field(default_factory=list)          # dashboard.DayLoad : 7 jours à partir d'aujourd'hui
    nudge: object = None                              # dashboard.Nudge : le rappel à l'ordre du moment
    seen: list = field(default_factory=list)          # dashboard.VCard : carrousel « À voir »
    unread: int = 0
    brief: object = None                              # news.Brief : résumé du jour écrit par l'IA
    day: object = None                                # DayView : la journée en colonne (cockpit)
    inbox: list = field(default_factory=list)         # feed.FeedItem non lus (colonne « À voir »)
    fresh_notes: list = field(default_factory=list)   # dashboard.VCard : notes des dernières 48 h
    left_today: int = 0                               # blocs de tâches encore à venir aujourd'hui
    review: object = None                             # review.Review : revue du soir (après 21 h)


def day_window(sched, now: datetime) -> tuple[datetime, datetime]:
    hours = sched.rules.allowed_hours.weekend if now.weekday() >= 5 else sched.rules.allowed_hours.weekday
    day = now.date()
    return (datetime.combine(day, hours.start, tzinfo=sched.tz), datetime.combine(day, hours.end, tzinfo=sched.tz))


def _pct(x: datetime, start: datetime, end: datetime) -> float:
    span = (end - start).total_seconds()
    return max(0.0, min(100.0, (x - start).total_seconds() / span * 100))


def _segment(kind: str, title: str, color: str, s: datetime, e: datetime, ws: datetime, we: datetime) -> Segment | None:
    s2, e2 = max(s, ws), min(e, we)
    if e2 <= s2:
        return None
    left = _pct(s2, ws, we)
    return Segment(kind, title, color, s, e, round(left, 2), round(_pct(e2, ws, we) - left, 2))


def busy_spans(db: Database, sched, agenda: AgendaCache, ws: datetime, we: datetime,
               tasks: dict | None = None) -> list[tuple[datetime, datetime]]:
    """Ce qui occupe la plage [ws, we[ : blocs ouverts (et heures de job), rendez-vous ajoutés, cours visibles."""
    tasks = tasks if tasks is not None else {t.id: t for t in db.list_tasks()}
    out = []
    for b in db.list_blocks():
        t = tasks.get(b.task_id)
        if t is None or b.end <= ws or b.start >= we:
            continue
        if work_quota.is_quota(t) or (b.outcome is None and t.status not in ("done", "dropped")):
            out.append((b.start, b.end))
    out += [(e.start, e.end) for e in db.list_events("added") if e.end > ws and e.start < we]
    out += [(s, e) for s, e, title in agenda.get(ws, we) if not agenda_rules.is_hidden(title, s)]
    return out


def week_loads(db: Database, sched, agenda: AgendaCache, now: datetime, tasks: dict, days: int = 7) -> list:
    today = now.astimezone(sched.tz).date()
    out = []
    for i in range(days):
        d = today + timedelta(days=i)
        ws, we = _window(sched, d)
        out.append(dashboard.day_load(d, today, (ws, we), busy_spans(db, sched, agenda, ws, we, tasks)))
    return out


def build_home(db: Database, sched, agenda: AgendaCache, now: datetime, notes=None, brief=None) -> Home:
    ws, we = day_window(sched, now)
    tasks = {t.id: t for t in db.list_tasks()}
    colors = project_colors(db)
    blocks = sorted((b for b in db.list_blocks() if b.task_id in tasks and (b.outcome is None or (
                        b.outcome == "done" and work_quota.is_quota(tasks[b.task_id])))
                     and (work_quota.is_quota(tasks[b.task_id]) or tasks[b.task_id].status not in ("done", "dropped"))),
                    key=lambda b: b.start)                     # tâches faites : hors de la frise
    segments: list[Segment] = []
    for b in blocks:
        t = tasks[b.task_id]
        if work_quota.is_quota(t):
            name = work_quota.label(t)
            seg = _segment("event", name, agenda_rules.color_of(name), b.start, b.end, ws, we)
            if seg:
                segments.append(seg)
            continue
        seg = _segment("block", t.title, _color(colors, t.project_id), b.start, b.end, ws, we)
        if seg:
            segments.append(seg)
    for e in db.list_events("added"):
        seg = _segment("event", e.title, agenda_rules.color_of(e.title), e.start, e.end, ws, we)
        if seg:
            segments.append(seg)
    for s, e, title in agenda.get(ws, we):
        if agenda_rules.is_hidden(title, s):
            continue
        seg = _segment("course", title, agenda_rules.color_of(title), s, e, ws, we)
        if seg:
            segments.append(seg)

    # seulement les blocs d'aujourd'hui (commencés avant la fin de la plage du jour) : jamais celui de demain
    upcoming = [b for b in blocks if b.outcome is None and b.end > now and b.start < we]
    now_card = None
    if upcoming:
        cur = upcoming[0]
        nxt = upcoming[1] if len(upcoming) > 1 else None
        t = tasks[cur.task_id]
        current = cur.start <= now
        left = (cur.end - now) if current else (cur.start - now)
        job = work_quota.is_quota(t)          # heures de job : pas de « Fait / Reporter », c'est de l'agenda
        name = (lambda x: work_quota.label(x) if work_quota.is_quota(x) else x.title)  # noqa: E731
        now_card = NowCard(current, name(t), agenda_rules.color_of(name(t)) if job else _color(colors, t.project_id),
                           cur.start, cur.end,
                           max(0, int(left.total_seconds() // 60)), int((cur.end - cur.start).total_seconds() // 60),
                           "" if job else cur.id, name(tasks[nxt.task_id]) if nxt else None, nxt.start if nxt else None)

    focus = priority_tiles(db, sched, now, colors)

    rings: list[Ring] = []
    suggestions = 0
    for p in db.list_projects("active"):
        ms, ptasks = db.list_milestones(p.id), db.list_project_tasks(p.id)
        prog = projects.progress(p, ms, ptasks, now)
        pct = _percent(prog)
        stall = project_watch.assess(p, ms, ptasks, now)
        step = ""
        if prog.total_milestones:
            step = (f"Étape {min(prog.done_milestones + 1, prog.total_milestones)}/{prog.total_milestones}"
                    if prog.current is not None else "Étapes finies")
        rings.append(Ring(p.id, p.name, _color(colors, p.id), pct, prog.days_left, stall is not None,
                          stall.signals[0].line if stall else None, step))
        suggestions += sum(1 for s in db.list_project_suggestions(p.id) if s.state == "proposed")

    open_tasks = [t for t in tasks.values() if t.status in projects.OPEN and not work_quota.is_quota(t)]
    overdue = sum(1 for t in open_tasks if t.due is not None and t.due < now)
    score = streak_of(db, sched, now, colors)
    left_today = sum(1 for b in upcoming if not work_quota.is_quota(tasks[b.task_id]))
    unread_items = feed.items(db, sched.tz, now, limit=40, unread_only=True)
    try:
        recent_notes = notes.recent(10) if notes is not None else []
    except Exception:  # noqa: BLE001 - la mémoire en panne n'empêche pas l'accueil
        log.warning("accueil : notes récentes illisibles", exc_info=True)
        recent_notes = []
    try:
        today = agenda_day(db, sched, agenda, now.astimezone(sched.tz).date())
    except Exception:  # noqa: BLE001 - la colonne du jour manque, le reste s'affiche
        log.warning("accueil : journée illisible", exc_info=True)
        today = None
    try:
        the_brief = brief(now) if callable(brief) else brief
    except Exception:  # noqa: BLE001
        log.warning("accueil : résumé du jour illisible", exc_info=True)
        the_brief = None
    seen = dashboard.carousel(unread_items, recent_notes, now)
    return Home(now, ws, we, round(_pct(now, ws, we), 2), now_card, segments, focus, rings,
                Counters(len(open_tasks), overdue, suggestions), score,
                nudge=dashboard.pick_nudge(now, score, rings, focus, left_today),
                seen=seen, unread=feed.unread(db, now), brief=the_brief, day=today,
                inbox=unread_items[:20], fresh_notes=[c for c in seen if c.kind == "note"], left_today=left_today,
                review=coach_review.build(db, now.astimezone(sched.tz), lambda pid: _color(colors, pid), focus))


PRIORITY_TILES = 5
STREAK_OK = 0.8          # un jour est réussi quand 80 % de ses blocs sont faits
PUSHED = ("not_finished", "rescheduled", "next_week", "missed")


def domain_look(d, colors: dict[str, str]) -> tuple[str, str]:
    """(nom affiché, couleur) d'un domaine : projet, catégorie (nom complet) ou Divers."""
    if d.project_id:
        return d.name, colors.get(d.project_id, NO_PROJECT)
    if d.category:
        return category_label(d.category), category_color(d.category)
    return "Divers", NO_PROJECT


def priority_tiles(db: Database, sched, now: datetime, colors: dict[str, str]) -> list[FocusTile]:
    out = []
    for i, d in enumerate(sched.domains(now)[:PRIORITY_TILES], 1):
        name, color = domain_look(d, colors)
        t = d.top.task
        out.append(FocusTile(i, split_category(t.title)[1], color, t.id, name, priorities.why(d.top), len(d.rest),
                             t.estimated_minutes))
    return out


def streak_of(db: Database, sched, now: datetime, colors: dict[str, str]) -> Streak:
    tz = sched.tz
    local = now.astimezone(tz)
    monday = (local - timedelta(days=local.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    mine = [b for b in db.list_blocks() if not b.task_id.startswith(work_quota.PREFIX) and b.end <= now]
    week = [b for b in mine if b.start >= monday]
    kept = sum(1 for b in week if b.outcome == "done")
    pushed = sum(1 for b in week if b.outcome in PUSHED)
    by_day: dict[date, list] = {}
    for b in mine:
        by_day.setdefault(b.start.astimezone(tz).date(), []).append(b)

    def ok(day: date) -> bool | None:
        bl = [b for b in by_day.get(day, []) if b.outcome is not None]
        if not bl:
            return None                                   # jour sans bloc : ne casse pas la série
        return sum(1 for b in bl if b.outcome == "done") / len(bl) >= STREAK_OK
    streak, day = 0, local.date()
    if ok(day) is not True:                               # aujourd'hui ne compte que s'il est déjà réussi
        day -= timedelta(days=1)
    for _ in range(90):
        v = ok(day)
        if v is False:
            break
        streak += 1 if v else 0
        day -= timedelta(days=1)
    slipping = []
    for r in sched.ranking(now):
        t = r.task
        if t.reschedule_count >= 2 or (t.due is not None and t.due < now):
            label = (f"en retard depuis {fmt.when(t.due)}" if t.due and t.due < now
                     else f"repoussée {t.reschedule_count} fois")
            slipping.append(FocusTile(len(slipping) + 1, t.title, _color(colors, t.project_id), t.id, "", label))
        if len(slipping) >= 5:
            break
    return Streak(kept, pushed, streak, slipping)


def domain_groups(db: Database, sched, now: datetime, filtre: str) -> tuple[list[TaskGroup], dict[str, int]]:
    """Page Tâches, vue par domaine : un groupe par projet ou catégorie, trié par importance ; dans chaque groupe,
    la prochaine tâche d'abord (avec sa raison), les autres derrière, par importance."""
    groups, counts = task_groups(db, now, filtre, "projet")
    if filtre == "faites":
        return groups, counts
    rows = {r.task_id: r for g in groups for r in g.rows}
    colors = project_colors(db)
    out = []
    for d in sched.domains(now):
        mine = [x for x in [d.top, *d.rest] if x.task.id in rows]
        if not mine:
            continue
        name, color = domain_look(d, colors)
        trs = [replace(rows[x.task.id], why=priorities.why(x) if k == 0 else "") for k, x in enumerate(mine)]
        out.append(TaskGroup(name, color, d.project_id, trs, f"dom:{d.key}", open=True))
    return out, counts


# --- étape 2 : Agenda et Récap semaine -------------------------------------------------------------------

@dataclass(frozen=True)
class AgendaItem:
    kind: str                 # block | course | event
    title: str
    color: str
    start: datetime
    end: datetime
    top: float                # % de la fenêtre, rogné
    height: float
    lane: int = 0
    lanes: int = 1
    block_id: str | None = None   # seulement pour un bloc ouvert (boutons Fait / Reporter)
    task_id: str | None = None    # bloc : sa tâche (fiche de l'agenda : reporter, ouvrir la tâche)
    from_mail: bool = False       # rendez-vous tiré d'un mail
    event_id: str | None = None   # rendez-vous ajouté par le bot (fiche : « Supprimer »)
    hide_key: str | None = None   # événement d'un agenda (cours, Google, rugby) : « Masquer cet événement »
    move: str | None = None       # déplaçable au doigt : « b:<bloc> » ou « e:<rendez-vous> » ; None = verrouillé


@dataclass(frozen=True)
class DueItem:
    title: str
    at: datetime
    color: str
    task_id: str


@dataclass(frozen=True)
class DayView:
    day: date
    window_start: datetime
    window_end: datetime
    items: list[AgendaItem]
    dues: list[DueItem]
    load: int = 0                 # % de la plage occupée (jauge sous le nom du jour)


def week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _window(sched, day: date, span=None) -> tuple[datetime, datetime]:
    """Plage affichée d'un jour : ses heures permises, ou `span` (heure de début, heure de fin) commune à une vue
    de plusieurs jours (les colonnes sont alors alignées)."""
    if span is None:
        hours = sched.rules.allowed_hours.weekend if day.weekday() >= 5 else sched.rules.allowed_hours.weekday
        span = (hours.start, hours.end)
    return (datetime.combine(day, span[0], tzinfo=sched.tz), datetime.combine(day, span[1], tzinfo=sched.tz))


def common_span(sched, days: list[date]):
    """(début le plus tôt, fin la plus tardive) des heures permises de ces jours."""
    rules = sched.rules.allowed_hours
    hours = [rules.weekend if d.weekday() >= 5 else rules.weekday for d in days]
    return min(h.start for h in hours), max(h.end for h in hours)


def _lanes(items: list[AgendaItem]) -> list[AgendaItem]:
    """Répartit les éléments qui se chevauchent sur des colonnes distinctes (greedy, par groupes de chevauchement)."""
    out: list[AgendaItem] = []
    group: list[tuple[AgendaItem, int]] = []
    group_end: datetime | None = None

    def flush() -> None:
        n = max((lane for _, lane in group), default=-1) + 1
        out.extend(replace(i, lane=lane, lanes=n) for i, lane in group)
        group.clear()

    for it in sorted(items, key=lambda i: (i.start, i.end)):
        if group_end is not None and it.start >= group_end:
            flush()
            group_end = None
        used = {lane for g, lane in group if g.end > it.start}
        lane = next(n for n in range(len(group) + 1) if n not in used)
        group.append((it, lane))
        group_end = max(group_end, it.end) if group_end else it.end
    flush()
    return out


def agenda_day(db: Database, sched, agenda: AgendaCache, day: date, span=None) -> DayView:
    ws, we = _window(sched, day, span)
    colors = project_colors(db)
    tasks = {t.id: t for t in db.list_tasks()}
    items: list[AgendaItem] = []

    def add(kind: str, title: str, color: str, s: datetime, e: datetime, block_id: str | None = None,
            task_id: str | None = None, from_mail: bool = False, event_id: str | None = None,
            hide_key: str | None = None, move: str | None = None) -> None:
        s2, e2 = max(s, ws), min(e, we)
        if e2 <= s2:
            return
        top = _pct(s2, ws, we)
        items.append(AgendaItem(kind, title, color, s, e, round(top, 2), round(_pct(e2, ws, we) - top, 2),
                                block_id=block_id, task_id=task_id, from_mail=from_mail, event_id=event_id,
                                hide_key=hide_key, move=move))

    for b in db.list_blocks():
        t = tasks.get(b.task_id)
        if t is None or b.outcome not in (None, "done"):
            continue
        if not work_quota.is_quota(t) and (b.outcome == "done" or t.status in ("done", "dropped")):
            continue                                   # tâche faite : elle quitte l'agenda
        if work_quota.is_quota(t):   # heures de job : un créneau d'agenda, pas une tâche (on peut le déplacer)
            name = work_quota.label(t)
            add("event", name, agenda_rules.color_of(name), b.start, b.end,
                move=f"b:{b.id}" if b.outcome is None else None)
            continue
        add("block", t.title, _color(colors, t.project_id), b.start, b.end, b.id if b.outcome is None else None,
            task_id=t.id, move=f"b:{b.id}" if b.outcome is None else None)
    for e in db.list_events("added"):
        add("event", e.title, agenda_rules.color_of(e.title), e.start, e.end,
            from_mail=(e.source_id or "").startswith(("gmail:", "insa:")), event_id=e.id, move=f"e:{e.id}")
    for s, e, title in agenda.get(ws, we):
        if not agenda_rules.is_hidden(title, s):   # masqué depuis l'agenda : effet immédiat malgré le cache Google
            add("course", title, agenda_rules.color_of(title), s, e, hide_key=agenda_rules.occurrence_key(title, s))
    dues = [DueItem(t.title, t.due, _color(colors, t.project_id), t.id)
            for t in sorted(tasks.values(), key=lambda t: t.due or ws)
            if t.status in projects.OPEN and t.due is not None and t.due.astimezone(sched.tz).date() == day]
    load = dashboard.day_load(day, day, (ws, we), [(i.start, i.end) for i in items]).pct
    return DayView(day, ws, we, _lanes(items), dues, load)


def agenda_week(db: Database, sched, agenda: AgendaCache, monday: date) -> list[DayView]:
    return agenda_days(db, sched, agenda, monday, 7)


def agenda_days(db: Database, sched, agenda: AgendaCache, first: date, n: int) -> list[DayView]:
    """`n` jours à partir de `first`, sur une même plage d'heures (colonnes alignées dans la grille)."""
    days = [first + timedelta(days=i) for i in range(n)]
    span = common_span(sched, days)
    return [agenda_day(db, sched, agenda, d, span) for d in days]


AGENDA_SPANS = {"jour": 1, "3j": 3, "semaine": 7}


@dataclass(frozen=True)
class SummaryRow:
    name: str
    color: str
    minutes: int
    percent: int              # % de la ligne la plus longue


@dataclass(frozen=True)
class WeekSummary:
    rows: list[SummaryRow]
    total_minutes: int
    worked_tasks: int         # tâches distinctes avec au moins un bloc terminé sur la période
    finished_tasks: int       # parmi elles, celles dont le statut est « done »
    late: list[Task]
    upcoming: list[Task]


def week_summary(db: Database, now: datetime) -> WeekSummary:
    start = now - timedelta(days=7)
    tasks = {t.id: t for t in db.list_tasks()}
    names = {p.id: p.name for p in db.list_projects()}
    colors = project_colors(db)
    minutes: dict[str | None, int] = {}
    worked: set[str] = set()
    for b in db.list_blocks():
        t = tasks.get(b.task_id)
        if b.outcome != "done" or t is None or not (start <= b.end <= now):
            continue
        key = t.project_id if t.project_id in names else None
        minutes[key] = minutes.get(key, 0) + b.minutes
        worked.add(t.id)
    top = max(minutes.values(), default=0)
    rows = [SummaryRow(names.get(k, "Sans projet") if k else "Sans projet", _color(colors, k), m,
                       round(m * 100 / top) if top else 0)
            for k, m in sorted(minutes.items(), key=lambda kv: -kv[1])]
    open_dated = [t for t in tasks.values() if t.status in projects.OPEN and t.due is not None]
    late = sorted((t for t in open_dated if t.due < now), key=lambda t: t.due)
    upcoming = sorted((t for t in open_dated if now <= t.due < now + timedelta(days=7)), key=lambda t: t.due)
    return WeekSummary(rows, sum(minutes.values()), len(worked),
                       sum(1 for i in worked if tasks[i].status == "done"), late, upcoming)


# --- étape 2 : Focus et Tâches ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FocusRow:
    rank: int
    task_id: str
    title: str
    level: str
    score: float
    bar: int                  # % du meilleur score
    reason: str
    due: datetime | None
    minutes: int
    color: str


def focus_rows(sched, now: datetime, limit: int = 30) -> list[FocusRow]:
    ranked = sched.ranking(now)[:limit]
    if not ranked:
        return []
    why = coach_focus.reasons(ranked)                      # raisons calculées : jamais d'appel IA depuis la page web
    colors = project_colors(sched.db)
    best = max(r.score for r in ranked) or 1.0
    return [FocusRow(i, r.task.id, r.task.title, r.level, round(r.score, 1),
                     max(0, min(100, round(r.score * 100 / best))), why.get(r.task.id, ""), r.task.due,
                     r.task.estimated_minutes, _color(colors, r.task.project_id))
            for i, r in enumerate(ranked, 1)]


FILTERS = ("tout", "retard", "semaine", "sans-projet", "faites")


@dataclass(frozen=True)
class TaskRow:
    task_id: str
    title: str
    status: str
    due: datetime | None
    overdue: bool
    minutes: int
    step: str | None
    color: str
    category: str | None = None   # préfixe `[Esp]` du titre : donne sa couleur et son étiquette à la tâche
    name: str = ""                # titre sans ce préfixe
    step_info: "StepInfo | None" = None   # où en est l'étape de la tâche (page Tâches, groupes par projet)
    slot: datetime | None = None          # début du prochain créneau planifié
    project_id: str | None = None
    project: str = ""                     # nom du projet (vide : sans projet)
    more: int = 0                         # vue « Maintenant » : autres tâches du projet qui attendent derrière
    why: str = ""                         # vue par domaine : pourquoi c'est la prochaine (enjeu, échéance, reports)


@dataclass(frozen=True)
class StepInfo:
    number: int       # rang de l'étape dans le projet (1 = première)
    count: int        # nombre d'étapes du projet
    title: str
    done: int         # tâches faites de l'étape
    total: int        # tâches de l'étape (hors ignorées)
    current: bool     # première étape non franchie : celle où l'on en est


def task_row(t: Task, now: datetime, step: str | None, project_color: str) -> TaskRow:
    cat, name = split_category(t.title)
    return TaskRow(t.id, t.title, t.status, t.due, t.due is not None and t.due < now, t.estimated_minutes, step,
                   category_color(cat) if cat else project_color, category_label(cat) if cat else None, name)


@dataclass(frozen=True)
class TaskDetail:
    task_id: str
    title: str
    description: str | None
    status: str
    priority: str
    due: datetime | None
    not_before: datetime | None
    minutes: int
    overdue: bool
    project_id: str | None
    project: str
    step: str | None
    color: str
    boost: int
    reschedule_count: int
    blocks: list[tuple[datetime, datetime]]
    category: str | None = None   # nom (ou code) de la catégorie, préfixe `[Esp]` du titre
    name: str = ""
    origin_note: str | None = None   # identifiant de la note qui garde le mail d'origine
    proposed: bool = False           # tâche proposée par un mail, pas encore gardée
    edit: dict | None = None         # formulaire « Modifier » : valeurs actuelles et choix possibles


def task_detail(db: Database, task_id: str, now: datetime, tz=None) -> TaskDetail | None:
    t = db.get_task(task_id)
    if t is None:
        return None
    p = db.get_project(t.project_id) if t.project_id else None
    step = db.get_milestone(t.milestone_id) if t.milestone_id else None
    blocks = sorted((b.start, b.end) for b in db.list_blocks(t.id, open_only=True))
    cat, name = split_category(t.title)
    color = category_color(cat) if cat else _color(project_colors(db), p.id if p else None)
    return TaskDetail(t.id, t.title, t.description, t.status, t.priority, t.due, t.not_before, t.estimated_minutes,
                      t.due is not None and t.due < now and t.status in projects.OPEN, p.id if p else None,
                      p.name if p else "Sans projet", step.title if step else None,
                      color, t.boost, t.reschedule_count, blocks, category_label(cat) if cat else None, name)


DURATIONS = (5, 10, 15, 20, 30, 45, 60, 90, 120, 180, 240, 360, 480)


def edit_form(db: Database, t: Task | None) -> dict | None:
    """Valeurs actuelles et listes de choix du formulaire « Modifier » d'une tâche."""
    if t is None:
        return None
    from coach import categories
    cat, name = split_category(t.title)
    cats = [(c["code"], c["name"]) for c in categories.known(db)]
    if cat and not any(projects.fold(c) == projects.fold(cat) for c, _ in cats):
        cats.append((cat, cat))
    current = next((c for c, _ in cats if cat and projects.fold(c) == projects.fold(cat)), "")
    projs = []
    for p in db.list_projects("active", "paused"):
        ms = sorted(db.list_milestones(p.id), key=lambda m: m.position)
        projs.append({"id": p.id, "name": p.name, "steps": [(m.id, m.title) for m in ms]})
    day = (t.not_before or t.due)
    mins = sorted(set(DURATIONS) | {t.estimated_minutes})
    return {"name": name if cat else t.title, "cat": current, "cats": cats, "project": t.project_id or "",
            "milestone": t.milestone_id or "", "projects": projs,
            "date": day.astimezone(day.tzinfo).date().isoformat() if day else "",
            "mode": "on" if t.not_before else "due", "minutes": t.estimated_minutes, "durations": mins,
            "priority": t.priority, "description": t.description or "",
            "today": datetime.now().astimezone().date().isoformat()}


@dataclass(frozen=True)
class TaskGroup:
    name: str
    color: str
    project_id: str | None
    rows: list[TaskRow]
    key: str = ""      # clé stable du groupe (état ouvert/replié gardé au rechargement)
    next: str = ""     # prochaine tâche du projet (affichée sur le groupe replié)
    open: bool = False  # déplié à l'arrivée (vue « Maintenant »)


TRIS = ("domaine", "maintenant", "projet", "categorie", "date")


def now_groups(groups: list[TaskGroup], now: datetime) -> list[TaskGroup]:
    """Vue « Maintenant » : aujourd'hui (créneau ou échéance du jour, retards compris), cette semaine, plus tard.
    Dans « Plus tard », un projet ne montre que sa prochaine tâche (les autres sont comptées)."""
    end_today = now.replace(hour=23, minute=59, second=59, microsecond=0)
    week = now + timedelta(days=7)

    def when(r: TaskRow) -> datetime | None:
        moments = [m for m in (r.slot, r.due) if m is not None]
        return min(moments) if moments else None

    today, soon, later = [], [], []
    for g in groups:
        rest = []
        for r in g.rows:                              # déjà dans l'ordre : étape, puis échéance
            w = when(r)
            (today if w is not None and w <= end_today else soon if w is not None and w < week else rest).append(r)
        if g.project_id and rest:
            later.append(replace(rest[0], more=len(rest) - 1))
        else:
            later.extend(rest)
    by_when = lambda r: (when(r) is None, when(r) or now, r.title)  # noqa: E731
    out = [TaskGroup("Aujourd'hui", ALERT_TODAY, None, sorted(today, key=by_when), "now:today", open=True),
           TaskGroup("Cette semaine", COURSE, None, sorted(soon, key=by_when), "now:week", open=True),
           TaskGroup("Plus tard", NO_PROJECT, None, sorted(later, key=by_when), "now:later", open=not (today or soon))]
    return [g for g in out if g.rows]


def regroup(groups: list[TaskGroup], tri: str, now: datetime) -> list[TaskGroup]:
    """Réorganise les groupes par projet : par catégorie (préfixe `[Esp]`, « Sans catégorie » en dernier) ou en une
    seule liste par échéance. Mêmes tâches, autre présentation."""
    rows = [r for g in groups for r in g.rows]
    by_due = lambda r: (r.due is None, r.due or now, r.title)  # noqa: E731
    if tri == "date":
        return [TaskGroup("Par échéance", NO_PROJECT, None, sorted(rows, key=by_due), "date")] if rows else []
    cats: dict[str, list[TaskRow]] = {}
    for r in rows:
        cat, _ = split_category(r.title)
        cats.setdefault(projects.fold(cat) if cat else "", []).append(r)
    out = []
    for k in sorted(cats, key=lambda k: (k == "", k)):
        mine = sorted(cats[k], key=by_due)
        out.append(TaskGroup(mine[0].category or "Sans catégorie", mine[0].color if k else NO_PROJECT, None, mine, f"cat:{k or 'aucune'}"))
    return out


def task_groups(db: Database, now: datetime, filtre: str = "tout", tri: str = "maintenant") -> tuple[list[TaskGroup], dict[str, int]]:
    """Tâches ouvertes regroupées par projet (puis « Sans projet »), et le nombre de tâches pour chaque filtre."""
    filtre = filtre if filtre in FILTERS else "tout"
    colors = project_colors(db)
    steps = {m.id: m.title for p in db.list_projects() for m in db.list_milestones(p.id)}
    open_tasks = list(db.list_tasks("pending", "scheduled"))
    names = {p.id: p for p in db.list_projects("active", "paused")}
    slots: dict[str, datetime] = {}
    for b in db.list_blocks(open_only=True):          # prochain créneau de chaque tâche, à l'heure locale
        start = b.start.astimezone(now.tzinfo) if b.start.tzinfo and now.tzinfo else b.start
        if b.task_id not in slots or start < slots[b.task_id]:
            slots[b.task_id] = start
    done = db.list_tasks("done")

    def keep(t: Task, f: str) -> bool:
        if f == "retard":
            return t.due is not None and t.due < now
        if f == "semaine":
            return t.due is not None and now <= t.due < now + timedelta(days=7)
        if f == "sans-projet":
            return t.project_id not in names
        return f != "faites"

    counts = {f: sum(1 for t in open_tasks if keep(t, f)) for f in FILTERS}
    counts["faites"] = len(done)
    if filtre == "faites":                            # les dernières terminées, pour retrouver ce qui a été fait
        rows = [replace(task_row(t, now, steps.get(t.milestone_id) if t.milestone_id else None, _color(colors, t.project_id)),
                        project_id=t.project_id if t.project_id in names else None,
                        project=names[t.project_id].name if t.project_id in names else "")
                for t in reversed(done[-60:])]
        return ([TaskGroup("Faites", NO_PROJECT, None, rows, "faites", open=True)] if rows else []), counts
    groups: list[TaskGroup] = []
    for p in list(names.values()) + [None]:
        mine = [t for t in open_tasks if keep(t, filtre)
                and ((p is not None and t.project_id == p.id) or (p is None and t.project_id not in names))]
        if not mine:
            continue
        infos: dict[str, StepInfo] = {}
        if p is not None:
            ms = sorted(db.list_milestones(p.id), key=lambda m: m.position)
            live = [t for t in db.list_project_tasks(p.id) if t.status != "dropped"]
            current = next((m.id for m in ms if m.status == "open"), None)
            for i, m in enumerate(ms, 1):
                inside = [t for t in live if t.milestone_id == m.id]
                infos[m.id] = StepInfo(i, len(ms), m.title, sum(1 for t in inside if t.status == "done"), len(inside), m.id == current)
        rows = [replace(task_row(t, now, steps.get(t.milestone_id) if t.milestone_id else None, _color(colors, t.project_id)),
                        step_info=infos.get(t.milestone_id), slot=slots.get(t.id),
                        project_id=p.id if p else None, project=p.name if p else "")
                for t in sorted(mine, key=lambda t: (infos[t.milestone_id].number if t.milestone_id in infos else 999,
                                                     t.due is None, t.due or now, t.title))]
        groups.append(TaskGroup(p.name if p else "Sans projet", _color(colors, p.id) if p else NO_PROJECT,
                                p.id if p else None, rows, p.id if p else "sans-projet",
                                next=rows[0].name or rows[0].title if p else ""))
    if tri == "projet":
        return groups, counts
    return (now_groups(groups, now) if tri not in TRIS or tri == "maintenant" else regroup(groups, tri, now)), counts


# --- étape 2 : Projets -----------------------------------------------------------------------------------

@dataclass(frozen=True)
class ProjectCard:
    project_id: str
    name: str
    color: str
    status: str
    percent: int
    days_left: int | None
    step: str | None
    next_task: str | None
    open_tasks: int
    alert: bool
    alert_line: str | None


def _percent(prog) -> int:
    """Avancement = la mesure la plus avancée entre étapes franchies et tâches faites : un projet dont les étapes
    ne sont pas encore franchies (ex. Cyber, étapes en parallèle) montre quand même les tâches terminées."""
    by_steps = prog.done_milestones * 100 // prog.total_milestones if prog.total_milestones else 0
    by_tasks = prog.tasks_done * 100 // prog.tasks_total if prog.tasks_total else 0
    return max(by_steps, by_tasks)


def project_cards(db: Database, now: datetime) -> list[ProjectCard]:
    colors = project_colors(db)
    out: list[ProjectCard] = []
    for p in db.list_projects("active", "paused"):
        ms, tasks = db.list_milestones(p.id), db.list_project_tasks(p.id)
        prog = projects.progress(p, ms, tasks, now)
        stall = project_watch.assess(p, ms, tasks, now)
        out.append(ProjectCard(p.id, p.name, _color(colors, p.id), p.status, _percent(prog), prog.days_left,
                               prog.current.title if prog.current else None,
                               prog.next_task.title if prog.next_task else None,
                               sum(1 for t in tasks if t.status in projects.OPEN), stall is not None,
                               stall.signals[0].line if stall else None))
    return sorted(out, key=lambda c: c.status != "active")


@dataclass(frozen=True)
class StepView:
    step_id: str
    title: str
    status: str
    due: date | None
    tasks: list[Task]
    done: int
    total: int


@dataclass(frozen=True)
class ActionButton:
    label: str
    callback: str
    discuss: bool = False     # la réponse est une suite de conversation : elle s'ouvre dans la Discussion


@dataclass(frozen=True)
class ProjectDetail:
    project_id: str
    name: str
    color: str
    status: str
    percent: int
    days_left: int | None
    deadline: date | None
    facts: list[tuple[str, str]]
    steps: list[StepView]
    loose: list[Task]
    suggestions: list[Suggestion]
    alert_line: str | None
    actions: list[ActionButton]


FACT_LABELS = (("goal", "Objectif"), ("limits", "Limites"), ("deliverables", "Livrables"), ("team", "Équipe"),
               ("weekly_hours", "Temps par semaine"))


def project_detail(db: Database, project_id: str, now: datetime) -> ProjectDetail | None:
    p = db.get_project(project_id)
    if p is None:
        return None
    ms = sorted(db.list_milestones(p.id), key=lambda m: m.position)
    tasks = db.list_project_tasks(p.id)
    prog = projects.progress(p, ms, tasks, now)
    open_tasks = [t for t in tasks if t.status in projects.OPEN]
    step_ids = {m.id for m in ms}
    steps = []
    for m in ms:
        mine = [t for t in tasks if t.milestone_id == m.id and t.status != "dropped"]
        steps.append(StepView(m.id, m.title, m.status, m.due, [t for t in mine if t.status in projects.OPEN],
                              sum(1 for t in mine if t.status == "done"), len(mine)))
    loose = [t for t in open_tasks if not t.milestone_id or t.milestone_id not in step_ids]
    batch = db.pending_batch(p.id)
    suggestions = [s for s in db.list_batch(batch) if s.state == "proposed"] if batch else []
    stall = project_watch.assess(p, ms, tasks, now)
    acts: list[ActionButton] = []
    if p.status != "done":
        if prog.current is not None:
            acts.append(ActionButton("🏁 Étape franchie", f"pm:ok:{prog.current.id}"))
        acts.append(ActionButton("➕ Étape", f"pm:add:{p.id}", True))
        acts.append(ActionButton("✏️ Corriger", f"pp:fix:{p.id}", True))
        if p.status == "active" and prog.current is not None and project_service.rank_candidates(db, p.id):
            acts.append(ActionButton("🗂 Ranger les tâches", f"pa:rng:{p.id}"))
        if p.status == "active" and project_service.step_gaps(db, p.id):
            acts.append(ActionButton("🧩 Créer les tâches des étapes", f"pa:mk:{p.id}"))
        if p.status == "active":
            acts.append(ActionButton("💡 Relancer", f"ps:go:{p.id}"))
        acts.append(ActionButton("⏸ Pause", f"pp:pause:{p.id}") if p.status == "active"
                    else ActionButton("▶ Reprendre", f"pp:resume:{p.id}"))
        acts.append(ActionButton("🏁 Terminer", f"pp:end:{p.id}"))
    return ProjectDetail(p.id, p.name, _color(project_colors(db), p.id), p.status, _percent(prog), prog.days_left,
                         p.deadline, [(label, str(p.profile[k])) for k, label in FACT_LABELS if p.profile.get(k)],
                         steps, loose, suggestions, stall.signals[0].line if stall else None, acts)


# --- étape 2 : ce que lisent les pages ---------------------------------------------------------------------

INFO_PAGE = 20          # l'onglet Infos charge les 20 plus récentes, « Afficher plus » en ajoute 20
INFO_MAX = 500


def info_page_size(raw: object) -> int:
    """Nombre d'infos à afficher, lu dans l'adresse (?n=) : invalide -> INFO_PAGE, borné à INFO_MAX."""
    try:
        n = int(str(raw))
    except (TypeError, ValueError):
        return INFO_PAGE
    return min(max(n, INFO_PAGE), INFO_MAX)


class Views:
    """Ce que lisent les pages « Organisation » : une méthode par page, le temps injectable pour les tests."""

    def __init__(self, db: Database, sched, agenda_cache: AgendaCache, clock: Callable[[], datetime] | None = None,
                 notes=None, stages_path=None) -> None:
        self.db, self.sched, self.agenda_cache = db, sched, agenda_cache
        self._clock = clock
        self.notes_provider = notes     # recent(limit) / search(query, k) / get(doc_id), ou None
        self.stages_path = stages_path  # copie Notion du service stage-page (None : emplacement par défaut)

    def stages(self, statut: str | None = None) -> dict:
        """Page Stages : la recherche de stage lue dans la copie Notion du service stage-page (lecture seule)."""
        from web import stages as stage_view
        now = self.now()
        path = self.stages_path or stage_view.snapshot_path()
        view = stage_view.build(stage_view.read(path), now.date(), statut, now, stage_view.full_page_url())
        return {"view": view, "statut": view.statut if view else None, "full_url": stage_view.full_page_url()}

    def now(self) -> datetime:
        return (self._clock() if self._clock else self.sched.now()).astimezone(self.sched.tz)

    def agenda(self, day: date | None, vue: str) -> dict:
        """Vue jour, 3 jours (à partir du jour demandé) ou semaine (du lundi), en grille horaire commune."""
        now = self.now()
        today = now.date()
        day = day or today
        vue = vue if vue in AGENDA_SPANS else "3j"
        n = AGENDA_SPANS[vue]
        first = week_start(day) if vue == "semaine" else day
        days = agenda_days(self.db, self.sched, self.agenda_cache, first, n)
        step = 7 if vue == "semaine" else n
        return {"vue": vue, "day": day, "today": today, "now": now, "first": first, "n": n, "days": days,
                "prev": first - timedelta(days=step), "next": first + timedelta(days=step),
                "monday": week_start(day), "view": days[0] if n == 1 else None}

    def focus(self) -> list[FocusRow]:
        return focus_rows(self.sched, self.now())

    def tasks(self, filtre: str, tri: str = "domaine") -> dict:
        now = self.now()
        filtre = filtre if filtre in FILTERS else "tout"
        tri = tri if tri in TRIS else "domaine"
        if tri == "domaine":
            groups, counts = domain_groups(self.db, self.sched, now, filtre)
        else:
            groups, counts = task_groups(self.db, now, filtre, tri)
        return {"groups": groups, "counts": counts, "filtre": filtre, "tri": tri, "now": now}

    def task(self, task_id: str) -> TaskDetail | None:
        d = task_detail(self.db, task_id, self.now())
        if d is None:
            return None
        origin = None
        t = self.db.get_task(task_id)
        by_source = getattr(self.notes_provider, "by_source", None)
        if t is not None and by_source and (t.source_id or "").startswith(("gmail:", "insa:")):
            origin = by_source(t.source_id)           # le mail d'origine, gardé en mémoire
        return replace(d, origin_note=origin, proposed=self.db.is_proposed(task_id), edit=edit_form(self.db, t))

    def projects(self) -> list[ProjectCard]:
        return project_cards(self.db, self.now())

    def project(self, project_id: str) -> ProjectDetail | None:
        return project_detail(self.db, project_id, self.now())

    def week(self) -> WeekSummary:
        """Échéances ramenées au fuseau du planificateur, comme l'Agenda (une date stockée en UTC change de jour)."""
        w = week_summary(self.db, self.now())
        tz = self.sched.tz

        def local(ts: list[Task]) -> list[Task]:
            return [t.model_copy(update={"due": t.due.astimezone(tz)}) for t in ts]
        return replace(w, late=local(w.late), upcoming=local(w.upcoming))

    # --- étape 3 : À trier, Suggestions, Notifications, Notes, pastilles ---------------------------------

    def a_trier(self) -> dict:
        """Heures ramenées au fuseau du planificateur : le gabarit n'affiche que des heures locales."""
        tz = self.sched.tz

        def local(moment: datetime) -> datetime:
            return moment.replace(tzinfo=tz) if moment.tzinfo is None else moment.astimezone(tz)
        events = [replace(e, start=local(e.start), end=local(e.end)) for e in event_rows(self.db)]
        tasks = [replace(t, due=local(t.due)) if t.due else t for t in unplanned_tasks(self.db, self.now())]
        colors = project_colors(self.db)
        proposed = [task_row(t, self.now(), None, _color(colors, t.project_id)) for t in self.db.proposed_tasks()]
        proposed = [replace(t, due=local(t.due)) if t.due else t for t in proposed]
        return {"events": events, "tasks": tasks, "proposed": proposed}

    def infos(self, n: object = None, cat: object = None) -> dict:
        """Onglet Infos rangé par urgence (à venir, nouvelles, plus tôt, passées), filtrable par catégorie ; les
        infos rangées (« C'est noté ») n'y sont pas. L'ouvrir marque les infos affichées comme vues (les nouvelles
        restent signalées pendant cet affichage)."""
        from coach import infos as info_cases
        n = info_page_size(n)
        now = self.now()
        today = now.date()
        visible = self.db.list_infos(INFO_MAX * 4)       # les plus récentes d'abord
        cat = cat if isinstance(cat, str) and cat in info_cases.CATEGORIES else None
        chips = [(c, info_cases.plain_label(c), k) for c in info_cases.CATEGORIES
                 if (k := sum(1 for i in visible if i.category == c))]
        mine = [i for i in visible if cat is None or i.category == cat]
        upcoming = [i for i in mine if i.day is not None and i.day >= today]   # peu nombreuses : toutes sur la page 1
        others = [i for i in mine if i not in upcoming]
        more, items = len(others) > n, upcoming + others[:n]
        by_source = getattr(self.notes_provider, "by_source", None)
        buckets: dict[str, list[dict]] = {"avenir": [], "nouvelles": [], "recentes": [], "passees": []}
        for i in items:
            origin = by_source(i.source_id) if by_source and i.source_id else None
            row = {"id": i.id, "title": i.title, "detail": i.detail, "day": i.day,
                   "at": i.created_at.astimezone(self.sched.tz), "new": not i.seen, "origin": origin,
                   "past": i.day is not None and i.day < today, "category": i.category,
                   "important": i.importance >= 3, "days_left": (i.day - today).days if i.day else None,
                   "cat_label": info_cases.plain_label(i.category), "icon": info_cases.ICONS.get(i.category, "info")}
            if i.day is not None and i.day >= today:
                buckets["avenir"].append(row)
            elif row["past"]:
                buckets["passees"].append(row)          # date dépassée, même si reçue aujourd'hui (reste « Nouveau »)
            elif i.created_at >= now - timedelta(hours=48):   # l'âge, pas « vue » : le groupe ne se vide pas tout seul
                buckets["nouvelles"].append(row)
            else:
                buckets["recentes"].append(row)
        buckets["avenir"].sort(key=lambda r: r["day"])
        labels = {"avenir": "À venir", "nouvelles": "Nouvelles", "recentes": "Plus tôt", "passees": "Passées"}
        groups = [{"key": k, "label": labels[k], "items": rows, "open": k != "passees"}
                  for k, rows in buckets.items() if rows]
        self.db.mark_infos_seen([i.id for i in items])   # seulement celles affichées
        return {"groups": groups, "chips": chips, "cat": cat, "n": n, "more": more, "next": n + INFO_PAGE,
                "total": len(mine)}

    def suggestions(self) -> dict:
        return suggestions_view(self.db)

    def a_voir(self, filtre: str | None = "nonlus") -> dict:
        """Fil « À voir » : non lus (par défaut) ou tout ; s'il n'y a rien de non lu, tout."""
        now = self.now()
        unread = feed.unread(self.db, now)
        filtre = filtre if filtre in ("nonlus", "tout") else ("nonlus" if unread else "tout")
        return {"items": feed.items(self.db, self.sched.tz, now, unread_only=filtre == "nonlus"),
                "unread": unread, "filtre": filtre}

    def mark_read(self, ids: list[int] | None) -> int:
        return self.db.mark_notifications_read(ids)

    def notifications(self, limit: int = 200) -> list["DayGroup"]:
        return notification_groups(self.db, self.sched.tz, limit, self.now() - timedelta(days=30))

    def notes(self, query: str = "") -> dict:
        q = clean_query(query)
        if self.notes_provider is None:
            return {"query": q, "docs": [], "searched": False}
        raw = self.notes_provider.search(q, 30) if q else self.notes_provider.recent(50)
        return {"query": q, "docs": [self._note(NoteRow, d) for d in raw], "searched": bool(q)}

    def note(self, doc_id: str) -> "NoteFull | None":
        if self.notes_provider is None:
            return None
        d = self.notes_provider.get(doc_id)
        return self._note(NoteFull, d) if d else None

    def _note(self, cls, d: dict):
        at = d.get("created_at")
        if isinstance(at, datetime) and at.tzinfo is None:
            at = at.astimezone(self.sched.tz)      # la mémoire stocke l'heure locale de la VM, sans fuseau
        fields = dict(id=d["id"], title=d.get("title") or "", kind=d.get("kind") or "", sensitivity=d.get("sensitivity") or "",
                      source=d.get("source") or "", created_at=at, folder=d.get("folder"), excerpt=d.get("excerpt") or "")
        if cls is NoteFull:
            fields["body"] = d.get("body") or ""
        return cls(**fields)

    def badges(self) -> dict:
        """Pastilles du menu : quelques requêtes, jamais d'exception (menu vide plutôt qu'une page en erreur)."""
        try:
            now = self.now()
            return {"a_trier": len(self.db.list_events("proposed")) + len(unplanned_tasks(self.db, now))
                    + len(self.db.proposed_tasks()),
                    "suggestions": self.suggestions()["total"],
                    "taches": len(self.db.list_tasks("pending", "scheduled")),
                    "infos": self.db.unseen_infos(),
                    "a_voir": feed.unread(self.db, now),
                    "projets_alerte": any(c.alert for c in project_cards(self.db, now))}
        except Exception:  # noqa: BLE001
            log.warning("pastilles du menu illisibles", exc_info=True)
            return {}


class MemoryNotes:
    """Fournisseur de notes de `Views` adossé au module `memory` (lecture seule). `memory` n'est importé qu'à
    l'usage (il charge le routeur LLM) ; toute panne (base absente, verrouillée, corrompue) donne une liste vide
    ou None : une mémoire cassée ne fait jamais tomber une page."""

    def recent(self, limit: int = 50) -> list[dict]:
        try:
            import memory
            return memory.recent_docs(limit)
        except Exception:  # noqa: BLE001
            log.warning("notes : lecture des documents récents impossible", exc_info=True)
            return []

    def search(self, query: str, k: int = 20) -> list[dict]:
        try:
            import memory
            return memory.search_docs(query, k)
        except Exception:  # noqa: BLE001
            log.warning("notes : recherche impossible", exc_info=True)
            return []

    def by_source(self, source: str) -> str | None:
        try:
            import memory
            return memory.doc_id_by_source(source)
        except Exception:  # noqa: BLE001
            return None

    def get(self, doc_id: str) -> dict | None:
        try:
            import memory
            return memory.get_doc(doc_id)
        except Exception:  # noqa: BLE001
            log.warning("notes : lecture d'un document impossible", exc_info=True)
            return None


@dataclass(frozen=True)
class EventRow:
    event_id: str
    title: str
    start: datetime
    end: datetime
    location: str | None


@dataclass(frozen=True)
class BatchItem:
    suggestion_id: str
    title: str
    minutes: int
    step: str | None


@dataclass(frozen=True)
class BatchView:
    project_id: str
    project_name: str
    color: str
    batch_id: str
    items: list[BatchItem]


@dataclass(frozen=True)
class LotRowView:
    task_id: str
    title: str
    step: str


@dataclass(frozen=True)
class LotView:
    project_id: str
    project_name: str
    color: str
    rows: list[LotRowView]


@dataclass(frozen=True)
class ProposalView:
    task_id: str
    task_title: str
    text: str
    buttons: list


@dataclass(frozen=True)
class NotificationRow:
    at: datetime
    text: str
    buttons: list
    delivered: bool


@dataclass(frozen=True)
class DayGroup:
    label: str
    items: list[NotificationRow]


@dataclass(frozen=True)
class NoteRow:
    id: str
    title: str
    kind: str
    sensitivity: str
    source: str
    created_at: datetime | None
    folder: str | None
    excerpt: str


@dataclass(frozen=True)
class NoteFull(NoteRow):
    body: str = ""


def clean_query(query: str | None) -> str:
    q = "".join(c if c.isprintable() else " " for c in (query or ""))
    return " ".join(q.split())[:200]


def event_rows(db: Database) -> list[EventRow]:
    return [EventRow(e.id, e.title, e.start, e.end, e.location) for e in db.list_events("proposed")]


def unplanned_tasks(db: Database, now: datetime) -> list[TaskRow]:
    """Tâches `pending` sans bloc ouvert, par échéance (sans échéance en dernier)."""
    placed = {b.task_id for b in db.list_blocks(open_only=True)}
    todo = [t for t in db.list_tasks("pending") if t.id not in placed]
    colors = project_colors(db)
    steps = {m.id: m.title for p in db.list_projects() for m in db.list_milestones(p.id)}
    return [task_row(t, now, steps.get(t.milestone_id) if t.milestone_id else None, _color(colors, t.project_id))
            for t in sorted(todo, key=lambda t: (t.due is None, t.due or now, t.title))]


def suggestions_view(db: Database) -> dict:
    colors = project_colors(db)
    batches: list[BatchView] = []
    lots: list[LotView] = []
    for p in db.list_projects("active"):
        steps = {m.id: m.title for m in db.list_milestones(p.id)}
        batch = db.pending_batch(p.id)
        items = [BatchItem(s.id, s.title, s.estimated_minutes, steps.get(s.milestone_id) if s.milestone_id else None)
                 for s in (db.list_batch(batch) if batch else []) if s.state == "proposed"]
        if items:
            batches.append(BatchView(p.id, p.name, _color(colors, p.id), batch, items))
        rows = []
        for r in db.list_lot_proposals(p.id):
            task = db.get_task(r["task_id"])
            if r["state"] == "lot" and task is not None and r["milestone_id"] in steps:
                rows.append(LotRowView(task.id, task.title, steps[r["milestone_id"]]))
        if rows:
            lots.append(LotView(p.id, p.name, _color(colors, p.id), rows))
    proposals: list[ProposalView] = []
    for prop in db.list_proposals("proposed"):
        card = project_service.proposal_card(db, prop["task_id"])
        task = db.get_task(prop["task_id"])
        if card is not None and task is not None:
            proposals.append(ProposalView(task.id, task.title, card[0], card[1]))
    total = sum(len(b.items) for b in batches) + sum(len(l.rows) for l in lots) + len(proposals)
    return {"batches": batches, "lots": lots, "proposals": proposals, "total": total}


def notification_groups(db: Database, tz, limit: int = 200, since: datetime | None = None) -> list[DayGroup]:
    groups: list[DayGroup] = []
    last: date | None = None
    for n in db.list_notifications(limit, since):
        at = n.sent_at.astimezone(tz)
        if at.date() != last:
            groups.append(DayGroup(fmt.day_long(at), []))
            last = at.date()
        groups[-1].items.append(NotificationRow(at, n.text, n.buttons, n.delivered))
    return groups

"""Façade utilisée par bot.ports.CoachAdapter : tâches persistées + actions du scheduler.

`configure(db, scheduler)` doit être appelé une fois au démarrage (cf. run.py).
"""
from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timedelta

from coach import dedupe, extract, fmt, project_assistant, project_service, project_watch
from coach import agenda_rules, categories, priorities, rdv, review, work_quota
from coach import focus as focus_rules
from coach import infos as info_cases
from coach.db import Database
from coach.models import Event, Task
from coach.scheduler import CoachScheduler

log = logging.getLogger("coach.store")

_db: Database | None = None
_sched: CoachScheduler | None = None


def configure(db: Database, scheduler: CoachScheduler) -> None:
    global _db, _sched, _interview
    _db, _sched = db, scheduler
    agenda_rules.set_hidden_source(db.hidden_courses, db.hidden_occurrences)   # « Masquer… » : agenda et planning
    _interview = None


def _need() -> tuple[Database, CoachScheduler]:
    if _db is None or _sched is None:
        raise RuntimeError("coach.store non configuré (appeler configure())")
    return _db, _sched


MAX_PLAN_MINUTES = 600      # au-delà (10 h), une tâche n'est pas placée en créneaux
MAIL_SOURCES = ("gmail:", "insa:")
MUTE_AFTER = 3          # refus d'affilée (sans aucune tâche gardée) avant de ne plus proposer les tâches d'un expéditeur
_SENDER = re.compile(r"^De : .*?([\w.+-]+@[\w-]+(?:\.[\w-]+)+)", re.M)


def mail_sender(text: str) -> str | None:
    """Adresse de l'expéditeur, lue sur la ligne « De : … » que l'ingestion met en tête du mail."""
    m = _SENDER.search(text)
    return m.group(1).lower() if m else None


def sender_muted(db: Database, sender: str) -> bool:
    """Ses tâches ont été ignorées au moins MUTE_AFTER fois et aucune n'a été gardée (planifiée ou faite)."""
    rejected, kept = db.sender_verdicts(sender)
    return rejected >= MUTE_AFTER and kept == 0


def extract_items(text: str, source_id: str, sensitivity: str) -> tuple[list[Task], list[Event]]:
    """Extrait puis enregistre les tâches nouvelles (pending) et les rendez-vous nouveaux (« proposed ») ;
    ignore ce qui est déjà connu."""
    db, _ = _need()
    ctx = project_service.extraction_context(db)  # projets actifs : l'IA peut proposer un rattachement
    sender = mail_sender(text) if source_id.startswith(MAIL_SOURCES) else None
    # le bot apprend des refus : les dernières tâches de mails ignorées sont données en contre-exemples
    avoid = [f"{title} (mail de {who})" for who, title in db.rejected_mail_tasks()] if sender else []
    # même chose pour les infos : celles jugées « pas utiles » sont des contre-exemples
    avoid_infos = [f"{i.title} (mail de {i.sender or '?'})" for i in db.dismissed_infos()] if sender else []
    cats = categories.known(db)                     # « rajoute dans chaps … » -> « [Cha] … »
    res = extract.extract_items(text, source_id, sensitivity, projects=ctx or None,  # type: ignore[arg-type]
                                avoid=avoid or None, avoid_infos=avoid_infos or None, categories=cats)
    if not sender and len(res.tasks) == 1:          # ce que l'utilisateur écrit lui-même : surnom dans le texte
        res.tasks[0].title = categories.prefixed(res.tasks[0].title, categories.guess(text, cats))
    tasks = dedupe.dedupe_tasks(res.tasks, db.list_tasks())  # ni déjà connue, ni répétée, ni une démarche
    if sender and tasks and sender_muted(db, sender):
        log.info("mail de %s : %d tâche(s) non proposée(s) (expéditeur dont les tâches sont toujours refusées)",
                 sender, len(tasks))
        tasks = []                                   # le mail reste en mémoire : on peut toujours poser des questions
    tasks = [project_service.attach_by_category(db, t) for t in tasks]  # préfixe = catégorie d'un projet
    for t in tasks:
        db.upsert_task(t)
        if sender:
            db.add_mail_origin(t.id, sender, datetime.now().astimezone())
        hint = res.hints.get(t.id)
        if hint and not t.project_id:
            project_service.propose(db, t, *hint)
        elif hint:  # déjà dans un projet par sa catégorie : l'IA peut suggérer l'étape
            project_service.propose_step(db, t, *hint)
    new_infos = res.infos
    if sender and (info_cases.skipped_sender(sender) or db.dismissed_count(sender) >= info_cases.MUTE_AFTER):
        new_infos = []                               # newsletter, ou expéditeur dont les infos sont jugées inutiles
    known = db.recent_infos(datetime.now().astimezone() - timedelta(days=30))
    for info in info_cases.keep(new_infos, known):   # une seule info par mail, jamais deux fois la même
        info.sender = sender
        db.add_info(info)
    events: list[Event] = []
    known = db.all_events()
    for e in res.events:
        if dedupe.find_event(e, known + events) is not None:
            continue
        if db.add_event_if_new(e):
            if _in_calendar(e):  # déjà noté à la main dans Google Agenda : on ne le repropose pas
                db.set_event_status(e.id, "added")
                continue
            events.append(e)
    return tasks, events


def _in_calendar(ev: Event) -> bool:
    """Un rendez-vous à la même heure (à 30 min près) est déjà dans l'agenda : même titre approximatif ou non,
    c'est le même (mail de rappel d'un rendez-vous déjà noté)."""
    try:
        sched = _need()[1]
        found = sched.calendar.agenda(ev.start - timedelta(minutes=30), ev.end)
    except Exception:  # noqa: BLE001 - agenda injoignable : on propose quand même, l'ajout revérifiera
        return False
    return any(abs((s - ev.start).total_seconds()) <= 1800 for s, _e, _t in found)


def add_event(event_id: str) -> str:
    """Crée l'événement dans Google Calendar à l'heure exacte (aucun replacement)."""
    db, sched = _need()
    ev = db.get_event(event_id)
    if ev is None:
        raise KeyError(event_id)
    if ev.calendar_event_id:  # déjà ajouté : un second clic ne recrée rien
        return fmt.event_card(ev, "📅 <b>Déjà dans l'agenda</b>")
    already = [t for s, e, t in sched.calendar.agenda(ev.start, ev.end)
               if abs((s - ev.start).total_seconds()) < 3600 and dedupe.same_title(t, ev.title)]
    if already:  # le même rendez-vous est déjà dans Google Agenda (ajouté à la main, ou par un autre biais)
        db.set_event_status(ev.id, "added")
        return fmt.event_card(ev, "📅 <b>Déjà dans l'agenda</b>")
    clash = sched.calendar.agenda(ev.start, ev.end)  # cours, sport... (les blocs du coach lui cèdent la place)
    cal_id = sched.calendar.create_fixed_event(ev)
    db.set_event_status(ev.id, "added", cal_id)
    msg = fmt.event_card(ev, "📅 <b>Ajouté à l'agenda</b>")
    if clash:
        msg += "\n⚠️ Tu as déjà quelque chose sur ce créneau."
    moved = sched.resolve_conflicts()  # le rendez-vous est obligatoire : le coach se réorganise autour
    return "\n\n".join([msg, *moved])


def ignore_event(event_id: str) -> str:
    _need()[0].set_event_status(event_id, "ignored")
    return "🗑 Événement ignoré."


def list_open_tasks() -> list[Task]:
    return _need()[0].list_tasks("pending", "scheduled")


def agenda_context() -> str:
    return _need()[1].agenda_context()


def weekly_recap() -> str:
    return _need()[1].weekly_text()


def today_agenda() -> str:
    return _need()[1].briefing_text()


def mark_done(task_id: str) -> bool:
    db, sched = _need()
    with sched.lock:  # pas pendant qu'un placement déplace les blocs de cette tâche
        task = db.get_task(task_id)
        if task is None:
            return False
        for b in db.list_blocks(task_id, open_only=True):
            if b.calendar_event_id:
                sched.calendar.delete_event(b.calendar_event_id)
            db.set_block_outcome(b.id, "done")
        db.set_task_status(task_id, "done")
    sched.task_done(task_id)
    return True


def schedule(task_id: str) -> str:
    db, sched = _need()
    task = db.get_task(task_id)
    if task is None:
        raise KeyError(task_id)
    if task.status in ("scheduled", "done", "dropped") and db.list_blocks(task_id, open_only=True):
        return f"📌 <b>Déjà planifiée</b> : {fmt.esc(task.title)}"  # un second clic ne replace rien
    if task.estimated_minutes > MAX_PLAN_MINUTES:   # un examen de 48 h remplirait l'agenda de créneaux de travail
        return (f"⚠️ <b>{fmt.esc(task.title)}</b> dure {fmt.dur(task.estimated_minutes)} : trop long pour être découpé en "
                "créneaux. Réduis sa durée (⏱ Durée) ou note-la comme rendez-vous dans l'agenda.")
    res = sched.schedule_tasks([task])
    if not res.blocks:
        return f"⚠️ Aucun créneau trouvé pour <b>{fmt.esc(task.title)}</b>."
    lines = [f"📌 <b>Planifiée</b> : {fmt.esc(task.title)}"]
    lines += [f"• {fmt.day_short(b.start)} {fmt.rng(b.start, b.end)}" for b in res.blocks]
    return "\n".join(lines)


def set_duration(task_id: str, minutes: int) -> str | None:
    """Fixe la durée ; si la tâche est déjà planifiée, ses blocs sont retirés et elle est replacée (texte du
    nouveau créneau), sinon rien d'autre ne change."""
    db, sched = _need()
    task = db.get_task(task_id)
    if task is None:
        raise KeyError(task_id)
    db.upsert_task(task.model_copy(update={"estimated_minutes": minutes}))
    blocks = db.list_blocks(task_id, open_only=True)
    if not blocks:
        return None
    for b in blocks:
        if b.calendar_event_id:
            sched.calendar.delete_event(b.calendar_event_id)
        db.delete_block(b.id)
    db.set_task_status(task_id, "pending")
    return schedule(task_id)


def infos_for(source_id: str) -> list:
    """Infos tirées d'une source (un mail) : la notification « ℹ️ Info » les annonce."""
    return _need()[0].infos_for(source_id)


_stakes_llm = None


def configure_stakes(llm) -> None:
    """IA qui note l'enjeu des tâches (appelée avec prompt, system=, json_mode=)."""
    global _stakes_llm
    _stakes_llm = llm


def rate_stakes() -> int:
    """Note l'enjeu (1 à 5) des tâches ouvertes pas encore notées ou modifiées. Retourne le nombre noté."""
    db, sched = _need()
    if _stakes_llm is None:
        return 0
    names = {p.id: p.name for p in db.list_projects()}
    return priorities.rate(db, _stakes_llm, db.list_tasks("pending", "scheduled"), names, sched.now())


def add_task(text: str, sensitivity: str) -> list[Task]:
    """« /task … » : crée la tâche écrite (date, durée et catégorie comprises par l'IA ; si elle n'en voit pas,
    le texte devient la tâche telle quelle). Jamais de rendez-vous ni d'info : c'est une tâche demandée."""
    db, sched = _need()
    cats = categories.known(db)
    source = "task:" + hashlib.sha256(f"{text}|{sched.now().isoformat()}".encode()).hexdigest()[:12]
    try:
        res = extract.extract_items(f"Tâche à ajouter (une seule) : {text}", source, sensitivity,  # type: ignore[arg-type]
                                    projects=project_service.extraction_context(db) or None, categories=cats)
        found = res.tasks[:1]
    except Exception:  # noqa: BLE001 - IA indisponible : la tâche est créée telle quelle, rien n'est perdu
        log.warning("/task : extraction impossible, tâche créée telle quelle", exc_info=True)
        res, found = None, []
    if not found:
        title = text.strip()
        found = [Task(title=title[:1].upper() + title[1:], source_id=source)]
    t = found[0]
    t.title = categories.prefixed(t.title, categories.guess(text, cats))
    t = project_service.attach_by_category(db, t)
    db.upsert_task(t)
    hint = res.hints.get(t.id) if res else None
    if hint and not t.project_id:
        project_service.propose(db, t, *hint)
    return [t]


def ensure_work_quota() -> int:
    """Crée et place les heures de job de la semaine (et de la suivante) si elles n'existent pas encore.
    Retourne le nombre de tâches créées."""
    db, sched = _need()
    new = work_quota.due_tasks({t.id for t in db.list_tasks()}, sched.now())
    if new:
        res = sched.schedule_tasks(new)
        for t in new:
            log.info("heures de job : « %s » créée (%d min non placées)", t.title, res.unplaced.get(t.id, 0))
    return len(new)


_rdv_llm = None
_vision = None


def configure_rdv(llm, vision=None) -> None:
    """IA du /rdv (texte -> rendez-vous) et lecture des photos (image -> texte)."""
    global _rdv_llm, _vision
    _rdv_llm, _vision = llm, vision


PHOTO_PROMPT = (
    "Retranscris en français tout le texte utile de cette image (dates, heures, lieux, noms, consignes), puis "
    "décris en une phrase ce que c'est (affiche, convocation, capture d'écran de message…). Texte brut, sans "
    "mise en forme."
)


def read_photo(path: str) -> str:
    """Ce qu'on lit sur la photo (texte + une phrase de description) ; vide si la lecture est impossible."""
    if _vision is None:
        return ""
    try:
        return (_vision(path, PHOTO_PROMPT) or "").strip()
    except Exception:  # noqa: BLE001 - quota ou réseau : la photo reste rangée, rien n'est perdu
        log.warning("lecture de la photo impossible", exc_info=True)
        return ""


def add_rdv(text: str, sensitivity: str) -> tuple[str, list, str | None]:
    """« /rdv … » : (message, boutons, id du rendez-vous qui attend son heure ou None)."""
    db, sched = _need()
    llm = _rdv_llm
    if llm is None:
        return "⚠️ L'IA des rendez-vous n'est pas configurée.", [], None
    p = rdv.parse(text, lambda prompt, **k: llm(prompt, sensitivity=sensitivity, **k), sched.now())
    if p is None:
        return ("🤔 Je n'ai pas compris le rendez-vous. Essaie par exemple : "
                "<code>/rdv dentiste jeudi 14h30 à Villeurbanne</code>"), [], None
    if p.day is None:
        return (f"📅 <b>{fmt.esc(p.title)}</b> : je n'ai pas trouvé de date. Renvoie-le avec la date, "
                f"par exemple <code>/rdv {fmt.esc(p.title.lower())} jeudi 14h</code>"), [], None
    source = "rdv:" + hashlib.sha256(f"{text}|{sched.now().isoformat()}".encode()).hexdigest()[:12]
    ev = rdv.to_event(p, source)
    db.add_event_if_new(ev)
    if p.start is None:                                 # pas d'heure écrite : on la demande
        db.set_event_status(ev.id, "draft")
        return (f"📅 <b>{fmt.esc(ev.title)}</b> · {fmt.day_long(ev.start)}"
                + (f"\n📍 {fmt.esc(ev.location)}" if ev.location else "")
                + "\n🕐 À quelle heure ? Choisis ci-dessous, ou réponds par exemple <code>16h30</code>."),\
            rdv.hour_buttons(ev.id), ev.id
    return add_event(ev.id), [], None


def rdv_set_time(event_id: str, hh: int, mm: int) -> str:
    """Heure choisie pour un rendez-vous qui l'attendait : il part dans l'agenda."""
    db, _ = _need()
    ev = db.get_event(event_id)
    if ev is None:
        return "Rendez-vous introuvable."
    if ev.calendar_event_id:
        return fmt.event_card(ev, "📅 <b>Déjà dans l'agenda</b>")
    new = rdv.at_hour(ev, hh, mm)
    db.set_event_times(event_id, new.start, new.end)
    return add_event(event_id)


AUTOPLAN_BATCH = 12          # tâches placées par passage (le reste au passage suivant)
ASK_MAX = 8                  # tâches listées dans la question du lundi


def _current_step(db: Database) -> dict[str, str | None]:
    """Projet -> étape en cours (la première ouverte, par position) ; None si le projet n'a pas d'étape."""
    out: dict[str, str | None] = {}
    for p in db.list_projects("active", "paused"):
        ms = sorted(db.list_milestones(p.id), key=lambda m: m.position)
        out[p.id] = next((m.id for m in ms if m.status == "open"), None) if ms else None
    return out


def _to_place(db: Database) -> list[Task]:
    """Tâches ouvertes sans créneau que le bot doit placer : pas proposées par un mail, pas trop longues ; dans
    un projet à étapes, seulement celles de l'étape en cours (les suivantes viendront à leur tour)."""
    steps = _current_step(db)
    busy = {b.task_id for b in db.list_blocks(open_only=True)}
    out = []
    for t in db.list_tasks("pending", "scheduled"):
        if t.id in busy or t.estimated_minutes > MAX_PLAN_MINUTES:
            continue
        if t.project_id in steps and steps[t.project_id] is not None and t.milestone_id != steps[t.project_id]:
            continue
        out.append(t)
    return out


def autoplan() -> int:
    """Place tout seul les tâches ouvertes sans créneau (sans déplacer les autres, sans message). Une tâche qui ne
    tient pas n'est réessayée que le lendemain ; elle est demandée le lundi. Retourne le nombre de tâches placées."""
    db, sched = _need()
    day = sched.now().date().isoformat()
    todo = [t for t in _to_place(db) if not db.has_notification(f"autoplan:{day}:{t.id}")][:AUTOPLAN_BATCH]
    if not todo:
        return 0
    res = sched.schedule_tasks(todo, quiet=True)
    placed = {b.task_id for b in res.blocks}
    for t in todo:
        if t.id not in placed:
            db.claim_notification(f"autoplan:{day}:{t.id}")   # rien avant demain pour celle-ci
    return len(placed)


def unsure_tasks() -> list[Task]:
    """Tâches que le bot n'a pas su placer (pas de place avant l'échéance, ou trop longues)."""
    db, _ = _need()
    busy = {b.task_id for b in db.list_blocks(open_only=True)}
    steps = _current_step(db)
    out = []
    for t in db.list_tasks("pending"):
        if t.id in busy:
            continue
        if t.project_id in steps and steps[t.project_id] is not None and t.milestone_id != steps[t.project_id]:
            continue
        out.append(t)
    return out


def monday_question(notify, now: datetime | None = None) -> bool:
    """Le lundi (à partir de 8h30), une fois : « je ne sais pas où mettre ces tâches », avec un choix par tâche."""
    db, sched = _need()
    now = now or sched.now()
    if now.weekday() != 0 or now.time() < datetime.strptime("08:30", "%H:%M").time():
        return False
    todo = unsure_tasks()
    if not todo or not db.claim_notification(f"weekask:{now.date().isoformat()}"):
        return False
    lines = ["🗓 <b>Début de semaine</b> : je ne sais pas où mettre ces tâches. Que veux-tu en faire ?"]
    buttons = []
    for i, t in enumerate(todo[:ASK_MAX], 1):
        why = (f"trop longue ({fmt.dur(t.estimated_minutes)})" if t.estimated_minutes > MAX_PLAN_MINUTES
               else f"pas de place avant {fmt.when(t.due)}" if t.due else "pas de place cette semaine")
        lines.append(f"{i}. <b>{fmt.esc(t.title)}</b> · <i>{why}</i>")
        buttons.append([(f"📌 {i} cette semaine", f"plan:{t.id}"), (f"⏭ {i} semaine pro", f"tnw:{t.id}"),
                        (f"🗑 {i}", f"ign:{t.id}")])
    if len(todo) > ASK_MAX:
        lines.append(f"<i>+ {len(todo) - ASK_MAX} autre(s) dans « À trier » sur le site</i>")
    notify("\n".join(lines), buttons)
    return True


PRIORITIES = ("low", "medium", "high")


def edit_task(task_id: str, f: dict) -> str:
    """Formulaire « Modifier » : titre, matière, projet et étape, date (échéance ou jour précis), durée, priorité,
    description. Si le moment, la durée ou le titre changent, les créneaux sont refaits."""
    from datetime import date as _date, time as _time
    db, sched = _need()
    t = db.get_task(task_id)
    if t is None:
        return "Tâche introuvable."
    name = str(f.get("name", "")).strip()
    if not name:
        return "⚠️ Le titre ne peut pas être vide."
    cat = str(f.get("cat", "")).strip()
    code = categories.code_of(cat, categories.known(db)) or (cat or None)
    m = focus_rules.SUBJECT_RE.match(name)
    title = categories.prefixed(name[m.end():].strip() if m else name, code) if code else (
        name[m.end():].strip() if m else name)
    pid = str(f.get("project", "")).strip() or None
    if pid and db.get_project(pid) is None:
        pid = None
    mid = str(f.get("milestone", "")).strip() or None
    if mid and (not pid or (ms := db.get_milestone(mid)) is None or ms.project_id != pid):
        mid = None
    due, not_before = None, None
    raw = str(f.get("date", "")).strip()
    if raw:
        try:
            d = _date.fromisoformat(raw)
        except ValueError:
            return "⚠️ Date illisible."
        due = datetime.combine(d, _time(23, 59, 59), tzinfo=sched.tz)
        if f.get("mode") == "on":
            not_before = datetime.combine(d, _time(0, 0), tzinfo=sched.tz)
    try:
        minutes = min(max(int(f.get("minutes", t.estimated_minutes)), 5), 24 * 60)
    except (TypeError, ValueError):
        minutes = t.estimated_minutes
    prio = str(f.get("priority", t.priority))
    prio = prio if prio in PRIORITIES else t.priority
    desc = str(f.get("description", "")).strip()
    new = t.model_copy(update={"title": title, "project_id": pid, "milestone_id": mid, "due": due,
                               "not_before": not_before, "estimated_minutes": minutes, "priority": prio,
                               "description": desc})
    db.upsert_task(new)
    if desc == "" and t.description:
        db.clear_task_description(task_id)
    moved = (new.title, new.due, new.not_before, new.estimated_minutes) != (t.title, t.due, t.not_before,
                                                                           t.estimated_minutes)
    blocks = db.list_blocks(task_id, open_only=True)
    if moved and blocks and new.status in ("pending", "scheduled"):
        for b in blocks:
            if b.calendar_event_id:
                sched.calendar.delete_event(b.calendar_event_id)
            db.delete_block(b.id)
        db.set_task_status(task_id, "pending")
        if minutes <= MAX_PLAN_MINUTES:
            return f"✏️ <b>{fmt.esc(new.title)}</b> modifiée.\n" + schedule(task_id)
    return f"✏️ <b>{fmt.esc(new.title)}</b> modifiée."


def remove_event(event_id: str) -> str:
    """« Supprimer » un rendez-vous ajouté par le bot : il quitte l'agenda du site et Google Agenda."""
    db, sched = _need()
    ev = next((e for e in db.list_events("added") if e.id == event_id), None)
    if ev is None:
        return "Rendez-vous introuvable (déjà retiré ?)."
    if ev.calendar_event_id:
        try:
            sched.calendar.delete_event(ev.calendar_event_id)
        except Exception:  # noqa: BLE001 - déjà supprimé à la main dans Google : rien à faire de plus
            log.warning("rendez-vous %s : suppression Google impossible", event_id, exc_info=True)
    db.set_event_status(event_id, "removed")
    return f"🗑 <b>{fmt.esc(ev.title)}</b> est retiré de l'agenda."


MOVE_MIN, MOVE_MAX = 15, 12 * 60          # durée d'un créneau déplacé, en minutes


def _local(text: str | None, tz) -> datetime | None:
    if not text:
        return None
    d = datetime.fromisoformat(str(text).strip())
    return d.replace(tzinfo=tz) if d.tzinfo is None else d.astimezone(tz)


def move_item(ref: str, start: str, end: str | None = None) -> str:
    """Agenda du site : un créneau glissé au doigt. `ref` = « b:<bloc> » (tâche planifiée, heures de job) ou
    « e:<rendez-vous> ». Le créneau est posé à l'heure demandée (et épinglé) ; le bot range les autres autour."""
    db, sched = _need()
    kind, _, item_id = (ref or "").partition(":")
    try:
        new_start, new_end = _local(start, sched.tz), _local(end, sched.tz)
    except ValueError:
        return "⚠️ Heure illisible."
    if new_start is None:
        return "⚠️ Heure manquante."
    with sched.lock:
        if kind == "b":
            b = db.get_block(item_id)
            task = db.get_task(b.task_id) if b else None
            if b is None or task is None or b.outcome is not None:
                return "Créneau introuvable (déjà fait ou déplacé ?)."
            new_end = new_end or new_start + (b.end - b.start)
            minutes = (new_end - new_start).total_seconds() / 60
            if not MOVE_MIN <= minutes <= MOVE_MAX:
                return "⚠️ Durée impossible (entre 15 min et 12 h)."
            db.set_block_times(b.id, new_start, new_end, pinned=True)
            if b.calendar_event_id:
                try:
                    sched.calendar.move_event(b.calendar_event_id, new_start, new_end)
                except Exception:  # noqa: BLE001 - le site garde la nouvelle heure ; Google suivra au prochain passage
                    log.warning("bloc %s : déplacement Google impossible", b.id, exc_info=True)
            name = work_quota.label(task) if work_quota.is_quota(task) else task.title
            notes = sched.make_room(new_start, new_end, keep=b.id)
            if work_quota.is_quota(task):
                day = new_start.date()
                used = sum(x.minutes for x in db.list_blocks(open_only=False)
                           if x.task_id.startswith(work_quota.PREFIX) and x.outcome in (None, "done")
                           and x.start.astimezone(sched.tz).date() == day)
                if used > work_quota.DAILY_MAX:
                    notes.append(f"⚠️ Ça fait {fmt.dur(used)} de job ce jour-là (d'habitude 3 h au plus).")
        elif kind == "e":
            ev = next((e for e in db.list_events("added") if e.id == item_id), None)
            if ev is None:
                return "Rendez-vous introuvable."
            new_end = new_end or new_start + (ev.end - ev.start)
            minutes = (new_end - new_start).total_seconds() / 60
            if not MOVE_MIN <= minutes <= MOVE_MAX:
                return "⚠️ Durée impossible (entre 15 min et 12 h)."
            db.set_event_times(ev.id, new_start, new_end)
            if ev.calendar_event_id:
                try:
                    sched.calendar.move_event(ev.calendar_event_id, new_start, new_end)
                except Exception:  # noqa: BLE001
                    log.warning("rendez-vous %s : déplacement Google impossible", ev.id, exc_info=True)
            name = ev.title
            notes = sched.resolve_conflicts()
        else:
            return "Ce créneau ne se déplace pas (cours de l'école ou agenda importé)."
    try:
        clash = [t for s, e, t in sched.calendar.agenda(new_start, new_end)
                 if s < new_end and e > new_start and not agenda_rules.is_hidden(t, s)] if kind == "b" else []
    except Exception:  # noqa: BLE001 - agenda injoignable : pas d'avertissement, le déplacement est fait
        clash = []
    head = (f"↔️ <b>{fmt.esc(name)}</b> : {fmt.day_short(new_start)} "
            f"{fmt.hm(new_start)}–{fmt.hm(new_end)}")
    if clash:
        head += f"\n⚠️ Ça chevauche « {fmt.esc(clash[0])} »."
    return "\n".join([head, *notes])


def hide_occurrence(key: str) -> str:
    """« Masquer cet événement » : cette séance seule disparaît (agenda et planning) ; Google n'est pas touché."""
    _need()[0].hide_occurrence(key)
    title = key.split("|", 1)[-1]
    return f"🙈 <b>{fmt.esc(title)}</b> (cette séance) est masqué : ce créneau est libre."


def unhide_occurrence(key: str) -> str:
    _need()[0].unhide_occurrence(key)
    return f"👀 <b>{fmt.esc(key.split('|', 1)[-1])}</b> réapparaît dans l'agenda."


def hide_course(title: str) -> str:
    """« Masquer ce cours » : toutes ses séances disparaissent de l'agenda et leurs heures deviennent libres."""
    _need()[0].hide_course(title)
    return f"🙈 <b>{fmt.esc(title)}</b> est masqué : ses séances n'apparaissent plus et ces heures sont libres."


def unhide_course(title: str) -> str:
    _need()[0].unhide_course(title)
    return f"👀 <b>{fmt.esc(title)}</b> réapparaît dans l'agenda."


def dismiss_info(info_id: str) -> str:
    """« 👎 Pas utile » : l'info quitte l'onglet et devient un contre-exemple ; après MUTE_AFTER infos inutiles
    d'un même expéditeur, ses mails ne donnent plus d'info (ils restent en mémoire pour les questions)."""
    db, _ = _need()
    info = db.dismiss_info(info_id)
    if info is None:
        return "Info introuvable."
    text = f"👎 Noté : je ne t'enverrai plus ce genre d'info (« {fmt.esc(info.title)} »)."
    if info.sender and db.dismissed_count(info.sender) >= info_cases.MUTE_AFTER:
        text += f"\nLes mails de {fmt.esc(info.sender)} ne donnent plus d'info."
    return text


def archive_info(info_id: str) -> str:
    """« C'est noté » : l'info est rangée (hors de l'onglet et de la pastille), sans compter comme « pas utile »."""
    info = _need()[0].archive_info(info_id)
    if info is None:
        return "Info introuvable."
    return f"✓ Rangée : « {fmt.esc(info.title)} »."


def unarchive_info(info_id: str) -> str:
    info = _need()[0].archive_info(info_id, on=False)
    if info is None:
        return "Info introuvable."
    return f"↩ « {fmt.esc(info.title)} » est de retour dans les infos."


def ignore(task_id: str) -> None:
    _need()[1].drop_task(task_id)


def confirm(task_id: str) -> bool:
    """Garde une tâche proposée par un mail : elle entre dans la liste des tâches."""
    return _need()[0].confirm_task(task_id)


def ignore_proposed() -> int:
    """« Tout ignorer » dans À trier : jette toutes les tâches de mails encore proposées."""
    db, sched = _need()
    todo = db.proposed_tasks()
    for t in todo:
        sched.drop_task(t.id)
    return len(todo)


def restore_task(task_id: str) -> str:
    """Annule un « fait » ou un « ignoré » : la tâche revient dans la liste. Ses créneaux ont été retirés de
    l'agenda : elle revient à planifier."""
    db, _ = _need()
    task = db.get_task(task_id)
    if task is None:
        raise KeyError(task_id)
    if task.status in ("pending", "scheduled"):
        return f"↩️ <b>{fmt.esc(task.title)}</b> est déjà dans la liste."
    db.set_task_status(task_id, "scheduled" if db.list_blocks(task_id, open_only=True) else "pending")
    db.confirm_task(task_id)
    return f"↩️ Annulé : <b>{fmt.esc(task.title)}</b> est de retour dans la liste (à replanifier si elle avait un créneau)."


def schedule_step(milestone_id: str) -> str:
    """Planifie d'un coup toutes les tâches sans créneau d'une étape de projet."""
    db, sched = _need()
    m = db.get_milestone(milestone_id)
    if m is None:
        raise KeyError(milestone_id)
    todo = [t for t in db.list_project_tasks(m.project_id)
            if t.milestone_id == m.id and t.status == "pending" and not db.list_blocks(t.id, open_only=True)]
    if not todo:
        return f"📌 Rien à planifier dans « {fmt.esc(m.title)} » : tout a déjà un créneau."
    res = sched.schedule_tasks(todo)
    placed = {b.task_id for b in res.blocks}
    s = "s" if len(placed) > 1 else ""
    lines = [f"📌 <b>{len(placed)} tâche{s} planifiée{s}</b> dans « {fmt.esc(m.title)} »"]
    lines += [f"• {fmt.day_short(b.start)} {fmt.rng(b.start, b.end)}" for b in sorted(res.blocks, key=lambda b: b.start)[:12]]
    if len(placed) < len(todo):
        lines.append(f"⚠️ {len(todo) - len(placed)} sans créneau trouvé.")
    return "\n".join(lines)


def report_outcome(block_id: str, outcome: str) -> str:
    sched = _need()[1]
    if outcome == "done":
        return sched.mark_done(block_id)
    if outcome == "next_week":
        return sched.report(block_id, "rescheduled", "next_week")
    return sched.report(block_id, outcome)


def review_pick(task_id: str) -> str:
    """Revue du soir : ⭐ cette tâche est la priorité de demain."""
    db, sched = _need()
    return review.pick(db, sched, task_id)


def review_done() -> str:
    db, sched = _need()
    return review.done(db, sched.now())


def review_ping(notify, url: str | None) -> bool:
    db, sched = _need()
    return review.ping(db, sched.now(), notify, url)


def postpone_task(task_id: str, when: str = "tomorrow") -> str:
    """Report d'une tâche entière : `tomorrow` (au plus tôt demain) ou `next_week` (lundi prochain)."""
    return _need()[1].postpone_task(task_id, when)


def replan_all() -> str:
    """Refait tout le planning des blocs pas encore commencés."""
    return _need()[1].replan_all()


def resolve(action: str, task_id: str) -> str:
    """Boutons « Redécouper » / « Abandonner » envoyés par le scheduler."""
    return _need()[1].handle_callback(f"{action}:{task_id}")


def focus() -> tuple[str, list[list[tuple[str, str]]]]:
    """Le focus du moment : (texte HTML, boutons)."""
    return _need()[1].focus_card(now_mode=True)


def adjust_importance(task_id: str, up: bool) -> tuple[str, list[list[tuple[str, str]]]]:
    """Boutons ⬆ (`up`) / ⬇ : corrige l'importance d'une tâche, renvoie le focus recalculé."""
    return _need()[1].adjust_importance(task_id, up)


def start_now(task_id: str) -> str:
    """Bouton « Je m'y mets » d'une relance : replace la tâche au plus tôt."""
    return _need()[1].start_now(task_id)


def project_proposal(task_id: str) -> tuple[str, list[list[tuple[str, str]]]] | None:
    """(ligne « 📁 Projet … ? », boutons) à ajouter à la carte d'une tâche, ou None."""
    return project_service.proposal_card(_need()[0], task_id)


def project_pick(action: str, task_id: str, arg: str | None) -> tuple[str, list[list[tuple[str, str]]]]:
    """Boutons de la proposition de rattachement (`pjok`, `pjwho`, `pjset`, `pjms`, `pjno`)."""
    db, sched = _need()
    return project_service.pick(db, action, task_id, arg, sched.now())


# --- entretien de définition d'un projet ------------------------------------------------
_interview = None
_interview_cfg: dict = {"llm": None, "sensitivity": "private", "subjects": {}}


def configure_projects(llm, sensitivity: str = "private", subjects: dict[str, str] | None = None) -> None:
    """Branche l'IA (par ex. `router.complete`) et la table des matières Notion sur l'entretien (cf. run.py)."""
    global _interview
    _interview_cfg.update(llm=llm, sensitivity=sensitivity, subjects=subjects or {})
    _interview = None


def _iv():
    global _interview
    if _interview is None:
        from coach.project_interview import Interview
        _interview = Interview(_need()[0], _interview_cfg["llm"], _interview_cfg["sensitivity"],
                               _interview_cfg["subjects"], _need()[1].now)
    return _interview


def interview_active() -> bool:
    return _iv().active()


def interview_start() -> list[tuple[str, list[list[tuple[str, str]]]]]:
    return _iv().start()


def interview_text(text: str) -> list[tuple[str, list[list[tuple[str, str]]]]]:
    return _iv().on_text(text)


def interview_callback(rest: str) -> list[tuple[str, list[list[tuple[str, str]]]]]:
    return _iv().on_callback(rest)


def interview_cancel() -> list[tuple[str, list[list[tuple[str, str]]]]]:
    return _iv().cancel()


def task_folders() -> list[list[tuple[str, str]]]:
    """Boutons « dossier » de /tasks : un par projet ayant des tâches ouvertes."""
    return project_service.task_folders(_need()[0])


def project_tasks_view(project_id: str) -> tuple[str, list[list[tuple[str, str]]]]:
    return project_service.open_tasks_view(_need()[0], project_id)


def projects_overview() -> tuple[str, list[list[tuple[str, str]]]]:
    db, sched = _need()
    return project_service.overview(db, sched.now())


def project_action(kind: str, rest: str) -> tuple[str, list[list[tuple[str, str]]]]:
    """Boutons `pjv:` (détail), `pm:` (étapes), `pp:` (pause, reprise, fin, correction)."""
    if kind == "pm" and rest.startswith("add:"):
        return _iv().begin_add_milestone(rest[4:])[0]
    if kind == "pp" and rest.startswith("fix:"):
        return _iv().begin_fix_project(rest[4:])[0]
    db, sched = _need()
    if kind == "pm" and rest.startswith("ok:"):
        step = db.get_milestone(rest[3:])
        was_open = step is not None and step.status == "open"
        text, buttons = project_service.act(db, kind, rest, sched.now())
        if was_open:  # étape franchie à l'instant : l'assistant propose la suite (jamais bloquant)
            try:
                more = project_assistant.after_milestone_crossed(
                    db, _interview_cfg["llm"], _interview_cfg["sensitivity"], step.project_id, sched.now())
            except Exception:  # noqa: BLE001
                log.warning("assistant de projet : suggestions impossibles", exc_info=True)
                more = None
            if more:
                return f"{text}\n\n{more[0]}", more[1] + buttons
        return text, buttons
    return project_service.act(db, kind, rest, sched.now())


# --- assistant de projet (suggestions, rangement) ---------------------------------------------

def _plan_task(task_id: str) -> list:
    """Place la tâche avec le planificateur (comme le bouton « Planifier ») ; renvoie les blocs ([] : aucun créneau)."""
    db, sched = _need()
    task = db.get_task(task_id)
    if task is None:
        return []
    placed = db.list_blocks(task_id, open_only=True)
    if placed:
        return placed   # déjà placée (double appui) : on ne replace rien, comme `schedule`
    return list(sched.schedule_tasks([task]).blocks)


def assistant_action(kind: str, rest: str) -> tuple[str, list[list[tuple[str, str]]]]:
    """Boutons `ps:` (suggestions de tâches) et `pa:` (rangement dans les étapes)."""
    db, sched = _need()
    action, _, arg = rest.partition(":")
    if kind == "ps" and action == "go":   # hors du verrou des clics : l'appel IA peut être lent
        return project_assistant.go(db, _interview_cfg["llm"], _interview_cfg["sensitivity"], arg, sched.now())
    if kind == "ps":
        return project_assistant.click(db, action, arg, sched.now(), plan=_plan_task)
    if kind == "pa" and action == "mk":   # hors du verrou des clics : l'appel IA peut être lent
        return project_assistant.fill_steps(db, _interview_cfg["llm"], _interview_cfg["sensitivity"], arg, sched.now())
    if kind == "pa" and action == "rng":
        return project_assistant.rank_batch(db, _interview_cfg["llm"], _interview_cfg["sensitivity"], arg, sched.now())
    if kind == "pa" and action in ("ok", "no", "all", "none"):
        return project_assistant.rank_click(db, action, arg, sched.now())
    return "❓ Action inconnue.", []


def projects_idle_check(notify) -> int:
    """Tâche planifiée (toutes les 15 min) : propose la suite des projets actifs sans tâche ouverte."""
    db, sched = _need()
    now = sched.now()
    hours = sched.rules.reminder_window(now.date())
    if not (hours.start <= now.time() < hours.end):
        return 0   # pas de proposition la nuit : elle attendrait l'utilisateur au réveil (les clics, eux, restent libres)
    return project_assistant.idle_check(db, _interview_cfg["llm"], _interview_cfg["sensitivity"], notify, sched.now())


def projects_watch(notify) -> int:
    """Tâche planifiée (toutes les 30 min) : prévient d'un projet actif qui stagne ou dont le rendu approche."""
    db, sched = _need()
    now = sched.now()
    hours = sched.rules.reminder_window(now.date())
    if not (hours.start <= now.time() < hours.end):
        return 0   # pas d'alerte la nuit : elle attendrait l'utilisateur au réveil
    return project_watch.watch(db, notify, now)

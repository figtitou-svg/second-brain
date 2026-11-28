"""Lance tout : bot Telegram + coach (relances, briefing) + Gmail + Drive + Notion + surveillance.

    python run.py            # tout
    python run.py --no-gmail # sans Gmail
"""
from __future__ import annotations

import argparse
import asyncio
import functools
import json
import logging
import os
import urllib.request
from datetime import datetime, timedelta

from dotenv import load_dotenv

load_dotenv()

import health  # noqa: E402
import journal  # noqa: E402
import quota  # noqa: E402
import repeat_guard  # noqa: E402
from bot.handlers import BotService  # noqa: E402
from bot.main import build_application, load_config  # noqa: E402
from bot.ports import CoachAdapter, MemoryAdapter, RouterAdapter  # noqa: E402
from coach import fmt, focus, store  # noqa: E402
from coach.calendar_client import GoogleCalendarClient  # noqa: E402
from coach.db import Database  # noqa: E402
from coach.rules import load_rules  # noqa: E402
from coach.scheduler import CoachScheduler  # noqa: E402
from web import data as web_data, live as web_live, news as web_news, notifylog, server as web_server, shorten  # noqa: E402
from web import system as web_system  # noqa: E402

log = logging.getLogger("run")

# le scheduler parle `done:/notfinished:/postpone:`, le bot `ok:/nf:/rep:/nw:`
_CB = {"done": "ok", "notfinished": "nf", "postpone": "rep", "nextweek": "nw"}


def _telegram_notify(token: str, chat_id: int):
    def notify(text: str, buttons=None) -> bool:
        """Envoie le message ; False si Telegram ne l'a pas reçu (l'erreur est journalisée, jamais levée)."""
        body: dict = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
        if buttons:
            rows = buttons if isinstance(buttons[0], list) else [buttons]
            body["reply_markup"] = {"inline_keyboard": [
                [{"text": label, "callback_data": _tr(cb)} for label, cb in row] for row in rows]}
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=15).read()
            return True
        except Exception:
            log.exception("envoi Telegram échoué")
            return False
    return notify


def _tr(cb: str) -> str:
    action, _, rest = cb.partition(":")
    return f"{_CB.get(action, action)}:{rest}"


def web_deps(service: BotService, db: Database, sched: CoachScheduler, hl: health.Health,
             errors: web_system.ErrorLog, bus: web_live.Bus | None = None, news=None,
             runlog=None, next_runs=None, run_now=None) -> web_server.Deps:
    """Ce que lit la page web : le même service, la même base et le même planificateur que le bot."""
    agenda = web_data.AgendaCache(sched.calendar.agenda)
    notes = web_data.MemoryNotes()
    return web_server.Deps(
        svc=service,
        home=lambda: web_data.build_home(db, sched, agenda, sched.now(), notes=notes,
                                         brief=(lambda now: news.brief(now.date().isoformat())) if news else None),
        machine=web_system.machine,
        errors=errors,
        components=hl.snapshot,
        quota=quota.report,
        views=web_data.Views(db, sched, agenda, notes=notes), bus=bus,
        runlog=runlog, next_runs=next_runs, run_now=run_now)


def start_web(deps: web_server.Deps | None):
    """La page web ne doit jamais empêcher le bot de démarrer."""
    try:
        return web_server.start(deps)
    except Exception:  # noqa: BLE001
        log.exception("page web : démarrage impossible, le bot continue sans elle")
        return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-gmail", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO)
    for noisy in ("httpx", "httpcore"):  # leurs URLs contiennent le token Telegram
        logging.getLogger(noisy).setLevel(logging.WARNING)
    errors = web_system.ErrorLog()          # erreurs récentes, affichées dans la section Système
    logging.getLogger().addHandler(errors)

    cfg = load_config()
    # `db` n'existe pas encore : l'alerte de démarrage part avant (elle n'est alors simplement pas journalisée,
    # `record` avale l'erreur). Ordre d'origine conservé : startup_check d'abord, Database() ensuite.
    db: Database | None = None
    # l'unique `notify` du programme : envoie via Telegram et journalise (sans jamais gêner l'envoi)
    bus = web_live.Bus()                    # le direct du site : un seul bus, partagé par notify et la page web
    # Telegram reçoit la version courte (titre + 2 lignes + lien vers le site) ; le journal garde le texte complet
    telegram = shorten.shortened(_telegram_notify(cfg.token, cfg.allowed_user_id), shorten.site_url())
    notify = notifylog.logged(telegram, lambda: db, _tr,
                              on_logged=lambda i, text, rows: bus.publish("bot", {"id": i, "text": text, "buttons": rows}))
    # anti-répétition : un message envoyé en boucle est bloqué au 3e envoi identique en 2 h, et signalé
    notify = guard = repeat_guard.RepeatGuard(notify)
    hl = health.Health(notify)
    guard.on_block = lambda key, n: hl.fail("repeat", RuntimeError(f"message envoyé {n} fois en 2 h : {key[:100]}"))
    guard.on_clear = lambda: hl.ok("repeat")
    health.set_instance(hl)
    health.startup_check(notify)

    db = Database()
    try:
        db.purge_notifications(datetime.now(notifylog.TZ) - timedelta(days=30))
    except Exception:  # noqa: BLE001 - la purge ne doit pas empêcher le démarrage
        log.warning("journal des notifications : purge impossible", exc_info=True)
    sched = CoachScheduler(db, GoogleCalendarClient.from_env(), load_rules(), notify)
    store.configure(db, sched)
    from llm_router import router  # l'IA ne sert qu'à reformuler la raison du focus (sinon raison calculée)
    # délai court côté HTTP aussi : un fournisseur muet ne garde pas son fil de reformulation pendant 10 min
    sched.explain_fn = functools.partial(router.complete, timeout=focus.EXPLAIN_TIMEOUT)
    sched.explain_sensitivity = "public" if router.cloud_allowed_for_notes() else "private"
    import notion_sync  # table des matières Notion : « Stage 3IF » -> préfixe `Stg`
    store.configure_projects(router.complete, sched.explain_sensitivity, notion_sync.SHORT)

    from apscheduler.schedulers.background import BackgroundScheduler
    bg = BackgroundScheduler(timezone=sched.tz)

    from runlog import open_runlog
    runlog = open_runlog()

    def counted(fmt: str, fn):
        """Tâche qui journalise son compte et le renvoie (colonne « résultat » de la page Système)."""
        def job():
            n = fn()
            log.info(fmt, n)
            return n
        return job

    def add(component: str, fn, minutes: float) -> None:
        bg.add_job(health.guard(hl, component, fn, runlog=runlog), "interval", minutes=minutes,
                   next_run_time=sched.now(), max_instances=1, coalesce=True, id=component)

    add("coach", sched.tick, 5)                                  # relances, briefing, récap du dimanche
    add("heartbeat", lambda: health.beat(), 1)                    # détecte les coupures au prochain démarrage
    add("quota", lambda: quota.check_thresholds(notify, db.claim_notification), 10)
    add("journal", journal.flush_pending, 10)                     # renvoie les notes en attente vers Google Docs
    add("projects", lambda: store.projects_idle_check(notify), 15)  # propose la suite des projets sans tâche ouverte
    add("pwatch", lambda: store.projects_watch(notify), 30)         # prévient d'un projet qui stagne ou dont le rendu approche
    add("job_hours", store.ensure_work_quota, 60)                   # 10 h / semaine pour Franck : créées et placées
    add("autoplan", counted("placement auto : %d tâche(s) placée(s)", store.autoplan), 15)
    add("weekask", lambda: store.monday_question(notify), 30)       # lundi : les tâches que le bot ne sait pas placer
    # enjeu des tâches (1 à 5) noté par Groq d'abord : titre, catégorie, projet, échéance seulement (jamais un mail)
    store.configure_stakes(functools.partial(router.complete, sensitivity="public", prefer_fallback=True, timeout=40))
    # /rdv : texte -> rendez-vous (même confidentialité que les notes) ; photos lues par une IA d'image (Groq, Gemini)
    store.configure_rdv(functools.partial(router.complete, prefer_fallback=True, timeout=40),
                        functools.partial(router.read_image, timeout=60))
    add("stakes", counted("enjeu : %d tâche(s) notée(s)", store.rate_stakes), 30)
    add("review", lambda: store.review_ping(notify, shorten.site_url()), 15)   # 21 h : la revue du soir
    news = web_news.NewsCache()                                     # résumé du jour (flux RSS publics + IA)
    news.load_brief()
    brief_llm = functools.partial(router.complete, sensitivity="public", prefer_fallback=True, timeout=60)

    def news_job() -> int:
        n = news.refresh()
        log.info("actus : %d titre(s)", n)
        if news.update_brief(brief_llm, sched.now()):
            log.info("actus : résumé du jour écrit")
        return n
    if news.feeds:
        add("news", news_job, 60)

    if not args.no_gmail:
        import ingest_gmail
        gmail = ingest_gmail.build_service()
        add("gmail", counted("gmail : %d nouveau(x) mail(s)", lambda: ingest_gmail.poll(gmail, notify)), 15)
        import ingest_imap
        if ingest_imap.config() is not None:            # boîte INSA : seulement si les identifiants sont dans .env
            add("insa_mail", counted("mail INSA : %d nouveau(x) mail(s)", lambda: ingest_imap.poll(notify)), 15)

    import notion_checklist             # cases cochées dans Notion -> tâches terminées (lecture seule)
    checklist = notion_checklist.config()
    if checklist is not None:
        boxes = notion_checklist.HttpBlocks(checklist[0])
        add("notion_cases", counted("notion (cases) : %d tâche(s) terminée(s)", lambda: notion_checklist.sync(
            db, boxes, checklist[1], lambda tid: store.mark_done(tid))), 30)

    if os.getenv("DRIVE_ENABLED", "true").strip().lower() == "true":
        import drive_sync

        def drive_job() -> None:
            for r in drive_sync.sync(drive_sync.get_drive()):
                where = drive_sync.FOLDERS[r.folder_key][0] if r.folder_key else "Inbox"
                notify(f"📁 <b>Drive</b> : {fmt.esc(r.filename)} rangé dans {where}.", None)

        add("drive", drive_job, 15)

    from bot.handlers import task_buttons
    notion = notion_sync.client_from_env()
    if notion is None:
        log.info("Notion non configuré (NOTION_TOKEN / NOTION_DB_ID) : synchronisation désactivée")
    else:
        sched.on_task_done = lambda tid: notion_sync.push_done(db, notion, tid)  # coché aussi dans Notion, tout de suite
        add("notion", counted("notion : %s", lambda: notion_sync.sync(
            db, notion, notify, lambda tid: store.mark_done(tid), task_buttons, sched)), 15)

    bg.start()
    # un seul BotService : Telegram et la page web font exactement la même chose
    service = BotService(CoachAdapter(), MemoryAdapter(), RouterAdapter(), cfg.allowed_user_id, journal=journal.add)
    try:
        start_web(web_deps(
            service, db, sched, hl, errors, bus, news=news, runlog=runlog,
            next_runs=lambda: {j.id: j.next_run_time for j in bg.get_jobs()},
            run_now=lambda c: bg.modify_job(c, next_run_time=datetime.now(sched.tz))))
    except Exception:  # noqa: BLE001 - même la construction des dépendances ne doit pas bloquer le bot
        log.exception("page web : préparation impossible, le bot continue sans elle")
    asyncio.set_event_loop(asyncio.new_event_loop())  # Python 3.14 : plus de boucle implicite
    build_application(cfg, service).run_polling()
    health.clean_exit()  # arrêt normal (systemctl stop/restart) : pas d'alerte au prochain démarrage


if __name__ == "__main__":
    main()

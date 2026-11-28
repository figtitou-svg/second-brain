"""Page Système : relance d'une tâche de fond."""
from __future__ import annotations

import logging
import sqlite3
from types import SimpleNamespace

from bot.fakes import FakeCoach, FakeMemory, FakeRouter
from bot.handlers import BotService
from tests.web.test_server import PASSWORD, csrf_of, login, run
from web import server, system

NO_RERUN = "Ce service ne peut pas être relancé."


def build(calls, jobs=("mail",), boom=False):
    def run_now(key):
        calls.append(key)
        if boom:
            raise LookupError(key)
    deps = server.Deps(
        svc=BotService(FakeCoach([]), FakeMemory(), FakeRouter("x"), 42),
        home=lambda: None, machine=system.machine, errors=system.ErrorLog(),
        components=lambda: [SimpleNamespace(component="mail", label="Mail INSA")], quota=lambda: "q",
        next_runs=lambda: {j: None for j in jobs}, run_now=run_now)
    return server.create_app(deps, PASSWORD, "0" * 64, clock=lambda: 1_800_000_000.0)


def relaunch(app, component):
    async def scenario(c):
        await login(c)
        r = await c.post("/systeme/relancer", data={"component": component}, headers={"X-CSRF": await csrf_of(c)})
        return r.status, await r.text()
    return run(app, scenario)


def test_run_now_calls_scheduler_once():
    calls = []
    status, body = relaunch(build(calls), "mail")
    assert status == 200 and calls == ["mail"]
    assert "Relancé : Mail INSA. Le résultat s'affiche ici dans quelques secondes." in body.replace("&#39;", "'")


def test_run_now_refuses_unknown_component():
    calls = []
    for name in ("", "nope", "../mail", "mail "):
        status, body = relaunch(build(calls), name)
        assert status == 200 and NO_RERUN in body
    assert calls == []


def test_run_now_scheduler_error_is_answered_politely():
    calls = []
    status, body = relaunch(build(calls, boom=True), "mail")
    assert status == 200 and NO_RERUN in body and calls == ["mail"]


def test_run_now_needs_csrf():
    calls = []
    app = build(calls)

    async def scenario(c):
        await login(c)
        return (await c.post("/systeme/relancer", data={"component": "mail"})).status
    assert run(app, scenario) == 403 and calls == []


# --- page refaite : verdict, services, ce qui s'est passé, traces ------------------------------------------------
from datetime import datetime, timedelta  # noqa: E402
from pathlib import Path  # noqa: E402

from health import TZ, ComponentState  # noqa: E402
from runlog import Run, RunLog  # noqa: E402


def story_app(runs, components, next_runs=None, errors=None):
    log = RunLog(Path(":memory:"))
    for r in runs:
        log.record(r)
    deps = server.Deps(
        svc=BotService(FakeCoach([]), FakeMemory(), FakeRouter("x"), 42),
        home=lambda: None, machine=system.machine, errors=errors or system.ErrorLog(),
        components=lambda: components, quota=lambda: "<b>Groq</b> 3/10", runlog=log,
        next_runs=(lambda: next_runs) if next_runs is not None else None, run_now=lambda key: None)
    return server.create_app(deps, PASSWORD, "0" * 64, clock=lambda: 1_800_000_000.0)


def fetch(app, url):
    async def scenario(c):
        await login(c)
        r = await c.get(url)
        return r.status, await r.text()
    return run(app, scenario)


def ago(minutes):
    return datetime.now(TZ) - timedelta(minutes=minutes)


def test_system_page_shows_failure_story():
    runs = [Run("mail", ago(300), 1.0, True), Run("mail", ago(200), 5.0, False, "", "délai dépassé", "TimeoutError: x"),
            Run("mail", ago(190), 5.0, False, "", "délai dépassé", "TimeoutError: x"),
            Run("mail", ago(180), 5.0, False, "", "délai dépassé", "TimeoutError: x"),
            Run("mail", ago(100), 1.0, True, "3"),
            Run("cal", ago(50), 2.0, False, "", "accès refusé", "PermissionError: nope")]
    comps = [ComponentState("mail", "Mail INSA", True, ago(100), 0, None),
             ComponentState("cal", "Agenda", False, None, 1, "accès refusé")]
    status, page = fetch(story_app(runs, comps, {"mail": None, "cal": None}), "/systeme")
    assert status == 200
    assert "1 service en panne : Agenda." in page
    assert "en cours" in page and "Détail technique" in page and "PermissionError: nope" in page
    assert 'data-run="cal"' in page and 'data-run="mail"' in page and "Relancer maintenant" in page
    assert "accès refusé" in page and "3 échecs" in page and "1 h 40" in page   # incident clos : 200 -> 100 min = 1 h 40
    assert "Rien à signaler" not in page and "Quotas IA" in page and "<b>Groq</b>" in page
    assert "Disque" in page
    when = ago(50).strftime("%Hh%M")
    assert f'title="{when} · échec"' in page and ' · réussi"' in page   # heure de chaque case


def test_system_page_without_incident_says_so():
    comps = [ComponentState("mail", "Mail INSA", True, ago(5), 0, None)]
    status, page = fetch(story_app([Run("mail", ago(5), 1.0, True)], comps, {}), "/systeme")
    assert "Tout fonctionne." in page and "Rien à signaler ces 7 derniers jours." in page
    assert "data-run" not in page   # le planificateur ne le connaît pas : pas de bouton


def test_system_page_escapes_and_truncates_traces():
    trace = "<script>alert(1)</script>" + "x" * 10_000 + "FIN"
    errors = system.ErrorLog()
    errors.handle(logging.makeLogRecord({"name": "t", "levelno": 40, "levelname": "ERROR",
                                         "msg": "<b>boum</b>", "exc_text": "<script>y</script>"}))
    runs = [Run("mail", ago(10), 1.0, False, "", "<i>raison</i>", trace)]
    comps = [ComponentState("mail", "Mail <u>INSA</u>", False, None, 1, "<i>raison</i>")]
    _, page = fetch(story_app(runs, comps, {"mail": None}, errors), "/systeme")
    main = page.split("<main", 1)[1].split("</main>", 1)[0]
    assert "<script" not in main and "&lt;b&gt;boum&lt;/b&gt;" in main and "<u>" not in main
    shown = main.split("<pre", 1)[1].split("</pre>", 1)[0]
    assert "FIN" in shown and len(shown) <= 4200 and "alert(1)" not in shown   # la fin est gardée, 4 000 car. au plus


def test_system_fragment_refreshes():
    comps = [ComponentState("mail", "Mail INSA", True, ago(5), 0, None)]
    status, frag = fetch(story_app([Run("mail", ago(5), 1.0, True)], comps, {"mail": None}), "/fragment/systeme")
    assert status == 200 and "<html" not in frag and "Tout fonctionne." in frag
    _, page = fetch(story_app([], comps, {}), "/systeme")
    assert 'id="systeme"' in page and 'data-refresh="/fragment/systeme"' in page


def test_system_fragment_needs_login():
    app = story_app([], [], {})

    async def scenario(c):
        return (await c.get("/fragment/systeme", allow_redirects=False)).status
    assert run(app, scenario) == 302


# --- relecture finale -------------------------------------------------------------------------------------------
def test_ongoing_incident_has_its_own_class_and_folds_have_keys():
    runs = [Run("cal", ago(50), 2.0, False, "", "accès refusé", "PermissionError: nope")]
    comps = [ComponentState("cal", "Agenda", False, None, 1, "accès refusé")]
    _, page = fetch(story_app(runs, comps, {"cal": None}), "/systeme")
    assert 'class="ongoing"' in page and '<li class="now"' not in page
    assert 'data-gkey="trace-cal"' in page


def test_service_with_last_ok_but_no_runs_is_ok_not_waiting():
    comps = [ComponentState("google_auth", "Autorisation Google", True, ago(7), 0, None)]
    _, page = fetch(story_app([], comps, {}), "/systeme")
    assert "OK à" in page and "pas encore lancé" not in page


def test_failed_last_run_makes_row_ko_even_if_health_key_is_fine():
    runs = [Run("gmail", ago(20), 1.0, True), Run("gmail", ago(10), 1.0, False, "", "invalid_grant", "Trace: x")]
    comps = [ComponentState("gmail", "Gmail", True, ago(20), 0, None),
             ComponentState("google_auth", "Autorisation Google", False, None, 1, "invalid_grant")]
    _, page = fetch(story_app(runs, comps, {}), "/systeme")
    assert "2 services en panne" in page and "Gmail" in page.split("en panne :", 1)[1].split("</strong>")[0]
    assert "Trace: x" in page


def test_system_view_survives_broken_runlog():
    class Broken:
        def last(self):
            return {}

        def recent(self, *a, **k):
            raise sqlite3.OperationalError("database is locked")
    comps = [ComponentState("mail", "Mail INSA", True, ago(5), 0, None)]
    sv = system.system_view(comps, Broken(), {}, system.ErrorLog(), system.machine(), "q", datetime.now(TZ))
    assert sv.headline == "Tout fonctionne." and sv.services[0].state == "ok" and sv.services[0].history == []

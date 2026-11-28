"""Page Système : relance d'une tâche de fond."""
from __future__ import annotations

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

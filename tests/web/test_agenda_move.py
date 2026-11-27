from bot.fakes import FakeCoach, FakeMemory, FakeRouter
from bot.handlers import BotService
from tests.web.test_pages import make
from tests.web.test_server import csrf_of, login, run


def test_move_route_validates_and_reaches_the_coach():
    coach = FakeCoach([])
    app, _ = make(svc=BotService(coach, FakeMemory(), FakeRouter("x"), 42))

    async def scenario(c):
        await login(c)
        token = await csrf_of(c)
        h = {"X-CSRF": token}
        r = await c.post("/agenda/deplacer", data={"ref": "b:abc123", "start": "2026-10-28T14:15"}, headers=h)
        assert r.status == 200 and "b:abc123" in await r.text()
        r = await c.post("/agenda/deplacer", data={"ref": "e:x", "start": "2026-10-28T14:15:00+01:00",
                                                   "end": "2026-10-28T15:00:00+01:00"}, headers=h)
        assert r.status == 200
        for bad in ({"ref": "c:abc", "start": "2026-10-28T14:15"}, {"ref": "b:a b", "start": "2026-10-28T14:15"},
                    {"ref": "b:abc", "start": "demain"}):
            r = await c.post("/agenda/deplacer", data=bad, headers=h)
            assert "illisible" in await r.text()
        assert (await c.post("/agenda/deplacer", data={"ref": "b:a", "start": "2026-10-28T14:15"})).status == 403
    run(app, scenario)
    assert coach.calls[:2] == [("move_item", "b:abc123", "2026-10-28T14:15", None),
                               ("move_item", "e:x", "2026-10-28T14:15:00+01:00", "2026-10-28T15:00:00+01:00")]

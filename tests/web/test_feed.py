from datetime import timedelta

from coach.db import Database
from tests.coach.conftest import dt
from web import feed

NOW = dt(2026, 11, 27, 12)


def test_kinds_and_titles():
    assert feed.kind_of("⚠️ <b>Mail INSA : problème</b>")[0] == "alerte"
    assert feed.kind_of("⏰ <b>Dans 10 min</b>")[0] == "rappel"
    assert feed.kind_of("📅 <b>Ajouté</b>")[0] == "agenda"
    assert feed.kind_of("bonjour")[0] == "autre"


def test_new_messages_are_unread_and_can_be_marked_read():
    db = Database(":memory:")
    a = db.log_notification("⚠️ <b>Panne</b>\ndétail", [], True, NOW - timedelta(hours=2))
    b = db.log_notification("⏰ <b>Dans 10 min</b>\nRéseaux", [[("ok", "ok:1")]], True, NOW - timedelta(hours=1))
    items = feed.items(db, NOW.tzinfo, NOW)
    assert [i.id for i in items] == [b, a] and not any(i.read for i in items)
    assert items[0].title == "Dans 10 min" and items[0].kind == "rappel"
    assert feed.unread(db, NOW) == 2
    assert db.mark_notifications_read([a]) == 1
    assert [i.id for i in feed.items(db, NOW.tzinfo, NOW, unread_only=True)] == [b]
    assert db.mark_notifications_read(None) == 1 and feed.unread(db, NOW) == 0


def test_old_messages_do_not_count():
    db = Database(":memory:")
    db.log_notification("vieux", [], True, NOW - timedelta(days=40))
    assert feed.unread(db, NOW) == 0


def test_page_lists_unread_and_marks_read():
    from tests.web.test_pages import NOW as PNOW, make
    from tests.web.test_server import csrf_of, login, run
    app, db = make()
    a = db.log_notification("⚠️ <b>Panne Gmail</b>\nça ne répond plus", [], True, PNOW - timedelta(hours=1))
    db.log_notification("⏰ <b>Dans 10 min</b>", [], True, PNOW - timedelta(hours=2))

    async def scenario(c):
        await login(c)
        page = await (await c.get("/a-voir")).text()
        assert "Panne Gmail" in page and page.count('class="feedcard') == 2 and "Tout marquer lu" in page
        bottom = page.split('class="bottom"')[1]
        assert '<b class="badge" aria-hidden="true">2</b>' in bottom
        token = await csrf_of(c)
        r = await c.post("/a-voir/lu", data={"ids": str(a)}, headers={"X-CSRF": token})
        assert r.status == 204
        frag = await (await c.get("/fragment/a-voir?filtre=nonlus")).text()
        assert "Panne Gmail" not in frag and "Dans 10 min" in frag
        r = await c.post("/a-voir/lu", data={"all": "1"}, headers={"X-CSRF": token})
        assert r.status == 204
        frag = await (await c.get("/fragment/a-voir")).text()
        assert "Tout est lu" not in frag and "Panne Gmail" in frag          # rien de non lu : tout s'affiche
        assert (await c.post("/a-voir/lu", data={"all": "1"})).status == 403   # jeton exigé
    run(app, scenario)

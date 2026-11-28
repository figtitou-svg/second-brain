from datetime import date, timedelta
from types import SimpleNamespace as NS

from tests.coach.conftest import dt
from web import dashboard

NOW = dt(2026, 11, 27, 19)


def tile(title, why, tid="t1"):
    return NS(title=title, why=why, task_id=tid)


def score(**k):
    base = dict(kept=0, pushed=0, streak=0, slipping=[])
    base.update(k)
    return NS(**base)


def ring(alert=False, line=None):
    return NS(name="Stage", project_id="p1", alert=alert, alert_line=line)


def test_late_task_comes_first():
    n = dashboard.pick_nudge(NOW, score(slipping=[tile("Rapport", "repoussée 3 fois", "a"),
                                                  tile("CV", "en retard depuis lun. 23/11", "b")]),
                             [ring(True, "rien depuis 9 jours")], [tile("x", "")], 1)
    assert "CV" in n.text and n.buttons[0] == ("Maintenant", "nudgego:b")


def test_stalled_project_then_streak_then_pushed():
    n = dashboard.pick_nudge(NOW, score(), [ring(True, "rien depuis 9 jours.")], [], 0)
    assert n.text == "Stage : rien depuis 9 jours." and n.link == ("Voir le projet", "/projets/p1")
    n = dashboard.pick_nudge(NOW, score(streak=4), [ring()], [tile("Maths", "", "m")], 2)
    assert "série de 4 jours" in n.text and n.buttons == [("Je m'y mets", "nudgego:m")]
    assert dashboard.pick_nudge(NOW.replace(hour=10), score(streak=4), [], [tile("M", "", "m")], 2) is None
    n = dashboard.pick_nudge(NOW, score(kept=1, pushed=4), [], [tile("M", "", "m")], 0)
    assert "4 blocs repoussés pour 1 tenu." in n.text


def test_nothing_pressing_means_no_nudge():
    assert dashboard.pick_nudge(NOW, score(kept=5), [ring()], [], 0) is None


def test_day_load_merges_overlaps():
    ws, we = dt(2026, 11, 27, 8), dt(2026, 11, 27, 20)
    d = dashboard.day_load(date(2026, 11, 27), date(2026, 11, 27), (ws, we),
                           [(dt(2026, 11, 27, 9), dt(2026, 11, 27, 11)), (dt(2026, 11, 27, 10), dt(2026, 11, 27, 12)),
                            (dt(2026, 11, 27, 6), dt(2026, 11, 27, 9)), (dt(2026, 11, 28, 9), dt(2026, 11, 28, 10))])
    assert d.minutes == 4 * 60 and d.pct == 33 and d.today and d.num == 27


def test_carousel_mixes_unread_messages_and_recent_notes():
    items = [NS(id=3, icon="⚠️", title="Panne", label="Alerte", at=NOW)]
    notes = [{"id": "ab/1", "title": "CR CHAPS", "created_at": (NOW - timedelta(hours=3)).replace(tzinfo=None)},
             {"id": "old", "title": "Vieille", "created_at": NOW - timedelta(days=5)}]
    cards = dashboard.carousel(items, notes, NOW)
    assert [(c.kind, c.title) for c in cards] == [("msg", "Panne"), ("note", "CR CHAPS")]
    assert cards[0].ref == "3" and cards[1].href == "/notes/ab%2F1"


def test_alerts_only_for_repeated_failures():
    comps = [NS(component="gmail", label="Gmail", ok=False, fails=1, last_error="x"),
             NS(component="insa_mail", label="Mail INSA", ok=False, fails=3, last_error="lent"),
             NS(component="google_auth", label="Autorisation Google", ok=False, fails=1, last_error=None),
             NS(component="drive", label="Drive", ok=True, fails=0, last_error=None)]
    assert [a.label for a in dashboard.alerts(comps)] == ["Mail INSA", "Autorisation Google"]


def test_home_page_shows_dashboard_sections():
    from coach.models import Block, Task
    from tests.web.test_pages import NOW as PNOW, make
    from tests.web.test_server import login, run
    app, db = make()
    db.log_notification("📌 <b>Info DS</b>\nmardi", [], True, PNOW - timedelta(hours=1))
    t = Task(title="Fiche réseau", estimated_minutes=60)
    db.upsert_task(t)
    db.add_block(Block(task_id=t.id, start=PNOW + timedelta(days=1), end=PNOW + timedelta(days=1, hours=1)))

    async def scenario(c):
        await login(c)
        page = await (await c.get("/")).text()
        _left, day, right = (page.split(f'class="{k}"')[1] for k in ("ck-left", "ck-day", "ck-right"))
        assert "Info DS" in right and 'data-feed="' in right and "résumé du jour" in right
        assert 'class="gcol' in day and 'data-ws="' in day            # la journée en colonne, glissable
        assert 'data-jbar' in page and 'class="vstrip"' not in page          # la barre « Dis-moi » remplace « + »
        assert "jarvis-line" in page
    run(app, scenario)

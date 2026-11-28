"""Onglet Infos : groupes par urgence, filtre par catégorie, infos rangées cachées."""
from datetime import date, timedelta

from bot.fakes import FakeCoach, FakeMemory, FakeRouter
from bot.handlers import BotService
from coach import infos as info_cases
from coach.calendar_client import FakeCalendarClient
from coach.db import Database
from coach.models import Info
from coach.rules import load_rules
from coach.scheduler import CoachScheduler
from tests.coach.conftest import FROZEN, dt
from web import data

NOW = dt(2026, 11, 12, 9, 0)
TODAY = NOW.date()


def views(db):
    sched = CoachScheduler(db, FakeCalendarClient(), load_rules(FROZEN), lambda t, b=None: None, now_fn=lambda: NOW)
    return data.Views(db, sched, data.AgendaCache(lambda s, e: []), clock=lambda: NOW)


def seed(db):
    t = NOW - timedelta(hours=1)
    add = lambda id, cat="cours", day=None, seen=False, at=t, **k: (  # noqa: E731
        db.add_info(Info(id=id, title=f"Info {id}", category=cat, day=day, created_at=at, **k)),
        seen and db.mark_infos_seen([id]))
    add("later", day=TODAY + timedelta(days=5))
    add("soon", day=TODAY)
    add("fresh")
    add("old", seen=True, at=NOW - timedelta(days=5))
    add("gone", day=TODAY - timedelta(days=3), seen=True)
    add("yesterday", day=TODAY - timedelta(days=1))          # reçue aujourd'hui, datée d'hier : « Passées »
    add("stage", cat="stages")
    add("hidden")
    db.archive_info("hidden")


def test_infos_grouping_and_archived_hidden():
    db = Database(":memory:")
    seed(db)
    assert db.unseen_infos() == 5            # later, soon, fresh, stage, yesterday ; "hidden" est rangée
    view = views(db).infos()
    assert [g["key"] for g in view["groups"]] == ["avenir", "nouvelles", "recentes", "passees"]
    g = {g["key"]: g for g in view["groups"]}
    assert [i["id"] for i in g["avenir"]["items"]] == ["soon", "later"]       # date croissante
    assert [i["days_left"] for i in g["avenir"]["items"]] == [0, 5]
    assert {i["id"] for i in g["nouvelles"]["items"]} == {"fresh", "stage"}   # sans date dépassée
    assert [i["id"] for i in g["recentes"]["items"]] == ["old"]
    assert {i["id"] for i in g["passees"]["items"]} == {"gone", "yesterday"} and g["passees"]["open"] is False
    assert g["avenir"]["label"] == "À venir" and g["passees"]["label"] == "Passées"
    assert all("hidden" != i["id"] for gr in view["groups"] for i in gr["items"])
    fresh = g["nouvelles"]["items"][0]
    assert fresh["days_left"] is None and fresh["cat_label"] and fresh["icon"]
    assert view["total"] == 7


def test_new_group_survives_opening_and_all_shown_are_seen():
    db = Database(":memory:")
    seed(db)
    v = views(db)
    first = v.infos()
    second = v.infos()                                    # un rafraîchissement plus tard : rien n'a bougé de groupe
    keys = lambda view: {g["key"]: {i["id"] for i in g["items"]} for g in view["groups"]}  # noqa: E731
    assert keys(first) == keys(second) and keys(second)["nouvelles"] == {"fresh", "stage"}
    assert not any(i["new"] for g in second["groups"] for i in g["items"] if g["key"] != "passees")
    assert db.unseen_infos() == 0                         # tout ce qui est affiché est vu : la pastille s'éteint


def test_empty_groups_are_omitted():
    db = Database(":memory:")
    db.add_info(Info(id="a", title="A", category="perso"))
    assert [g["key"] for g in views(db).infos()["groups"]] == ["nouvelles"]


def test_category_filter_and_chips():
    db = Database(":memory:")
    seed(db)
    v = views(db)
    only = v.infos(None, "stages")
    assert only["cat"] == "stages" and [i["id"] for g in only["groups"] for i in g["items"]] == ["stage"]
    chips = {c: (label, n) for c, label, n in only["chips"]}
    assert chips["cours"][1] == 6 and chips["stages"][1] == 1 and "perso" not in chips
    assert chips["stages"][0] == info_cases.plain_label("stages")
    everything = v.infos(None, "inconnue")
    assert everything["cat"] is None and everything["total"] == 7


def test_plain_labels_and_icons():
    assert set(info_cases.ICONS) == set(info_cases.CATEGORIES)
    assert all(ord(ch) < 0x2000 for cat in info_cases.CATEGORIES for ch in info_cases.plain_label(cat))
    assert info_cases.plain_label("cours") == "Cours & examens"


def test_page_filters_by_cat_query():
    from tests.web.test_pages import NOW as PAGE_NOW, make
    from tests.web.test_server import login, run
    app, db = make()
    db.add_info(Info(id="a", title="Titre cours", category="cours"))
    db.add_info(Info(id="b", title="Titre stage", category="stages"))

    async def scenario(c):
        await login(c)
        page = await (await c.get("/infos?cat=stages")).text()
        assert "Titre stage" in page and "Titre cours" not in page
        page = await (await c.get("/infos?cat=zzz")).text()
        assert "Titre stage" in page and "Titre cours" in page
    run(app, scenario)


def test_upcoming_always_on_first_page():
    db = Database(":memory:")
    for k in range(25):
        db.add_info(Info(id=f"r{k}", title=f"Récente {k}", category="cours", created_at=NOW - timedelta(minutes=k)))
    db.add_info(Info(id="old", title="Ancienne", category="cours", day=TODAY + timedelta(days=1),
                     created_at=NOW - timedelta(days=60)))
    view = views(db).infos()
    g = {g["key"]: g for g in view["groups"]}
    assert [i["id"] for i in g["avenir"]["items"]] == ["old"]
    assert len(g["nouvelles"]["items"]) == 20 and view["more"]


def test_infos_page_rows_badges_and_actions():
    import re
    from tests.web.test_pages import NOW as PAGE_NOW, make
    from tests.web.test_server import login, run
    class Notes:
        by_source = staticmethod(lambda source_id: "n7" if source_id == "mail:7" else None)
    app, db = make(notes=Notes())
    today = PAGE_NOW.date()
    db.add_info(Info(id="tom", title="Info demain", category="cours", day=today + timedelta(days=1), source_id="mail:7"))
    db.add_info(Info(id="far", title="Info lointaine", category="stages", day=today + timedelta(days=3)))
    db.add_info(Info(id="gone", title="Info passée", category="admin", day=today - timedelta(days=4)))

    async def scenario(c):
        await login(c)
        body = await (await c.get("/infos")).text()
        assert "Demain" in body and "J-3" in body
        assert re.search(r'class="ibadge amber">\s*Demain', body) and re.search(r'class="ibadge">\s*J-3', body)
        assert re.search(r'<details class="igroup igroup-passees" data-gkey="infos-passees">', body)        # replié : pas d'attribut open
        assert re.search(r'<details class="igroup igroup-avenir" data-gkey="infos-avenir" open>', body)
        for i in ("tom", "far", "gone"):
            assert body.count(f'data-cb="inok:{i}"') == 1 and body.count(f'data-cb="inon:{i}"') == 1
        assert 'data-gkey="info-tom"' in body and 'data-gkey="info-gone"' in body
        assert 'href="/notes/n7"' in body and body.count("Voir le mail") == 1
        assert 'aria-current="true"' in body and "/infos?cat=stages" in body
        assert not re.search(r"[\U0001F300-\U0001FAFF]", body)
        page = await (await c.get("/infos?cat=stages")).text()
        assert 'data-refresh="/fragment/infos?cat=stages' in page
    run(app, scenario)

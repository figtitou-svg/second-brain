"""« C'est noté » : une info lue est rangée (hors de l'onglet et de la pastille) sans apprendre « pas utile »."""
from bot.fakes import FakeCoach, FakeMemory, FakeRouter
from bot.handlers import BotService
from coach import store
from coach.calendar_client import FakeCalendarClient
from coach.db import Database
from coach.models import Info
from coach.rules import load_rules
from coach.scheduler import CoachScheduler
from tests.coach.conftest import FROZEN, dt

NOW = dt(2026, 11, 12, 9, 0)


def _db():
    db = Database(":memory:")
    store.configure(db, CoachScheduler(db, FakeCalendarClient(), load_rules(FROZEN), lambda t, b: None, now_fn=lambda: NOW))
    return db


def test_archive_and_undo_callbacks():
    coach = FakeCoach([])
    svc = BotService(coach, FakeMemory(), FakeRouter("x"), 42)
    reply = svc.on_callback("inok:abc")
    assert ("archive_info", "abc") in coach.calls
    assert [b[1] for row in reply.buttons for b in row] == ["inunok:abc"]
    assert "Annuler" in reply.buttons[0][0][0]
    svc.on_callback("inunok:abc")
    assert ("unarchive_info", "abc") in coach.calls


def test_archive_does_not_teach_dismissal():
    db = _db()
    db.add_info(Info(id="i1", title="TD annulé", sender="p@insa-lyon.fr"))
    assert db.unseen_infos() == 1
    text = store.archive_info("i1")
    assert "TD annulé" in text and text.startswith("✓")
    assert db.unseen_infos() == 0 and db.list_infos() == []
    assert db.dismissed_count("p@insa-lyon.fr") == 0 and db.dismissed_infos() == []
    assert "de retour" in store.unarchive_info("i1")
    assert [i.id for i in db.list_infos()] == ["i1"]
    assert store.archive_info("nope") == "Info introuvable."
    assert db.archive_info("nope") is None

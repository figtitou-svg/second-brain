from datetime import timedelta
from types import SimpleNamespace as NS

from coach import review
from coach.db import Database
from coach.models import Block, Task
from tests.coach.conftest import dt


def setup():
    db = Database(":memory:")
    t = Task(title="Fiche réseau", estimated_minutes=60)
    q = Task(id="quota-franck-1", title="Franck", estimated_minutes=60)
    db.upsert_task(t)
    db.upsert_task(q)
    past = Block(task_id=t.id, start=dt(2026, 11, 27, 14), end=dt(2026, 11, 27, 15))
    later = Block(task_id=t.id, start=dt(2026, 11, 28, 9), end=dt(2026, 11, 28, 10))
    job = Block(task_id=q.id, start=dt(2026, 11, 27, 16), end=dt(2026, 11, 27, 17))
    for b in (past, later, job):
        db.add_block(b)
    return db, t, past


def test_no_card_before_nine_pm():
    db, _, _ = setup()
    assert review.build(db, dt(2026, 11, 27, 20, 59), lambda p: "#fff", []) is None


def test_card_lists_today_blocks_without_answer_then_done_hides_it():
    db, t, past = setup()
    now = dt(2026, 11, 27, 21, 30)
    choices = [NS(task_id=str(i)) for i in range(5)]
    rv = review.build(db, now, lambda p: "#abc", choices)
    assert [b.block_id for b in rv.pending] == [past.id] and len(rv.choices) == 3
    assert "Revue faite" in review.done(db, now)
    assert review.build(db, now, lambda p: "#abc", choices) is None


def test_ping_once_at_nine():
    db, _, _ = setup()
    sent = []
    notify = lambda text, b=None: sent.append(text)  # noqa: E731
    assert not review.ping(db, dt(2026, 11, 27, 20), notify, "http://s")
    assert review.ping(db, dt(2026, 11, 27, 21, 5), notify, "http://s")
    assert not review.ping(db, dt(2026, 11, 27, 21, 20), notify, "http://s")
    assert len(sent) == 1 and 'href="http://s/"' in sent[0]


def test_pick_boosts_and_places_tomorrow():
    db, t, _ = setup()
    calls = []
    sched = NS(postpone_task=lambda tid, when: calls.append((tid, when)) or "Placée demain 9h")
    assert "priorité de demain" in review.pick(db, sched, t.id)
    assert db.get_task(t.id).boost == 2 and calls == [(t.id, "tomorrow")]

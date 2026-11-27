"""Agenda du site : un créneau glissé au doigt est posé à l'heure voulue, épinglé, et le bot range les autres."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from coach import store
from coach.calendar_client import FakeCalendarClient
from coach.db import Database
from coach.models import Event, Task
from coach.rules import load_rules
from coach.scheduler import CoachScheduler
from tests.coach.conftest import FROZEN

TZ = ZoneInfo("Europe/Paris")
NOW = datetime(2026, 11, 18, 8, 0, tzinfo=TZ)


def env():
    db = Database(":memory:")
    cal = FakeCalendarClient()
    s = CoachScheduler(db, cal, load_rules(FROZEN), lambda t, b=None: None, now_fn=lambda: NOW)
    store.configure(db, s)
    return db, s, cal


def iso(d):
    return d.strftime("%Y-%m-%dT%H:%M")


def test_moved_block_is_pinned_and_follows_google():
    db, s, cal = env()
    t = Task(title="Fiche", estimated_minutes=60, due=NOW + timedelta(days=5))
    s.schedule_tasks([t])
    b = db.list_blocks(t.id, open_only=True)[0]
    target = datetime(2026, 11, 20, 15, 0, tzinfo=TZ)
    msg = store.move_item(f"b:{b.id}", iso(target))
    assert "Fiche" in msg and "15:00–16:00" in msg
    nb = db.get_block(b.id)
    assert nb.start == target and nb.end == target + timedelta(hours=1) and nb.pinned
    assert cal.events[b.calendar_event_id].start == target
    # un rendez-vous ajouté ensuite sur ce créneau ne le déplace plus : il a été posé à la main
    ev = Event(title="Réunion", start=target, end=target + timedelta(hours=1))
    db.add_event_if_new(ev)
    db.set_event_status(ev.id, "added")
    assert s.resolve_conflicts() == [] and db.get_block(b.id).start == target


def test_other_blocks_make_room_and_resize_works():
    db, s, cal = env()
    a = Task(title="A", estimated_minutes=60, due=NOW + timedelta(days=5))
    c = Task(title="C", estimated_minutes=60, due=NOW + timedelta(days=5))
    s.schedule_tasks([a, c])
    ba, bc = db.list_blocks(a.id, open_only=True)[0], db.list_blocks(c.id, open_only=True)[0]
    msg = store.move_item(f"b:{ba.id}", bc.start.isoformat(), (bc.start + timedelta(minutes=90)).isoformat())
    assert "laisse la place" in msg and "C" in msg
    moved = db.list_blocks(c.id, open_only=True)[0]
    na = db.get_block(ba.id)
    assert na.minutes == 90 and not (moved.start < na.end and moved.end > na.start)


def test_event_move_and_bad_inputs():
    db, s, cal = env()
    ev = Event(title="Dentiste", start=datetime(2026, 11, 19, 10, tzinfo=TZ), end=datetime(2026, 11, 19, 11, tzinfo=TZ))
    db.add_event_if_new(ev)
    cid = cal.create_fixed_event(ev)
    db.set_event_status(ev.id, "added", cid)
    msg = store.move_item(f"e:{ev.id}", "2026-11-19T14:30")
    assert "Dentiste" in msg and "14:30–15:30" in msg
    assert db.get_event(ev.id).start == datetime(2026, 11, 19, 14, 30, tzinfo=TZ)
    assert cal.events[cid].start == datetime(2026, 11, 19, 14, 30, tzinfo=TZ)
    assert "ne se déplace pas" in store.move_item("c:x", "2026-11-19T14:30")
    assert "introuvable" in store.move_item("b:nope", "2026-11-19T14:30")
    assert "Durée impossible" in store.move_item(f"e:{ev.id}", "2026-11-19T14:30", "2026-11-19T14:35")

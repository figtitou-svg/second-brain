from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import health
from runlog import Run, RunLog, incidents

PARIS = ZoneInfo("Europe/Paris")


class FakeHealth:
    def __init__(self):
        self.oks, self.fails = [], []

    def ok(self, component):
        self.oks.append(component)

    def fail(self, component, exc):
        self.fails.append((component, exc))


def test_guard_records_success_and_failure(tmp_path):
    rl, hl = RunLog(tmp_path / "runs.sqlite"), FakeHealth()
    health.guard(hl, "gmail", lambda: 3, runlog=rl)()

    def boom():
        raise ValueError("pas de réseau")
    health.guard(hl, "gmail", boom, runlog=rl)()
    ok_run, bad_run = rl.recent("gmail")[1], rl.recent("gmail")[0]
    assert ok_run.ok and ok_run.result == "3" and ok_run.seconds >= 0 and ok_run.started.tzinfo is not None
    assert not bad_run.ok and "ValueError" in bad_run.error and "ValueError" in bad_run.trace
    assert hl.oks == ["gmail"] and hl.fails[0][0] == "gmail"
    assert rl.last()["gmail"].ok is False


def test_guard_survives_broken_runlog():
    class Broken:
        def record(self, run):
            raise OSError("disque plein")
    hl, called = FakeHealth(), []
    health.guard(hl, "drive", lambda: called.append(1), runlog=Broken())()
    assert called == [1] and hl.oks == ["drive"]


def _run(minute, ok, component="gmail", hour=15):
    return Run(component, datetime(2026, 11, 28, hour, minute, tzinfo=PARIS), 1.0, ok,
               error="" if ok else "panne")


def test_incidents_group_consecutive_failures():
    runs = [_run(0, False), _run(15, False), _run(30, False), _run(45, True), _run(0, False, hour=16)]
    inc = incidents(runs)
    assert len(inc) == 2
    done = [i for i in inc if i.end is not None][0]
    assert (done.start.minute, done.end.minute, done.fails, done.reason) == (0, 45, 3, "panne")
    assert [i for i in inc if i.end is None][0].fails == 1


def test_old_runs_are_purged(tmp_path):
    rl = RunLog(tmp_path / "runs.sqlite", keep_days=7)
    old = datetime.now(timezone.utc) - timedelta(days=8)
    rl.record(Run("gmail", old, 1.0, True))
    rl.record(Run("gmail", datetime.now(timezone.utc), 1.0, True))
    assert len(rl.recent()) == 1


def test_open_runlog_returns_none_when_unopenable(tmp_path):
    from runlog import open_runlog
    blocker = tmp_path / "file"
    blocker.write_text("x")
    assert open_runlog(blocker / "sub" / "runs.sqlite") is None
    assert open_runlog(tmp_path / "ok.sqlite") is not None


def test_record_failure_warns_once_per_hour(caplog, tmp_path):
    import logging
    from datetime import datetime
    from runlog import Run, RunLog
    log = RunLog(tmp_path / "r.sqlite")
    log._db.close()
    with caplog.at_level(logging.WARNING, logger="runlog"):
        for _ in range(3):
            log.record(Run("x", datetime.now().astimezone(), 1.0, True))
    assert len([r for r in caplog.records if r.name == "runlog"]) == 1


def test_harmless_telegram_errors_are_not_outages(tmp_path):
    import json
    import health
    assert health.harmless(Exception("Query is too old and response timeout expired or query id is invalid"))
    assert not health.harmless(TimeoutError("timed out"))
    p = tmp_path / "health.json"
    p.write_text(json.dumps({"bot": {"fails": 3, "alerted_at": None, "last": "BadRequest : Query is too old"},
                             "gmail": {"fails": 2, "alerted_at": None, "last": "TimeoutError : x"}}), encoding="utf-8")
    h = health.Health(lambda t, b=None: None, path=p)
    states = {c.component: c.ok for c in h.snapshot()}
    assert states["bot"] is True and states["gmail"] is False

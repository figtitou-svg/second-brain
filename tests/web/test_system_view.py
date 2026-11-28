import logging
from datetime import datetime, timedelta

from health import TZ, ComponentState
from runlog import Run
from web.system import ErrorLog, Machine, system_view

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=TZ)
M = Machine(None, None, None, None, None, None, None, 0, 1.0, 0.5)


class FakeLog:
    def __init__(self, runs):
        self.runs = runs

    def recent(self, component=None, limit=50):
        rs = [r for r in self.runs if component is None or r.component == component]
        return sorted(rs, key=lambda r: r.started, reverse=True)[:limit]

    def last(self):
        out = {}
        for r in sorted(self.runs, key=lambda r: r.started):
            out[r.component] = r
        return out


def comp(key, label, ok=True, fails=0, err=None):
    return ComponentState(key, label, ok, None, fails, err)


def run(key, minutes_ago, ok=True, error="", trace=""):
    return Run(key, NOW - timedelta(minutes=minutes_ago), 1.0, ok, "", error, trace)


def view(components, runs, next_runs=None, errors=None):
    return system_view(components, FakeLog(runs) if runs is not None else None, next_runs or {},
                       errors or ErrorLog(), M, "quota", NOW)


def test_failing_service_comes_first_with_details():
    runs = [run("mail", 30), run("mail", 20, False, "boom", "Trace\nValueError: x"),
            run("mail", 10, False, "boom2", "T2\nValueError: y"), run("cal", 5)]
    v = view([comp("cal", "Agenda"), comp("mail", "Mail INSA", False, 2, "boom2")], runs, {"mail": NOW})
    first = v.services[0]
    assert first.key == "mail" and first.state == "ko" and first.reason == "boom2"
    assert first.since == NOW - timedelta(minutes=20)
    assert first.trace.endswith("ValueError: y") and first.can_run and first.fails == 2
    assert v.services[1].state == "ok" and not v.services[1].can_run
    assert len(v.incidents) == 1 and v.incidents[0].end is None


def test_service_without_runs_is_waiting():
    for rl in ([], None):
        v = view([comp("cal", "Agenda")], rl)
        s = v.services[0]
        assert s.state == "idle" and s.history == [] and s.last_run is None and s.since is None
        assert v.incidents == []


def test_history_is_last_24_in_order():
    runs = [run("cal", 100 - i, ok=(i != 39)) for i in range(40)]
    s = view([comp("cal", "Agenda")], runs).services[0]
    assert len(s.history) == 24
    assert s.history[-1] is False and all(s.history[:-1])


def test_errorlog_keeps_traceback():
    log = ErrorLog()
    lg = logging.getLogger("t.sys")
    lg.addHandler(log)
    try:
        try:
            raise ValueError("kaboom")
        except ValueError:
            lg.exception("oups")
    finally:
        lg.removeHandler(log)
    assert log.entries()[0].trace.splitlines()[-1] == "ValueError: kaboom"


def test_headline_forms():
    ok = comp("a", "A")
    assert view([ok], []).headline == "Tout fonctionne."
    assert view([ok, comp("m", "Mail INSA", False)], []).headline == "1 service en panne : Mail INSA."
    assert view([comp("z", "Zed", False), comp("m", "Mail INSA", False)], []).headline == \
        "2 services en panne : Mail INSA, Zed."


def test_incidents_window_cap_and_order():
    days = 24 * 60
    runs = [run("old_open", 8 * days, False, "still down"),
            run("old_closed", 8 * days + 10, False, "x"), run("old_closed", 8 * days, True)]
    # 25 recent closed incidents on distinct services
    for i in range(25):
        runs += [run(f"s{i}", 100 + i * 10, False, "e"), run(f"s{i}", 95 + i * 10, True)]
    comps = [comp(k, k) for k in {r.component for r in runs}]
    v = view(comps, runs)
    names = [i.component for i in v.incidents]
    assert len(v.incidents) == 20 and "old_closed" not in names
    assert [i.start for i in v.incidents] == sorted((i.start for i in v.incidents), reverse=True)
    v2 = view([comp("old_open", "O"), comp("old_closed", "C")], runs[:3])
    assert [i.component for i in v2.incidents] == ["old_open"]

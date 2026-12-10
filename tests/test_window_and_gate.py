import json

import pytest

from conftest import NEW_DOC, at
from kbpipe.engine import EvalResult, quality_gate
from kbpipe.timeutil import in_window, parse_hhmm


@pytest.mark.parametrize("start,end,hhmm,expected", [
    ("02:30", "04:30", "02:29", False), ("02:30", "04:30", "02:30", True),
    ("02:30", "04:30", "04:29", True), ("02:30", "04:30", "04:30", False),
    ("23:00", "01:00", "23:30", True), ("23:00", "01:00", "00:59", True),
    ("23:00", "01:00", "01:00", False), ("23:00", "01:00", "12:00", False),
])
def test_in_window(start, end, hhmm, expected):
    h, m = map(int, hhmm.split(":"))
    assert in_window(at(h, m), parse_hhmm(start), parse_hhmm(end)) is expected


def test_approved_update_waits_for_maintenance_window(make_env):
    env = make_env(schedule_time="10:00")
    env.clock.set(at(10, 0))
    env.p.tick()
    assert env.job(1)["status"] == "awaiting_window" and env.p.store.active_version() is None
    for h in range(11, 24):
        env.clock.set(at(h, 0))
        env.p.tick()
        assert env.p.store.active_version() is None
    env.clock.set(at(2, 29, 2))
    env.p.tick()
    assert env.p.store.active_version() is None
    env.clock.set(at(2, 30, 2))
    env.p.tick()
    assert env.p.store.active_version() == 1
    assert env.version(1)["activated_at"]


def test_window_crossing_midnight(make_env):
    env = make_env(schedule_time="20:00", maintenance_window_start="23:30", maintenance_window_end="00:30")
    env.clock.set(at(20, 0))
    env.p.tick()
    env.clock.set(at(23, 29))
    env.p.tick()
    assert env.p.store.active_version() is None
    env.clock.set(at(23, 45))
    env.p.tick()
    assert env.p.store.active_version() == 1


def test_window_closing_before_retry_defers_to_next_window(make_env):
    env = make_env(maintenance_window_start="02:30", maintenance_window_end="02:40")
    env.clock.set(at(2, 0))
    env.p.tick()
    env.p.faults["activate"] = OSError("transient")
    env.clock.set(at(2, 30))
    env.p.tick()                             # fails; retry due 02:45 - window closed by then
    env.p.faults.clear()
    env.clock.set(at(2, 45))
    env.p.tick()
    assert env.p.store.active_version() is None
    env.clock.set(at(2, 30, 2))
    env.p.tick()
    assert env.p.store.active_version() == 1


def test_newer_approved_build_supersedes_older(env):
    env.deploy_baseline()
    env.clock.set(at(12, 0))
    env.add_doc("returns.md", NEW_DOC)
    j1 = env.p.trigger_update(env.admin)
    env.p.tick()
    env.add_doc("gift-cards.md", "# Gift Cards\nGift cards are valid for twelve months and can be used "
                                 "across all product categories on the website.\n")
    j2 = env.p.trigger_update(env.admin)
    env.p.tick()
    env.run_until(at(2, 31, 2))
    assert env.job(j1)["status"] == "superseded"
    assert env.p.store.active_version() == env.job(j2)["candidate_version"]


def test_quality_gate_rejects_accuracy_regression(env):
    env.deploy_baseline()
    (env.src / "shipping.md").write_text("# Shipping\nShipping details are being revised; please check back "
                                         "later for timelines and charges.\n")
    env.clock.set(at(2, 0, 2))
    env.p.tick()
    job, v = env.job(2), env.version(2)
    assert job["status"] == "rejected" and v["status"] == "rejected"
    ev = json.loads(v["eval_json"])
    assert ev["candidate"]["accuracy"] < ev["baseline"]["accuracy"]
    env.run_until(at(2, 40, 2))
    assert env.p.store.active_version() == 1          # never activated
    assert env.p.store.one("SELECT 1 AS x FROM alerts WHERE event='update_rejected'")


def test_quality_gate_rejects_grounding_regression(env):
    env.deploy_baseline()
    # move the refund facts into an unrelated doc: answers still match keywords but cite the wrong source
    txt = (env.src / "refund-policy.md").read_text()
    (env.src / "refund-policy.md").unlink()
    env.add_doc("misc-notes.md", txt.replace("# Refund Policy", "# Misc"))
    env.clock.set(at(2, 0, 2))
    env.p.tick()
    ev = json.loads(env.version(2)["eval_json"])
    assert env.job(2)["status"] == "rejected"
    assert ev["candidate"]["grounding"] < ev["baseline"]["grounding"]


def test_gate_unit():
    class C:
        min_accuracy, min_grounding, max_regression = 0.8, 0.8, 0.0
    ok, _ = quality_gate(EvalResult(0.9, 0.9, 10), EvalResult(0.9, 0.85, 10), C)
    assert ok
    ok, r = quality_gate(EvalResult(0.85, 0.9, 10), EvalResult(0.9, 0.9, 10), C)
    assert not ok and "accuracy regressed" in r[0]
    ok, r = quality_gate(EvalResult(0.7, 0.9, 10), None, C)
    assert not ok and "below minimum" in r[0]

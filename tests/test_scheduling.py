import os

from conftest import NEW_DOC, at
from kbpipe.timeutil import parse_ts


def _local(s, env):
    return parse_ts(s).astimezone(env.cfg.tz)


def test_runs_at_configurable_time_once_per_day(make_env):
    env = make_env(schedule_time="01:52")
    env.clock.set(at(1, 50))
    env.p.tick()
    assert env.p.store.query("SELECT * FROM jobs") == []
    env.run_until(at(2, 10))
    jobs = env.p.store.query("SELECT * FROM jobs")
    assert len(jobs) == 1 and _local(jobs[0]["scheduled_for"], env).strftime("%H:%M") == "01:52"


def test_schedule_days_and_misfire_grace(make_env):
    env = make_env(schedule_days=["mon"], misfire_grace_minutes=30)  # 2026-12-01 is a Tuesday
    env.run_until(at(3, 0))
    assert env.p.store.query("SELECT * FROM jobs") == []
    env2 = make_env.__wrapped__ if hasattr(make_env, "__wrapped__") else None  # noqa: F841
    env.cfg.schedule_days = ["tue"]
    env.clock.set(at(2, 45))        # 45 min late > 30 min grace: skip today
    env.p.tick()
    assert env.p.store.query("SELECT * FROM jobs") == []
    env.clock.set(at(2, 10, 8))     # next Tuesday, within grace -> catch-up run
    env.p.tick()
    assert len(env.p.store.query("SELECT * FROM jobs")) == 1


def test_failed_update_retried_after_15_30_60_minutes_then_fails(env):
    env.deploy_baseline()
    env.add_doc("returns.md", NEW_DOC)
    env.p.faults["build"] = ConnectionError("vector store down")
    env.clock.set(at(1, 59, 2))
    attempts = []
    while env.clock.now() < at(4, 30, 2):
        before = env.job(2)["attempts"] if env.job(2) else 0
        env.p.tick()
        if env.job(2) and env.job(2)["attempts"] != before:
            attempts.append(env.clock.now().strftime("%H:%M"))
        env.clock.advance(minutes=1)
    assert attempts == ["02:00", "02:15", "02:45", "03:45"]
    job = env.job(2)
    assert job["status"] == "failed" and "vector store down" in job["last_error"]
    assert env.p.store.active_version() == 1           # service untouched
    alerts = env.p.store.query("SELECT severity, event FROM alerts WHERE event LIKE 'build%'")
    assert [a["severity"] for a in alerts] == ["warning"] * 3 + ["critical"]
    assert env.p.monitor.count("update_failures") == 4


def test_retry_recovers_after_outage(env):
    env.deploy_baseline()
    env.add_doc("returns.md", NEW_DOC)
    env.p.faults["build"] = TimeoutError("timeout")
    env.clock.set(at(2, 0, 2))
    env.p.tick()
    env.clock.set(at(2, 14, 2))
    env.p.tick()
    assert env.job(2)["attempts"] == 1               # not retried before the 15-minute mark
    env.p.faults.clear()
    env.clock.set(at(2, 15, 2))
    env.p.tick()
    assert env.job(2)["status"] == "awaiting_window"
    assert env.p.monitor.count("update_failures") == 1
    env.run_until(at(2, 40, 2))
    assert env.p.store.active_version() == 2


def test_real_source_outage_is_retried(env):
    env.deploy_baseline()
    os.rename(env.src, str(env.src) + ".offline")
    env.clock.set(at(2, 0, 2))
    env.p.tick()
    job = env.job(2)
    assert job["status"] == "retry_wait" and "SourceUnavailableError" in job["last_error"]
    os.rename(str(env.src) + ".offline", env.src)
    env.clock.set(at(2, 15, 2))
    env.p.tick()
    assert env.job(2)["status"] == "noop"


def test_missing_eval_set_blocks_update(env):
    env.cfg.eval_path.unlink()
    env.clock.set(at(2, 0))
    env.p.tick()
    job = env.job(1)
    assert job["status"] == "retry_wait" and "evaluation set not found" in job["last_error"]
    assert env.p.store.active_version() is None


def test_activation_failure_retried_previous_stays_active(env):
    env.deploy_baseline()
    env.add_doc("returns.md", NEW_DOC)
    env.clock.set(at(2, 0, 2))
    env.p.tick()
    env.p.faults["activate"] = OSError("disk full")
    env.clock.set(at(2, 30, 2))
    env.p.tick()
    job = env.job(2)
    assert job["status"] == "retry_wait" and job["phase"] == "activate"
    assert env.p.store.active_version() == 1
    assert _local(job["next_attempt_at"], env).strftime("%H:%M") == "02:45"
    env.p.faults.clear()
    env.clock.set(at(2, 45, 2))
    env.p.tick()
    assert env.p.store.active_version() == 2


def test_manual_update_requires_permission_and_still_waits_for_window(env):
    env.deploy_baseline()
    env.add_doc("returns.md", NEW_DOC)
    env.clock.set(at(12, 0))
    jid = env.p.trigger_update(env.admin)
    env.p.tick()
    assert env.job(jid)["status"] == "awaiting_window"
    env.run_until(at(23, 0), step=30)
    assert env.p.store.active_version() == 1
    env.run_until(at(2, 36, 2), step=1)
    assert env.p.store.active_version() == 2

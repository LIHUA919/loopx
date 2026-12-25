"""A new manager request can reach a member whose previous work is waiting or held."""
import json
from datetime import datetime, timedelta

import pytest

from loopx.capabilities.native_chat import managed_goal_continuation as continuation
from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
from loopx.control_plane.collaboration.inbox import acknowledge
from test_managed_turn_operator_inbox import _deliver, _worker_inbox
from test_native_steward_private import finish, steward as steward_fixture
from test_native_steward_turn_host import cli, managed_fixture

steward = steward_fixture


@pytest.fixture
def waiting_member(steward, tmp_path, monkeypatch, request):
    provider = getattr(request, "param", "sqlite")
    service, row, owner, task, _, capture = managed_fixture(
        steward, tmp_path, monkeypatch, provider, validator=False,
        candidate={"result_kind": "wait", "classification": "observation",
                   "summary": "Awaiting an independent check.", "next_action": "Wait for new evidence."},
    )
    store, runtime, *_ = steward
    sid, agent = row["session_id"], owner["agent_id"]
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]

    def tick():
        return continuation.advance_idle_session(service, actor)

    first = tick()
    assert first and first["loopx_request"]["todo_id"] == task
    original = finish(runtime, first)
    assert original["response"]["native_loopx"]["result_kind"] == "wait"
    assert tick() is None
    waiting = continuation.continuation_status(runtime, store.load_session(sid))
    assert waiting["state"] == "scheduled" and waiting["next_eligible_at_ms"] > waiting["checked_at_ms"]
    assert "task_read_only" not in waiting
    incoming = _deliver(runtime, actor)
    before = capture.stat().st_size
    def launches():
        calls = (json.loads(line) for line in capture.read_bytes()[before:].splitlines())
        return [call["params"] for call in calls if call["method"] == "turn/start"]

    yield service, actor, tick, incoming["request_id"], launches
    assert store.load_turn(sid, first["turn_id"]) == original
    assert cli(runtime, "todo", "list", "--goal-id", actor["goal_id"], "--todo-id", task)["todo"]["status"] == "open"


@pytest.mark.parametrize("waiting_member", ["file", "sqlite"], indirect=True)
def test_new_intake_preserves_the_previous_automatic_wait(steward, waiting_member):
    _, actor, tick, incoming, launches = waiting_member
    # An unclaimed task visible to the Goal but excluded from this member's
    # work must not make the two views of the waiting task disagree.
    cli(steward[1], "todo", "add", "--goal-id", actor["goal_id"], "--role", "agent",
        "--text", "Verify independently.", "--action-kind", "validate",
        "--excluded-agent", actor["agent_id"], "--execute")
    review = tick()
    assert review and review["client_turn_id"].startswith("managed.replan.")
    assert review["loopx_request"]["idle_delegation"]["frontier_revision"] == incoming + ":1"
    assert review["loopx_request"]["todo_id"] is None
    done = finish(steward[1], review)
    assert done["status"] == "completed", done.get("error")
    result = done["response"]["native_loopx"]
    assert result["result_kind"] == "wait", result
    assert not result["effects"]["quota_spent"] and not result["effects"]["state_written"]
    turn, = launches()
    assert turn["sandboxPolicy"]["type"] == "readOnly"
    prompt = turn["input"][0]["text"]
    assert "Steward governance replan context" in prompt
    assert incoming in _worker_inbox(prompt)
    assert tick() is None


@pytest.mark.parametrize("stage,change", [
    ("submit", "read"), ("submit", "task"), ("launch", "reject"), ("launch", "task"),
])
def test_intake_cannot_take_over_changed_work(steward, waiting_member, monkeypatch, stage, change):
    service, actor, tick, incoming, launches = waiting_member
    runtime = steward[1]
    goal, agent = actor["goal_id"], actor["agent_id"]
    owner, method = ((service, "submit") if stage == "submit"
                     else (CodexAppServerAdapter, "start_native_task_turn"))
    original = getattr(owner, method)
    changed = []

    def interleave(*args, **kwargs):
        if change == "task":
            cli(runtime, "todo", "add", "--goal-id", goal, "--role", "agent", "--text",
                "Check another artifact.", "--action-kind", "validate", "--claimed-by", agent, "--execute")
        elif change == "reject":
            assert acknowledge(runtime.coordination_runtime_root, goal, agent, incoming, "reject",
                               "Superseded.", registry=runtime.registry_path)["ok"]
        else:
            cli(runtime, "manager-inbox", "read", "--goal-id", goal, "--agent-id", agent, "--request-id", incoming)
        changed.append(True)
        return original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(owner, method, interleave)
        done = finish(runtime, tick())
    assert changed == [True]
    assert not launches()
    effects = done["response"]["native_loopx"]["effects"]
    assert not effects["quota_spent"] and not effects["state_written"]
    if change == "task":
        available = tick()
        assert available["loopx_request"]["todo_id"] and "idle_delegation" not in available["loopx_request"]
        assert finish(runtime, available)["response"]["native_loopx"]["result_kind"] == "wait"
        assert len(launches()) == 1
    assert tick() is None


def test_retry_requires_positive_proof_of_no_dispatch(steward, waiting_member, tmp_path, monkeypatch):
    from loopx import codex_app_thread_activity as activity
    from loopx.capabilities.native_chat import managed_retry

    store, runtime, *_ = steward
    _, actor, tick, incoming, launches = waiting_member

    def fail(*args, **kwargs):
        raise RuntimeError("No confirmation from host")

    with monkeypatch.context() as patch:
        patch.setattr(CodexAppServerAdapter, "start_native_task_turn", fail)
        missing = finish(runtime, tick())
    assert missing["response"]["native_loopx"]["result_kind"] == "host_failure"
    assert not launches()
    thread = store.load_session(actor["session_id"])["upstream_thread_id"]
    started = datetime.fromisoformat(missing["created_at"].replace("Z", "+00:00"))
    rollout = tmp_path / "rollout.jsonl"

    def event(seconds, kind, **body):
        return json.dumps({"timestamp": (started + timedelta(seconds=seconds)).isoformat(),
                           "type": kind if kind == "session_meta" else "event_msg",
                           "payload": {"type": kind, **body}}) + "\n"

    history = (event(-10, "session_meta", id=thread) + event(-8, "task_started", turn_id="prior")
               + event(-6, "task_complete", turn_id="prior"))
    monkeypatch.setattr(managed_retry, "ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS", 0)
    monkeypatch.setattr(activity, "indexed_active_codex_rollout", lambda *_: rollout)
    assert tick() is None
    rollout.write_text(history + "{")
    assert tick() is None
    rollout.write_text(history + event(0, "task_started", turn_id="possible"))
    assert tick() is None
    rollout.write_text(history)
    retry = tick()
    assert retry and retry["loopx_request"]["idle_delegation"] == missing["loopx_request"]["idle_delegation"]
    result = finish(runtime, retry)["response"]["native_loopx"]
    assert result["result_kind"] == "wait" and not result["effects"]["quota_spent"]
    turn, = launches()
    assert incoming in _worker_inbox(turn["input"][0]["text"])
    assert tick() is None


def _exhaust_advancement_timeout(tick, finish_turn, runtime, monkeypatch, task):
    from loopx.capabilities.native_chat import managed_retry, steward_monitor_turns
    from loopx.control_plane.turn_driver.host_failure import BuiltInHostError

    def timeout(*_args, **_kwargs):
        raise BuiltInHostError("fixture executor timeout", failure_kind="executor_timeout")

    monkeypatch.setattr(managed_retry, "ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS", 0)
    monkeypatch.setattr(steward_monitor_turns, "ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS", 0)
    held = []
    with monkeypatch.context() as patch:
        patch.setattr(CodexAppServerAdapter, "start_native_task_turn", timeout)
        first = tick()
        assert first and first["loopx_request"]["todo_id"] == task
        held.append(finish_turn(runtime, first))
        retry = tick()
        assert retry and retry["client_turn_id"].endswith(".precommit-retry")
        held.append(finish_turn(runtime, retry))
    for turn in held:
        native = turn["response"]["native_loopx"]
        assert native["result_kind"] == "host_failure", native
        assert native["effects"]["host_invoked"] is True
        assert native["host_failure"]["kind"] == "executor_timeout"
    assert tick() is None
    return held


def test_pending_delegation_reaches_member_held_by_host_failure(steward, tmp_path, monkeypatch):
    service, row, owner, task, _, capture = managed_fixture(
        steward, tmp_path, monkeypatch, "sqlite", validator=False,
        candidate={"result_kind": "wait", "classification": "observation",
                   "summary": "Awaiting an independent check.", "next_action": "Wait for new evidence."},
    )
    store, runtime, *_ = steward
    sid, agent = row["session_id"], owner["agent_id"]
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]

    def tick():
        return continuation.advance_idle_session(service, actor)

    original, retried = _exhaust_advancement_timeout(tick, finish, runtime, monkeypatch, task)
    incoming = _deliver(runtime, actor)
    before = capture.stat().st_size
    review = tick()
    assert review and review["client_turn_id"].startswith("managed.replan.")
    assert review["loopx_request"]["idle_delegation"]["frontier_revision"] == incoming["request_id"] + ":1"
    assert review["loopx_request"]["todo_id"] is None
    done = finish(runtime, review)
    assert done["status"] == "completed", done.get("error")
    result = done["response"]["native_loopx"]
    assert result["result_kind"] == "wait", result
    assert not result["effects"]["quota_spent"] and not result["effects"]["state_written"]
    calls = (json.loads(line) for line in capture.read_bytes()[before:].splitlines())
    turn, = [call["params"] for call in calls if call["method"] == "turn/start"]
    assert turn["sandboxPolicy"]["type"] == "readOnly"
    assert incoming["request_id"] in _worker_inbox(turn["input"][0]["text"])
    assert tick() is None
    assert store.load_turn(sid, original["turn_id"]) == original
    assert store.load_turn(sid, retried["turn_id"]) == retried
    assert cli(runtime, "todo", "list", "--goal-id", actor["goal_id"], "--todo-id", task)["todo"]["status"] == "open"


def test_scheduled_host_failure_retry_does_not_admit_idle_delegation(steward, tmp_path, monkeypatch):
    from loopx.control_plane.turn_driver.host_failure import BuiltInHostError

    service, row, owner, task, _, capture = managed_fixture(
        steward, tmp_path, monkeypatch, "sqlite", validator=False,
        candidate={"result_kind": "wait", "classification": "observation",
                   "summary": "Awaiting an independent check.", "next_action": "Wait for new evidence."},
    )
    store, runtime, *_ = steward
    sid, agent = row["session_id"], owner["agent_id"]
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]

    def timeout(*_args, **_kwargs):
        raise BuiltInHostError("fixture executor timeout", failure_kind="executor_timeout")

    with monkeypatch.context() as patch:
        patch.setattr(CodexAppServerAdapter, "start_native_task_turn", timeout)
        first = continuation.advance_idle_session(service, actor)
        original = finish(runtime, first)
    assert original["response"]["native_loopx"]["host_failure"]["kind"] == "executor_timeout"
    assert continuation.advance_idle_session(service, actor) is None
    _deliver(runtime, actor)
    before = capture.read_bytes()
    assert continuation.advance_idle_session(service, actor) is None
    assert capture.read_bytes() == before
    assert store.load_turn(sid, first["turn_id"]) == original
    assert cli(runtime, "todo", "list", "--goal-id", actor["goal_id"], "--todo-id", task)["todo"]["status"] == "open"


def test_quota_cooldown_does_not_admit_idle_delegation(steward, tmp_path, monkeypatch):
    from pathlib import Path

    service, session, owner, task, _, capture = managed_fixture(steward, tmp_path, monkeypatch, "sqlite")
    store, runtime, *_ = steward
    sid, agent = session["session_id"], owner["agent_id"]
    fake = Path(runtime.codex_bin)
    marker = 'if "typed terminal failure" in json.dumps(request.get("params") or {}):'
    source = fake.read_text()
    fake.write_text(source.replace(marker, "if True:").replace(
        '"codexErrorInfo": "cyberPolicy"', '"codexErrorInfo": "usageLimitExceeded"',
    ))
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]
    first = continuation.advance_idle_session(service, actor)
    original = finish(runtime, first)
    native = original["response"]["native_loopx"]
    assert native["result_kind"] == "host_failure" and native["error_code"] == "quota_exhausted"
    assert continuation.advance_idle_session(service, actor) is None
    status = continuation.continuation_status(runtime, session)
    assert status["state"] == "scheduled" and status["next_eligible_at_ms"] > status["checked_at_ms"]
    _deliver(runtime, actor)
    before = capture.read_bytes()
    assert continuation.advance_idle_session(service, actor) is None
    assert capture.read_bytes() == before
    held = continuation.continuation_status(runtime, session)
    assert held.get("next_eligible_at_ms") == status["next_eligible_at_ms"]
    assert store.load_turn(sid, first["turn_id"]) == original
    assert cli(runtime, "todo", "list", "--goal-id", actor["goal_id"], "--todo-id", task)["todo"]["status"] == "open"

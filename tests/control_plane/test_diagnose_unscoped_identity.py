"""Unscoped diagnose explains a missing agent id without a heartbeat rewrite."""

from __future__ import annotations

from pathlib import Path

from loopx.diagnose import (
    UNSCOPED_IDENTITY_QUERY_ACTION,
    UNSCOPED_IDENTITY_RETRY_AGENT,
    _build_goal_packet,
)
from loopx.presentation.renderers.diagnose_markdown import render_diagnosis_markdown

REGISTRY = Path("registry.json")
REGENERATE = "Regenerate each installed heartbeat with its registered --agent-id"


def _quota(*, migration: bool) -> dict[str, object]:
    return {
        "ok": True,
        "goal_id": "near-limit-half",
        "should_run": False,
        "effective_action": "automation_prompt_upgrade_required",
        "normal_delivery_allowed": False,
        "recommended_action": (
            "Regenerate each installed heartbeat with its registered --agent-id; "
            "update each host automation once using migration_id as its idempotency "
            "key; then run completion_command and rerun quota."
            if migration
            else f"{REGENERATE}, then rerun quota should-run with the same identity."
        ),
        "reason": (
            "v0.1 hierarchy fields are still present"
            if migration
            else (
                "coordination.registered_agents is configured for peer_v1, but quota "
                "should-run was called without --agent-id; the installed automation "
                "prompt is stale or unscoped"
            )
        ),
        "automation_prompt_upgrade": {
            "blocks_should_run": True,
            "registry_migration_required": migration,
            "registered_agents": ["codex-side-bypass", "codex-review"],
            "recommended_action": REGENERATE,
        },
    }


def _packet(quota: dict[str, object], *, agent_id: str | None) -> dict[str, object]:
    return _build_goal_packet(
        status_payload={"ok": True},
        item={"goal_id": "near-limit-half", "status": "ready"},
        quota=quota,
        registry_path=REGISTRY,
        limit=5,
        agent_id=agent_id,
    )


def test_unscoped_diagnose_lists_identities_without_a_heartbeat_rewrite() -> None:
    packet = _packet(_quota(migration=False), agent_id=None)
    signals = packet["quota_signals"]
    identity = packet["identity_query"]
    commands = packet["agent_commands"]

    assert isinstance(signals, dict)
    assert signals["should_run"] is False
    assert signals["effective_action"] == "automation_prompt_upgrade_required"
    assert packet["recommended_action"] == UNSCOPED_IDENTITY_QUERY_ACTION
    assert signals["recommended_action"] == UNSCOPED_IDENTITY_QUERY_ACTION
    assert "Regenerate" not in str(packet["recommended_action"])
    assert "not evidence that an installed heartbeat is stale" in str(signals["reason"])
    assert isinstance(identity, dict)
    assert identity["scope"] == "unscoped"
    assert identity["registered_agents"] == ["codex-side-bypass", "codex-review"]
    assert identity["retry_agent_shape"] == UNSCOPED_IDENTITY_RETRY_AGENT
    assert packet["agent_id"] is None
    assert isinstance(commands, list)
    quota_commands = [command for command in commands if "quota should-run" in command]
    assert len(quota_commands) == 1
    assert UNSCOPED_IDENTITY_RETRY_AGENT in quota_commands[0]
    assert "codex-side-bypass" not in quota_commands[0]
    assert "--agent-id" in commands[0]

    rendered = render_diagnosis_markdown(
        {
            "ok": True,
            "packet_kind": "agent_reasoning_evidence_packet",
            "agent_must_reason": True,
            "selected": packet,
            "user_prompt": "diagnose",
        }
    )
    assert "scope=unscoped" in rendered
    assert "codex-side-bypass, codex-review" in rendered
    assert "Regenerate each installed heartbeat" not in rendered


def test_registry_migration_still_recommends_heartbeat_repair() -> None:
    packet = _packet(_quota(migration=True), agent_id=None)
    assert "Regenerate each installed heartbeat" in str(packet["recommended_action"])
    assert "identity_query" not in packet
    commands = packet["agent_commands"]
    assert isinstance(commands, list)
    assert all("--agent-id" not in command for command in commands)


def test_other_quota_decisions_keep_their_explanation() -> None:
    for action, text in (
        ("terminal_no_followup", "the goal frontier is terminal and has no follow-up"),
        ("heartbeat_settled_skip", "the receipt-bound work binding is already settled"),
    ):
        quota = _quota(migration=False)
        quota["effective_action"] = action
        quota["recommended_action"] = text
        quota["reason"] = text
        packet = _packet(quota, agent_id=None)
        signals = packet["quota_signals"]
        commands = packet["agent_commands"]
        assert isinstance(signals, dict)
        assert isinstance(commands, list)
        assert packet["recommended_action"] == text
        assert signals["recommended_action"] == text
        assert signals["reason"] == text
        assert signals["effective_action"] == action
        assert "identity_query" not in packet
        assert all(UNSCOPED_IDENTITY_RETRY_AGENT not in command for command in commands)


def test_explicit_agent_id_is_not_rewritten_as_unscoped() -> None:
    packet = _packet(_quota(migration=False), agent_id="codex-side-bypass")
    assert "identity_query" not in packet
    assert "Regenerate each installed heartbeat" in str(packet["recommended_action"])
    commands = packet["agent_commands"]
    assert isinstance(commands, list)
    assert any("--agent-id codex-side-bypass" in command for command in commands)
    assert all(UNSCOPED_IDENTITY_RETRY_AGENT not in command for command in commands)

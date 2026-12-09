"""`todo add --note` must survive write, list readback, and event projection."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from loopx.event_sourced_state import (
    LOCAL_PRIVATE_PRIVACY,
    PUBLIC_BACKFILL_REDACTION,
    PUBLIC_PRIVACY,
    TODO_ADDED,
    TODO_UPDATED,
    AppendOnlyStateEventStore,
    backfill_todo_events_from_markdown,
    build_state_projection,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
GOAL_ID = "todo-add-note"
NOTE = "phase A validated; resume from durable state"
UNSAFE_NOTE = "see https://secret.example/doc before continuing"


def _write_fixture(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    repo.mkdir()
    state = repo / "ACTIVE_GOAL_STATE.md"
    state.write_text(
        "\n".join(
            [
                "---",
                f"goal_id: {GOAL_ID}",
                "updated_at: 2026-08-12T00:00:00+00:00",
                "---",
                "",
                "## Agent Todo",
                "",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "common_runtime_root": str(tmp_path / "runtime"),
                "goals": [
                    {
                        "id": GOAL_ID,
                        "status": "active",
                        "repo": str(repo),
                        "state_file": state.name,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return registry, state


def _run(registry: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", *args, "--format", "json"],
        cwd=REPO_ROOT,
        env={**os.environ, "LOOPX_REGISTRY": str(registry)},
        check=False,
        capture_output=True,
        text=True,
    )


def _payload(result: subprocess.CompletedProcess[str]) -> dict:
    assert result.stdout, result.stderr
    return json.loads(result.stdout)


def test_todo_add_note_round_trips_through_list_and_event_projection(
    tmp_path: Path,
) -> None:
    registry, state = _write_fixture(tmp_path)

    added = _run(
        registry,
        "todo",
        "add",
        "--goal-id",
        GOAL_ID,
        "--role",
        "agent",
        "--text",
        "Keep the public-safe resume note.",
        "--note",
        "  phase   A validated; resume from durable state  ",
    )
    assert added.returncode == 0, added.stderr
    added_payload = _payload(added)
    assert added_payload["note"] == NOTE
    assert "note=" in state.read_text(encoding="utf-8")

    listed = _run(registry, "todo", "list", "--goal-id", GOAL_ID, "--role", "agent")
    assert listed.returncode == 0, listed.stderr
    listed_payload = _payload(listed)
    item = listed_payload["agent_todos"]["items"][0]
    assert item["note"] == NOTE

    events = backfill_todo_events_from_markdown(
        state.read_text(encoding="utf-8"),
        goal_id=GOAL_ID,
        privacy=LOCAL_PRIVATE_PRIVACY,
        recorded_at="2026-08-12T00:00:00Z",
    )
    added_events = [event for event in events if event["event_type"] == TODO_ADDED]
    note_events = [event for event in events if event["event_type"] == TODO_UPDATED]
    assert added_events
    assert "note" not in added_events[0]["payload"]
    assert note_events[0]["payload"]["note"] == NOTE
    projection = build_state_projection(events, goal_id=GOAL_ID)
    assert projection["agent_todos"]["items"][0]["note"] == NOTE

    store = AppendOnlyStateEventStore(state.with_name("events.jsonl"))
    store.append_many(events)
    store.append_many(events)
    assert len(store.load()) == len(events)

    overlaid = _run(registry, "todo", "list", "--goal-id", GOAL_ID, "--role", "agent")
    assert overlaid.returncode == 0, overlaid.stderr
    overlaid_payload = _payload(overlaid)
    assert overlaid_payload["source"] == "event_projection_with_markdown_overlay"
    assert overlaid_payload["agent_todos"]["items"][0]["note"] == NOTE


def test_blank_todo_note_fails_closed_without_writing(tmp_path: Path) -> None:
    registry, state = _write_fixture(tmp_path)
    before = state.read_text(encoding="utf-8")

    result = _run(
        registry,
        "todo",
        "add",
        "--goal-id",
        GOAL_ID,
        "--role",
        "agent",
        "--text",
        "This todo must not be created.",
        "--note",
        "   ",
    )

    assert result.returncode == 1
    payload = _payload(result)
    assert payload["ok"] is False
    assert payload["added"] is False
    assert "non-empty public-safe text" in payload["error"]
    assert state.read_text(encoding="utf-8") == before


def test_public_backfill_redacts_unsafe_note_and_keeps_local_text() -> None:
    markdown = "\n".join(
        [
            "## Agent Todo",
            "",
            "- [ ] [P1] Record the handoff.",
            (
                "  <!-- loopx:todo todo_id=todo_note001 status=open "
                "task_class=advancement_task "
                "note=see%20https%3A%2F%2Fsecret.example%2Fdoc%20before%20continuing -->"
            ),
        ]
    )

    public_events = backfill_todo_events_from_markdown(
        markdown,
        goal_id=GOAL_ID,
        privacy=PUBLIC_PRIVACY,
        recorded_at="2026-08-12T00:00:00Z",
    )
    public_blob = json.dumps(public_events)
    assert "secret.example" not in public_blob
    assert "https://" not in public_blob
    public_note = next(
        event["payload"]["note"]
        for event in public_events
        if event["event_type"] == TODO_UPDATED
    )
    assert public_note == PUBLIC_BACKFILL_REDACTION
    public_projection = build_state_projection(public_events, goal_id=GOAL_ID)
    assert public_projection["agent_todos"]["items"][0]["note"] == PUBLIC_BACKFILL_REDACTION

    local_events = backfill_todo_events_from_markdown(
        markdown,
        goal_id=GOAL_ID,
        privacy=LOCAL_PRIVATE_PRIVACY,
        recorded_at="2026-08-12T00:00:00Z",
    )
    local_note = next(
        event["payload"]["note"]
        for event in local_events
        if event["event_type"] == TODO_UPDATED
    )
    assert local_note == UNSAFE_NOTE
    local_projection = build_state_projection(local_events, goal_id=GOAL_ID)
    assert local_projection["agent_todos"]["items"][0]["note"] == UNSAFE_NOTE


def test_backfill_without_note_does_not_emit_an_update() -> None:
    events = backfill_todo_events_from_markdown(
        "\n".join(
            [
                "## Agent Todo",
                "",
                "- [ ] [P1] Advance without a note.",
                (
                    "  <!-- loopx:todo todo_id=todo_plain001 status=open "
                    "task_class=advancement_task -->"
                ),
            ]
        ),
        goal_id=GOAL_ID,
        privacy=PUBLIC_PRIVACY,
        recorded_at="2026-08-12T00:00:00Z",
    )

    assert events
    assert all(event["event_type"] != TODO_UPDATED for event in events)
    projection = build_state_projection(events, goal_id=GOAL_ID)
    assert "note" not in projection["agent_todos"]["items"][0]

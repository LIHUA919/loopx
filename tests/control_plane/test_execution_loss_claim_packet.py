"""The execution-loss packet offers a claim only when the observation says so."""

from loopx.control_plane.work_items.unsettled_host_turn_contract import recovery_cli_actions


def _actions(can_reclaim: bool) -> list[str]:
    payload = {
        "unsettled_host_turn_recovery": {
            "repair": "execution_loss_closeout",
            "binding_id": "todo-1",
            "prior_turn_instance_id": "turn-1",
            "execution_loss": {
                "original_prepared_epoch": 1,
                "current_lease_epoch": 3,
                "current_owner": "agent-a",
                "can_reclaim_control_writer": can_reclaim,
            },
        }
    }
    return recovery_cli_actions(
        payload,
        command_prefix="loopx",
        goal_id="goal-1",
        lifecycle_actor_args=" --agent-id agent-a",
        typed_quota_guard="loopx quota should-run",
        turn_instance_id="turn-2",
    )


def test_active_original_lease_without_claimed_by_includes_managed_claim():
    actions = _actions(True)
    claim = next(action for action in actions if "todo claim " in action)
    assert "--claimed-by agent-a" in claim
    assert "--thin" in claim
    rendered = "\n".join(actions)
    assert "no claimed_by" in rendered
    assert "lease is inactive" not in rendered


def test_withheld_reclaim_keeps_the_claim_command_out():
    actions = _actions(False)
    assert not any("todo claim " in action for action in actions)

"""Managed replan must fetch journal proof for retryable zero-write host failures."""

from loopx.capabilities.native_chat.managed_retry import _review_needs_journal
from loopx.control_plane.turn_driver.host_failure import build_host_failure_record


def test_review_needs_journal_for_retryable_replan_host_failure() -> None:
    transport = {
        "result_kind": "host_failure",
        "error_code": "transport_lost",
        "host_failure": build_host_failure_record("transport_lost", attempt=1),
    }
    timeout = {
        "result_kind": "host_failure",
        "error_code": "executor_timeout",
        "host_failure": build_host_failure_record("executor_timeout", attempt=1),
    }
    auth = {
        "result_kind": "host_failure",
        "error_code": "auth_failed",
        "host_failure": build_host_failure_record("auth_failed", attempt=1),
    }
    quota = {
        "result_kind": "host_failure",
        "error_code": "quota_exhausted",
        "host_failure": build_host_failure_record("quota_exhausted", attempt=1),
    }

    assert _review_needs_journal(transport) is True
    assert _review_needs_journal(timeout) is True
    assert _review_needs_journal(auth) is False
    assert _review_needs_journal(quota) is True
    assert _review_needs_journal({"result_kind": "validation_failed"}) is True

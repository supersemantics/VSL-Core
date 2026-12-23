import pytest

from vsl_core import ACTION_KEY, DRIFT_DETECTED_KEY, Enforcement, VerbaLedger


def _gate(ledger, decision, allowed, name="refund-cap"):
    return ledger.write_gate_decision(
        identity_key="refund-agent", primitive_name=name, allowed=allowed, decision_id=decision
    )


def _action(ledger, decision, name="issue_refund"):
    return ledger.write_action(identity_key="refund-agent", action_name=name, decision_id=decision)


def test_allow_then_action_is_before_action():
    ledger = VerbaLedger()
    _gate(ledger, "d1", True)
    _action(ledger, "d1")
    assert ledger.enforcement("d1") == Enforcement.BEFORE_ACTION


def test_action_with_no_gate_record_is_after_action():
    ledger = VerbaLedger()
    _action(ledger, "d1")
    assert ledger.enforcement("d1") == Enforcement.AFTER_ACTION


def test_action_recorded_before_the_gate_is_after_action():
    ledger = VerbaLedger()
    _action(ledger, "d1")
    _gate(ledger, "d1", True)
    assert ledger.enforcement("d1") == Enforcement.AFTER_ACTION


def test_action_after_a_deny_is_after_action():
    ledger = VerbaLedger()
    _gate(ledger, "d1", False)
    _action(ledger, "d1")
    assert ledger.enforcement("d1") == Enforcement.AFTER_ACTION


def test_deny_with_no_action_held():
    ledger = VerbaLedger()
    _gate(ledger, "d1", False)
    assert ledger.enforcement("d1") == Enforcement.BEFORE_ACTION


def test_allow_with_no_action_record_is_not_observed():
    ledger = VerbaLedger()
    _gate(ledger, "d1", True)
    assert ledger.enforcement("d1") == Enforcement.NOT_OBSERVED


def test_unknown_decision_is_not_observed():
    assert VerbaLedger().enforcement("missing") == Enforcement.NOT_OBSERVED


def test_deny_then_allow_retry_then_action_is_before_action():
    ledger = VerbaLedger()
    _gate(ledger, "d1", False)
    _gate(ledger, "d1", True)
    _action(ledger, "d1")
    assert ledger.enforcement("d1") == Enforcement.BEFORE_ACTION


def test_every_gate_must_allow_before_the_action():
    ledger = VerbaLedger()
    _gate(ledger, "d1", True, name="refund-cap")
    _gate(ledger, "d1", False, name="fraud-check")
    _action(ledger, "d1")
    assert ledger.enforcement("d1") == Enforcement.AFTER_ACTION
    assert ledger.enforcement("d1", primitive_name="refund-cap") == Enforcement.BEFORE_ACTION
    assert ledger.enforcement("d1", primitive_name="fraud-check") == Enforcement.AFTER_ACTION


def test_a_second_action_without_a_fresh_allow_still_counts_the_earlier_allow():
    # Each action is judged by the latest record of each gate before it.
    ledger = VerbaLedger()
    _gate(ledger, "d1", True)
    _action(ledger, "d1")
    _gate(ledger, "d1", False)
    _action(ledger, "d1")
    assert ledger.enforcement("d1") == Enforcement.AFTER_ACTION


def test_other_decisions_do_not_interfere():
    ledger = VerbaLedger()
    _gate(ledger, "d1", True)
    _action(ledger, "d2")
    _action(ledger, "d1")
    assert ledger.enforcement("d1") == Enforcement.BEFORE_ACTION
    assert ledger.enforcement("d2") == Enforcement.AFTER_ACTION


@pytest.mark.parametrize("different_scope", [{"identity_key": "other-agent"}, {"instance_id": "other-run"}])
def test_another_scope_cannot_overwrite_a_deny(different_scope):
    ledger = VerbaLedger()
    scope = {"identity_key": "refund-agent", "instance_id": "run"}
    ledger.write_gate_decision(**scope, primitive_name="cap", allowed=False, decision_id="shared")
    ledger.write_gate_decision(**{**scope, **different_scope}, primitive_name="cap",
                               allowed=True, decision_id="shared")
    assert ledger.enforcement("shared") == Enforcement.BEFORE_ACTION
    ledger.write_action(**scope, action_name="refund", decision_id="shared")
    assert ledger.enforcement("shared") == Enforcement.AFTER_ACTION


def test_a_restart_between_the_check_and_the_action_keeps_the_check():
    ledger = VerbaLedger()
    ledger.write_gate_decision(identity_key="a", instance_id="first", primitive_name="cap", allowed=True, decision_id="d")
    ledger.write_action(identity_key="a", instance_id="second", action_name="refund", decision_id="d")
    assert ledger.enforcement("d") == Enforcement.BEFORE_ACTION


def test_a_restart_does_not_lose_a_deny():
    ledger = VerbaLedger()
    ledger.write_gate_decision(identity_key="a", instance_id="first", primitive_name="cap", allowed=False, decision_id="d")
    ledger.write_action(identity_key="a", instance_id="second", action_name="refund", decision_id="d")
    assert ledger.enforcement("d") == Enforcement.AFTER_ACTION


def test_after_a_restart_the_new_instances_own_check_decides():
    ledger = VerbaLedger()
    for instance, allowed in (("first", True), ("second", False), ("first", True)):
        ledger.write_gate_decision(identity_key="a", instance_id=instance, primitive_name="cap", allowed=allowed, decision_id="d")
    ledger.write_action(identity_key="a", instance_id="second", action_name="refund", decision_id="d")
    assert ledger.enforcement("d") == Enforcement.AFTER_ACTION


def test_handover_does_not_substitute_for_the_receivers_gate():
    ledger = VerbaLedger()
    ledger.write_gate_decision(identity_key="sender", primitive_name="cap", allowed=True, decision_id="shared")
    handover = ledger.write_handover(identity_key="sender", to_identity_key="receiver",
                                     decision_id="shared", reason="delegate")
    ledger.write_action(identity_key="receiver", action_name="refund", decision_id="shared",
                         caused_by=handover.entry_id)
    assert ledger.enforcement("shared") == Enforcement.AFTER_ACTION


def test_handover_with_both_agents_gated_is_before_action():
    ledger = VerbaLedger()
    ledger.write_gate_decision(identity_key="sender", primitive_name="cap", allowed=True, decision_id="shared")
    handover = ledger.write_handover(identity_key="sender", to_identity_key="receiver",
                                     decision_id="shared", reason="delegate")
    ledger.write_gate_decision(identity_key="receiver", primitive_name="cap", allowed=True,
                               decision_id="shared", caused_by=handover.entry_id)
    ledger.write_action(identity_key="receiver", action_name="refund", decision_id="shared")
    assert ledger.enforcement("shared") == Enforcement.BEFORE_ACTION


def test_enforcement_by_decision():
    ledger = VerbaLedger()
    _gate(ledger, "ok", True)
    _action(ledger, "ok")
    _action(ledger, "skipped")
    _gate(ledger, "pending", True)
    ledger.write_monitor(identity_key="refund-agent", drift_detected=False, decision_id="plain-monitor")
    assert ledger.enforcement_by_decision() == {
        "ok": Enforcement.BEFORE_ACTION,
        "skipped": Enforcement.AFTER_ACTION,
        "pending": Enforcement.NOT_OBSERVED,
    }


def test_action_record_shape():
    entry = _action(VerbaLedger(), "d1")
    assert entry.payload[ACTION_KEY] == {"name": "issue_refund"}
    assert entry.payload[DRIFT_DETECTED_KEY] is False
    assert entry.decision_id == "d1"


def test_action_record_keys_cannot_be_overwritten():
    entry = VerbaLedger().write_action(
        identity_key="a", action_name="issue_refund", decision_id="d1",
        extra_payload={ACTION_KEY: "forged", DRIFT_DETECTED_KEY: True, "amount": 40},
    )
    assert entry.payload[ACTION_KEY] == {"name": "issue_refund"}
    assert entry.payload[DRIFT_DETECTED_KEY] is False
    assert entry.payload["amount"] == 40


@pytest.mark.parametrize("kwargs", [{"decision_id": ""}, {"action_name": " "}])
def test_write_action_rejects_missing_fields(kwargs):
    args = {"identity_key": "a", "action_name": "issue_refund", "decision_id": "d1", **kwargs}
    with pytest.raises(ValueError):
        VerbaLedger().write_action(**args)


def test_action_records_do_not_break_the_audit():
    ledger = VerbaLedger()
    _gate(ledger, "d1", True)
    _action(ledger, "d1")
    report = ledger.audit()
    assert report.all_passed
    assert len(report.checks_passed) == 5
    assert ledger.verify_integrity()


def _append_at(ledger, timestamp, payload, decision="d1"):
    from vsl_core import LedgerEntry, LedgerEntryType

    ledger.store.append(LedgerEntry(
        entry_type=LedgerEntryType.MONITOR, identity_key="refund-agent",
        decision_id=decision, payload=payload, timestamp=timestamp,
    ))


@pytest.mark.parametrize("filler", [
    {ACTION_KEY: {"name": "issue_refund"}, DRIFT_DETECTED_KEY: False},
    {"handover": {"from_identity": "a", "to_identity": "b", "reason": "r"}, DRIFT_DETECTED_KEY: False},
])
def test_action_and_handover_records_do_not_hide_a_monitoring_gap(filler):
    ledger = VerbaLedger()
    _append_at(ledger, 0.0, {DRIFT_DETECTED_KEY: False})
    for t in (5.0, 10.0, 15.0):  # frequent records that are not monitoring
        _append_at(ledger, t, filler)
    _append_at(ledger, 20.0, {DRIFT_DETECTED_KEY: False})
    report = ledger.audit(max_monitor_gap_seconds=8.0)
    assert "no_monitoring_gaps" in report.checks_failed


def test_gate_decisions_still_count_as_monitoring():
    ledger = VerbaLedger()
    for t in (0.0, 5.0, 10.0):
        _append_at(ledger, t, {"primitive_name": "refund-cap", "allowed": True, DRIFT_DETECTED_KEY: False})
    assert "no_monitoring_gaps" in ledger.audit(max_monitor_gap_seconds=8.0).checks_passed


def test_enforcement_survives_a_jsonl_round_trip(tmp_path):
    from vsl_core import JsonlLedgerStore

    path = tmp_path / "decisions.jsonl"
    ledger = VerbaLedger(JsonlLedgerStore(path))
    _gate(ledger, "d1", True)
    _action(ledger, "d1")
    reloaded = VerbaLedger(JsonlLedgerStore(path))
    assert reloaded.enforcement("d1") == Enforcement.BEFORE_ACTION

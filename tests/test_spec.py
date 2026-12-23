"""Governance specs (vsl_core.spec): the template, the checker, the builder,
the schema and the docs that explain them stay in step with the package."""

import asyncio
import copy
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from vsl_core import (
    AutomationDeniedException,
    Enforcement,
    GammaEstimate,
    InvariantViolation,
    LedgerEntryType,
    VerbaLedger,
)
from vsl_core.catalog.loader import load_drift_classes, load_stabilisation_operators
from vsl_core.spec import (
    CONSTRUCTS,
    DECISION_POINT_KINDS,
    SpecError,
    build_spec,
    check_spec,
    explain,
    schema,
    skill_text,
    template_text,
)
from vsl_core.spec.__main__ import main as cli

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_DIR = ROOT / "examples" / "governance-spec"
EXAMPLE = EXAMPLE_DIR / "refund-agent.yaml"
GUIDE = ROOT / "docs" / "governance-spec" / "GUIDE.md"
PUBLISHED_SCHEMA = ROOT / "docs" / "governance-spec" / "vsl-governance.schema.json"

yaml = pytest.importorskip("yaml")


async def _true(_):
    return True


async def _false(_):
    return False


async def _gamma_2(_):
    return GammaEstimate(gamma_hat=2.0)


async def _gamma_low(_):
    return GammaEstimate(gamma_hat=0.5)


def example() -> dict:
    return yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))


def example_resolver(**overrides):
    funcs = {
        "refund_rules:within_cap": _true,
        "refund_rules:recipient_is_requester": _true,
        "refund_rules:history_headroom": _gamma_2,
        "refund_rules:email_topic_score": _gamma_2,
    }
    funcs.update(overrides)
    return funcs


def levels(findings):
    return [f.level for f in findings]


def messages(findings, level=None):
    return " | ".join(f"{f.path}: {f.message}" for f in findings if level is None or f.level == level)


# --- template ---------------------------------------------------------------


def test_blank_template_reports_only_todos():
    findings = check_spec(yaml.safe_load(template_text()))
    assert findings, "the blank template must say what is left to fill"
    assert set(levels(findings)) == {"todo"}, messages(findings)


def test_template_cannot_be_built():
    with pytest.raises(SpecError) as exc:
        build_spec(yaml.safe_load(template_text()))
    assert all(f.level == "todo" for f in exc.value.findings)


def test_template_mentions_every_top_level_section_of_the_schema():
    text = template_text()
    for key in schema()["properties"]:
        assert re.search(rf"^{key}:", text, re.M), key


# --- the worked example -----------------------------------------------------


def test_example_is_complete_and_consistent():
    assert check_spec(EXAMPLE) == []


def test_example_builds_into_vsl_core_objects():
    spec = build_spec(EXAMPLE, resolve=example_resolver())
    assert spec.identity_key.value == "refund-agent"
    assert spec.specification.version == "0.1.0"
    assert spec.specification.approved_by.name == "Finance Operations"
    assert [g.name for g in spec.gates_for("issue_refund")] == ["refund-cap", "refund-within-history"]
    assert spec.invariants["refund-cap"].on_violation.name == "Refund Blocked"
    history = spec.pre_nodes["refund-within-history"]
    assert history.gamma_threshold == 1.2
    assert history.fallback.on_failure == "AUTOMATION_DENIED" and history.fallback.max_retries == 0
    assert spec.terminal_for_gate["refund-within-history"] == "Refund Blocked"
    (cluster,) = spec.clusters
    assert [k.value for k in cluster.constituents] == ["refund-agent", "goodwill-credit-agent"]
    assert cluster.cluster_pre_nodes[0].authority == "Finance Operations"
    assert cluster.invariants[0].name == "refund-cap"
    with pytest.raises(ValueError, match="without a"):
        spec.specification.activate()  # no Proofing/Binding yet


def test_cluster_membership_revision_round_trips_through_spec():
    data = example()
    members = data["clusters"][0]["constituents"]
    from vsl_core.identity import ClusterKey, IdentityKey
    previous = ClusterKey.from_constituents((IdentityKey(members[0]), IdentityKey("previous-agent")))
    data["clusters"][0].update(membership_revision=2, predecessor_cluster_key=previous.value)
    (cluster,) = build_spec(data, resolve=example_resolver()).clusters
    assert (cluster.membership_revision, cluster.predecessor_cluster_key) == (2, previous.value)


@pytest.mark.parametrize("updates,path", [
    ({"constituents": ["a", "a"]}, "clusters[0].constituents[1]"),
    ({"constituents": ["a", " "]}, "clusters[0].constituents[1]"),
    ({"membership_revision": 0}, "clusters[0].membership_revision"),
    ({"membership_revision": 2}, "clusters[0].predecessor_cluster_key"),
    ({"predecessor_cluster_key": "old"}, "clusters[0].predecessor_cluster_key"),
])
def test_cluster_spec_rejects_invalid_membership(updates, path):
    data = example()
    data["clusters"][0].update(updates)
    assert any(f.level == "error" and f.path == path for f in check_spec(data))
    with pytest.raises(SpecError):
        build_spec(data, resolve=example_resolver())


def test_cluster_spec_rejects_current_key_as_predecessor():
    from vsl_core.identity import ClusterKey, IdentityKey
    data = example()
    members = tuple(IdentityKey(m) for m in data["clusters"][0]["constituents"])
    data["clusters"][0].update(membership_revision=2, predecessor_cluster_key=ClusterKey.from_constituents(members).value)
    assert any(f.level == "error" and f.path == "clusters[0].predecessor_cluster_key" for f in check_spec(data))
    with pytest.raises(SpecError):
        build_spec(data, resolve=example_resolver())


def test_spec_builds_executable_cluster_rules():
    data = example()
    cluster = data["clusters"][0]
    cluster["cluster_pre_nodes"][0].update(monitor="refund_rules:aggregate_monitor", gamma_threshold=1.2)
    cluster["cluster_inadmissible_states"][0]["detector"] = "refund_rules:aggregate_detector"
    built = build_spec(data, resolve=example_resolver(**{
        "refund_rules:aggregate_monitor": _gamma_low,
        "refund_rules:aggregate_detector": _true,
    }))
    report = asyncio.run(built.clusters[0].evaluate({}))
    assert not report.pre_nodes[0].satisfied
    assert report.pre_nodes[0].gamma_threshold == 1.2
    assert report.invariants[0].holds
    assert report.inadmissible_states[0].detected
    assert not report.passes
    from vsl_core.conformance.reference_adapter import PlainPythonReferenceAdapter
    for _, gate in built.compile(PlainPythonReferenceAdapter(), "issue_refund"):
        asyncio.run(gate({}))


@pytest.mark.parametrize("field,value", [
    ("monitor", "not-a-callable-reference"),
    ("gamma_threshold", 1.0),
])
def test_spec_rejects_invalid_cluster_monitor_configuration(field, value):
    data = example()
    data["clusters"][0]["cluster_pre_nodes"][0][field] = value
    assert any(f.level == "error" and f.path.endswith(field) for f in check_spec(data))
    with pytest.raises(SpecError):
        build_spec(data, resolve=example_resolver())


@pytest.mark.parametrize("factor", [float("nan"), float("inf"), 0])
def test_spec_rejects_invalid_cluster_intervention_factor(factor):
    data = example()
    data["clusters"][0]["cluster_pre_nodes"][0]["fallback"] = {"delta_factor": factor}
    assert any(f.level == "error" and f.path.endswith("fallback.delta_factor") for f in check_spec(data))
    with pytest.raises(SpecError):
        build_spec(data, resolve=example_resolver())


def test_spec_rejects_nonfinite_authority_response_time():
    data = example()
    data["authorities"][0]["response_time_sla_seconds"] = float("nan")
    assert any(f.level == "error" and f.path.endswith("response_time_sla_seconds") for f in check_spec(data))
    with pytest.raises(SpecError):
        build_spec(data, resolve=example_resolver())


def test_spec_rejects_invalid_cluster_detector_reference():
    data = example()
    data["clusters"][0]["cluster_inadmissible_states"][0]["detector"] = "not-a-callable-reference"
    assert any(f.level == "error" and f.path.endswith(".detector") for f in check_spec(data))
    with pytest.raises(SpecError):
        build_spec(data, resolve=example_resolver())


@pytest.mark.parametrize("members", [["a"], ["a", "a"], ["a", " "]])
def test_schema_rejects_invalid_cluster_membership(members):
    jsonschema = pytest.importorskip("jsonschema")
    data = example()
    data["clusters"][0]["constituents"] = members
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, schema())


def cluster_bound_example():
    data = example()
    data["decision_points"][0]["cluster_gates"] = ["support-refunds-desk"]
    cluster = data["clusters"][0]
    cluster["cluster_pre_nodes"][0]["monitor"] = "refund_rules:cluster_monitor"
    cluster["cluster_inadmissible_states"][0]["detector"] = "refund_rules:cluster_detector"

    async def monitor(state):
        return GammaEstimate(gamma_hat=state["headroom"])

    async def detector(state):
        return state["exceeded"]

    async def cap(state):
        return state.get("valid", True)

    return data, example_resolver(**{
        "refund_rules:cluster_monitor": monitor,
        "refund_rules:cluster_detector": detector,
        "refund_rules:within_cap": cap,
    })


def test_cluster_bound_decision_records_individual_and_cluster_gates():
    data, resolver = cluster_bound_example()
    spec = build_spec(data, resolve=resolver)
    ledger = VerbaLedger()
    state = {"headroom": 2.0, "exceeded": False}
    records = asyncio.run(spec.check_decision(
        "issue_refund", {}, ledger=ledger, decision_id="cluster-d1",
        cluster_states={"support-refunds-desk": state},
    ))
    assert [r.payload["primitive_name"] for r in records] == [
        "refund-cap", "refund-within-history", "cluster:support-refunds-desk",
    ]
    cluster_record = records[-1]
    assert cluster_record.cluster_key == spec.clusters[0].cluster_key.value
    assert cluster_record.payload["allowed"] is True
    assert cluster_record.payload["membership_revision"] == 1
    assert cluster_record.payload["cluster_pre_nodes"][0]["gamma_hat"] == 2.0
    assert cluster_record.payload["cluster_pre_nodes"][0]["delta_estimation_error"] == 0.0
    spec.record_action("issue_refund", ledger=ledger, decision_id="cluster-d1")
    assert ledger.enforcement("cluster-d1") == Enforcement.BEFORE_ACTION


@pytest.mark.parametrize("state", [
    {"headroom": 1.1, "exceeded": False},
    {"headroom": 2.0, "exceeded": True},
])
def test_cluster_denial_blocks_action_even_after_individual_gates_pass(state):
    data, resolver = cluster_bound_example()
    spec = build_spec(data, resolve=resolver)
    ledger = VerbaLedger()
    actions = []

    async def run():
        await spec.check_decision("issue_refund", {}, ledger=ledger, decision_id="cluster-d2",
                                  cluster_states={"support-refunds-desk": state})
        actions.append("refund")

    with pytest.raises(AutomationDeniedException, match="Cluster"):
        asyncio.run(run())
    assert actions == []
    entries = list(ledger.store.all_entries())
    assert entries[-2].payload["primitive_name"] == "cluster:support-refunds-desk"
    assert entries[-2].payload["allowed"] is False
    assert entries[-1].entry_type == LedgerEntryType.PRE_NODE
    assert entries[-1].caused_by == entries[-2].entry_id


def test_cluster_invariant_denial_records_terminal():
    data, resolver = cluster_bound_example()
    spec = build_spec(data, resolve=resolver)
    ledger = VerbaLedger()
    with pytest.raises(InvariantViolation) as exc:
        asyncio.run(spec.check_decision(
            "issue_refund", {}, ledger=ledger, decision_id="cluster-d3",
            cluster_states={"support-refunds-desk": {"headroom": 2.0, "exceeded": False, "valid": False}},
        ))
    assert (exc.value.invariant_name, exc.value.terminal_state_name) == ("refund-cap", "Refund Blocked")
    gate, block, terminal = list(ledger.store.all_entries())[-3:]
    assert gate.payload["allowed"] is False
    assert terminal.entry_type == LedgerEntryType.TERMINAL and terminal.caused_by == block.entry_id
    assert terminal.cluster_key == spec.clusters[0].cluster_key.value


def test_every_bound_cluster_must_pass():
    data, resolver = cluster_bound_example()
    other = copy.deepcopy(data["clusters"][0])
    other["name"] = "other-desk"
    data["clusters"].append(other)
    data["decision_points"][0]["cluster_gates"].append("other-desk")
    spec = build_spec(data, resolve=resolver)
    ledger = VerbaLedger()
    states = {
        "support-refunds-desk": {"headroom": 2.0, "exceeded": False},
        "other-desk": {"headroom": 0.9, "exceeded": True},
    }
    with pytest.raises(AutomationDeniedException, match="other-desk"):
        asyncio.run(spec.check_decision("issue_refund", {}, ledger=ledger, decision_id="multi",
                                        cluster_states=states))
    cluster_entries = [entry for entry in ledger.store.all_entries()
                       if entry.payload.get("primitive_name", "").startswith("cluster:")
                       and "allowed" in entry.payload]
    assert [entry.payload["allowed"] for entry in cluster_entries] == [True, False]


def test_cluster_rule_error_stops_decision_without_action():
    data, resolver = cluster_bound_example()
    spec = build_spec(data, resolve=resolver)
    ledger = VerbaLedger()
    actions = []

    async def run():
        await spec.check_decision("issue_refund", {}, ledger=ledger, decision_id="error",
                                  cluster_states={"support-refunds-desk": {}})
        actions.append("refund")

    with pytest.raises(KeyError, match="headroom"):
        asyncio.run(run())
    assert actions == []


@pytest.mark.parametrize("states", [None, {}, {"support-refunds-desk": None}])
def test_cluster_bound_decision_denies_missing_state_before_individual_gates(states):
    data, resolver = cluster_bound_example()
    spec = build_spec(data, resolve=resolver)
    ledger = VerbaLedger()
    with pytest.raises(AutomationDeniedException, match="state is unavailable"):
        asyncio.run(spec.check_decision("issue_refund", {}, ledger=ledger, decision_id="cluster-d4",
                                        cluster_states=states))
    gate, block = ledger.store.all_entries()
    assert gate.payload["cluster_state_error"] == "unavailable"
    assert gate.payload["allowed"] is False
    assert block.caused_by == gate.entry_id


def test_compiled_cluster_gate_fetches_current_state_and_blocks():
    from vsl_core.conformance.reference_adapter import PlainPythonReferenceAdapter
    data, resolver = cluster_bound_example()
    spec = build_spec(data, resolve=resolver)
    ledger = VerbaLedger()
    calls = []

    async def provider(cluster, candidate):
        calls.append((cluster.name, candidate["id"]))
        return candidate["aggregate"]

    compiled = spec.compile(PlainPythonReferenceAdapter(), "issue_refund", ledger=ledger,
                            decision_id=lambda candidate: candidate["id"], cluster_state_provider=provider)
    assert [name for name, _ in compiled] == ["refund-cap", "refund-within-history", "cluster:support-refunds-desk"]

    async def run(candidate):
        for _, gate in compiled:
            await gate(candidate)

    asyncio.run(run({"id": "ok", "aggregate": {"headroom": 2.0, "exceeded": False}}))
    with pytest.raises(AutomationDeniedException):
        asyncio.run(run({"id": "blocked", "aggregate": {"headroom": 0.9, "exceeded": True}}))
    assert calls == [("support-refunds-desk", "ok"), ("support-refunds-desk", "blocked")]
    assert [entry.payload["allowed"] for entry in ledger.store.all_entries()
            if entry.payload.get("primitive_name") == "cluster:support-refunds-desk"] == [True, False]


def test_cluster_bound_compile_requires_provider_and_cannot_compile_one_gate():
    from vsl_core.conformance.reference_adapter import PlainPythonReferenceAdapter
    data, resolver = cluster_bound_example()
    spec = build_spec(data, resolve=resolver)
    adapter = PlainPythonReferenceAdapter()
    with pytest.raises(ValueError, match="cluster_state_provider"):
        spec.compile(adapter, "issue_refund")
    with pytest.raises(TypeError, match="cluster_state_provider"):
        spec.compile(adapter, "issue_refund", cluster_state_provider=42)
    with pytest.raises(ValueError, match="cluster gates"):
        spec.gates_for("issue_refund")
    with pytest.raises(ValueError, match="use compile"):
        spec.compile_gate(adapter, "refund-cap")


def test_compiled_cluster_gate_denies_missing_state_and_propagates_provider_errors():
    from vsl_core.conformance.reference_adapter import PlainPythonReferenceAdapter
    data, resolver = cluster_bound_example()
    spec = build_spec(data, resolve=resolver)
    ledger = VerbaLedger()

    async def missing(_cluster, _candidate):
        return None

    gate = spec.compile(PlainPythonReferenceAdapter(), "issue_refund", ledger=ledger,
                        decision_id="missing", cluster_state_provider=missing)[-1][1]
    with pytest.raises(AutomationDeniedException, match="state is unavailable"):
        asyncio.run(gate({}))
    assert list(ledger.store.all_entries())[-1].payload["cluster_state_error"] == "unavailable"

    async def unavailable(_cluster, _candidate):
        raise RuntimeError("state store unavailable")

    gate = spec.compile(PlainPythonReferenceAdapter(), "issue_refund", cluster_state_provider=unavailable)[-1][1]
    with pytest.raises(RuntimeError, match="state store unavailable"):
        asyncio.run(gate({}))


def test_compile_decision_provides_one_gate_and_short_circuits_failures():
    from vsl_core.conformance.reference_adapter import PlainPythonReferenceAdapter
    data, resolver = cluster_bound_example()
    spec = build_spec(data, resolve=resolver)
    calls = []

    async def provider(_cluster, candidate):
        calls.append("provider")
        return candidate["aggregate"]

    gate = spec.compile_decision(PlainPythonReferenceAdapter(), "issue_refund", cluster_state_provider=provider)
    asyncio.run(gate({"aggregate": {"headroom": 2.0, "exceeded": False}}))
    with pytest.raises(InvariantViolation):
        asyncio.run(gate({"valid": False, "aggregate": {"headroom": 2.0, "exceeded": False}}))
    with pytest.raises(AutomationDeniedException):
        asyncio.run(gate({"aggregate": {"headroom": 0.9, "exceeded": True}}))
    assert calls == ["provider", "provider"]


def test_cluster_bound_decisions_reserve_capacity_before_action(tmp_path):
    from vsl_core import SQLiteClusterReservationStore

    data, resolver = cluster_bound_example()
    spec = build_spec(data, resolve=resolver)
    store = SQLiteClusterReservationStore(tmp_path / "reservations.db")

    async def run():
        ready = asyncio.Event()
        calls = 0

        async def aggregate(_cluster, _candidate, items, proposed):
            nonlocal calls
            calls += 1
            if calls <= 2:
                if calls == 2:
                    ready.set()
                await ready.wait()
            total = sum(item.payload["amount"] for item in items) + proposed["amount"]
            return {"headroom": 100 / total, "exceeded": total > 100}

        async def decide(identifier):
            return await spec.reserve_decision(
                "issue_refund", {}, store=store, reservation_id=identifier,
                cluster_payloads={"support-refunds-desk": {"amount": 50}},
                aggregate_state=aggregate, ledger=VerbaLedger(), decision_id=identifier,
            )

        outcomes = await asyncio.gather(decide("refund"), decide("credit"), return_exceptions=True)
        successes = [outcome for outcome in outcomes if not isinstance(outcome, BaseException)]
        failures = [outcome for outcome in outcomes if isinstance(outcome, BaseException)]
        assert len(successes) == 1
        assert len(failures) == 1 and isinstance(failures[0], AutomationDeniedException)
        assert (await store.get(successes[0].reservation_id)).status == "reserved"
        assert calls >= 3  # A conflicting decision is rechecked against the winning reservation.
        await store.commit(successes[0].reservation_id)

    asyncio.run(run())


def test_cluster_audit_links_cross_agent_handover_decisions_and_outcomes(tmp_path):
    from vsl_core import JsonlLedgerStore, SQLiteClusterReservationStore

    data, resolver = cluster_bound_example()
    refund = build_spec(data, resolve=resolver)
    credit_data = copy.deepcopy(data)
    credit_data["agent"]["identity_key"] = "goodwill-credit-agent"
    credit = build_spec(credit_data, resolve=resolver)
    cluster = refund.clusters[0]
    store = SQLiteClusterReservationStore(tmp_path / "reservations.db")
    ledger_path = tmp_path / "ledger.jsonl"
    ledger = VerbaLedger(JsonlLedgerStore(ledger_path))

    async def aggregate(_cluster, _candidate, _items, _proposed):
        return {"headroom": 2.0, "exceeded": False}

    async def run():
        await refund.reserve_decision(
            "issue_refund", {}, store=store, reservation_id="refund-1",
            cluster_payloads={cluster.name: {"private": "customer-data"}}, aggregate_state=aggregate,
            ledger=ledger, decision_id="workflow",
        )
        refund_event, = await store.audit_events("refund-1")
        refund_action = refund.record_action(
            "issue_refund", ledger=ledger, decision_id="workflow", reservation_id="refund-1",
            outcome="succeeded", caused_by=refund_event.gate_entry_id,
        )
        await store.record_action_outcome("refund-1", outcome="succeeded", ledger_entry_id=refund_action.entry_id)
        await store.commit("refund-1")
        handover = ledger.write_handover(
            identity_key="refund-agent", to_identity_key="goodwill-credit-agent", decision_id="workflow",
            reason="review", cluster_key=cluster.cluster_key.value, caused_by=refund_action.entry_id,
        )
        await credit.reserve_decision(
            "issue_refund", {}, store=store, reservation_id="credit-1",
            cluster_payloads={cluster.name: {"private": "customer-data"}}, aggregate_state=aggregate,
            ledger=ledger, decision_id="workflow", caused_by=handover.entry_id,
        )
        credit_event, = await store.audit_events("credit-1")
        entries = {entry.entry_id: entry for entry in ledger.store.all_entries()}
        gate = entries[credit_event.gate_entry_id]
        assert credit_event.caused_by_entry_id == handover.entry_id == gate.caused_by
        assert handover.caused_by == refund_action.entry_id == entries[refund_action.entry_id].entry_id
        assert gate.identity_key == credit_event.identity_key == "goodwill-credit-agent"
        assert gate.payload["reservation_id"] == credit_event.reservation_id == "credit-1"
        assert gate.payload["cluster_pre_nodes"][0]["gamma_hat"] == 2.0
        assert gate.payload["membership_revision"] == credit_event.membership_revision == 1
        action = credit.record_action(
            "issue_refund", ledger=ledger, decision_id="workflow", reservation_id="credit-1",
            outcome="failed", caused_by=gate.entry_id,
        )
        await store.record_action_outcome("credit-1", outcome="failed", ledger_entry_id=action.entry_id)
        await store.release("credit-1")
        events = await SQLiteClusterReservationStore(store.path).audit_events("credit-1")
        assert [event.event_type for event in events] == ["reserved", "action_outcome", "released"]
        assert events[1].outcome == "failed" and events[1].ledger_entry_id == action.entry_id
        assert "customer-data" not in repr(events)
        reopened = VerbaLedger(JsonlLedgerStore(ledger_path))
        assert reopened.verify_integrity()
        assert action.entry_id in {entry.entry_id for entry in reopened.store.all_entries()}

    asyncio.run(run())


def test_cluster_audit_links_only_the_gate_from_the_successful_snapshot(tmp_path):
    from vsl_core import SQLiteClusterReservationStore

    data, resolver = cluster_bound_example()
    spec = build_spec(data, resolve=resolver)
    cluster = spec.clusters[0]
    store = SQLiteClusterReservationStore(tmp_path / "reservations.db")
    ledger = VerbaLedger()
    calls = 0

    async def allow(_snapshots, _payloads):
        pass

    async def aggregate(_cluster, _candidate, _items, _proposed):
        nonlocal calls
        calls += 1
        if calls == 1:
            await store.reserve([cluster], spec.identity_key, "competitor", {cluster.name: 1}, allow)
        return {"headroom": 2.0, "exceeded": False}

    async def run():
        await spec.reserve_decision(
            "issue_refund", {}, store=store, reservation_id="retried",
            cluster_payloads={cluster.name: 1}, aggregate_state=aggregate, ledger=ledger, decision_id="decision",
        )
        entries = [entry for entry in ledger.store.all_entries()
                   if entry.payload.get("primitive_name") == f"cluster:{cluster.name}"]
        assert calls == 2 and len(entries) == 2
        event, = await store.audit_events("retried")
        assert event.gate_entry_id == entries[-1].entry_id != entries[0].entry_id
        assert all(entry.payload["reservation_id"] == "retried" for entry in entries)

    asyncio.run(run())


@pytest.mark.parametrize("failure", ["individual", "missing-state"])
def test_reservation_requires_all_individual_and_cluster_checks(tmp_path, failure):
    from vsl_core import SQLiteClusterReservationStore

    data, resolver = cluster_bound_example()
    spec = build_spec(data, resolve=resolver)
    store = SQLiteClusterReservationStore(tmp_path / "reservations.db")
    ledger = VerbaLedger()

    async def aggregate(_cluster, _candidate, _items, _proposed):
        return None if failure == "missing-state" else {"headroom": 2.0, "exceeded": False}

    async def run():
        with pytest.raises(AutomationDeniedException):
            await spec.reserve_decision(
                "issue_refund", {"valid": failure != "individual"}, store=store, reservation_id="denied",
                cluster_payloads={"support-refunds-desk": 10}, aggregate_state=aggregate,
                ledger=ledger, decision_id="denied",
            )
        assert await store.get("denied") is None
        assert any(entry.payload.get("reservation_id") == "denied" and entry.payload.get("allowed") is False
                   for entry in ledger.store.all_entries())

    asyncio.run(run())


def test_cluster_invariant_halts_shared_store_until_authorised_recovery(tmp_path):
    from vsl_core import ClusterHalted, ClusterInvariantViolation, Evidence, SQLiteClusterReservationStore

    data, resolver = cluster_bound_example()
    spec = build_spec(data, resolve=resolver)
    store = SQLiteClusterReservationStore(tmp_path / "reservations.db")
    cluster = spec.clusters[0]
    evidence = Evidence("Investigated the shared budget.", "Correct the budget policy.")

    async def aggregate(_cluster, candidate, _items, _proposed):
        return {"headroom": 2.0, "exceeded": False, "valid": candidate.get("cluster_valid", True)}

    async def decide(identifier, **candidate):
        return await spec.reserve_decision(
            "issue_refund", candidate, store=store, reservation_id=identifier,
            cluster_payloads={cluster.name: 10}, aggregate_state=aggregate,
            ledger=VerbaLedger(), decision_id=identifier,
        )

    async def run():
        await decide("in-flight")
        with pytest.raises(ClusterInvariantViolation):
            await decide("violation", cluster_valid=False)
        reopened = SQLiteClusterReservationStore(store.path)
        halt = await reopened.get_halt(cluster)
        assert halt.invariant_name == "refund-cap"
        assert halt.authority == spec.authorities["finance-ops"]
        events = await reopened.pending_escalations()
        assert len(events) == 1 and events[0].authorities == (halt.authority,)
        with pytest.raises(ClusterHalted):
            await decide("blocked")
        with pytest.raises(ValueError, match="authority"):
            await reopened.reenable(cluster, halt_id=halt.halt_id, authority=spec.authorities["support-lead"],
                                    authorised_by="reviewer", evidence=evidence)
        with pytest.raises(ValueError, match="outstanding"):
            await reopened.reenable(cluster, halt_id=halt.halt_id, authority=halt.authority,
                                    authorised_by="reviewer", evidence=evidence)
        await reopened.commit("in-flight")
        with pytest.raises(ValueError, match="Re-enable"):
            await reopened.advance_membership(cluster.add_constituent(spec.identity_key.generate()))
        with pytest.raises(ValueError, match="active"):
            await reopened.reenable(cluster, halt_id="wrong", authority=halt.authority,
                                    authorised_by="reviewer", evidence=evidence)
        transition = await reopened.reenable(cluster, halt_id=halt.halt_id, authority=halt.authority,
                                             authorised_by="reviewer", evidence=evidence)
        assert transition.authorised_by == "reviewer"
        assert await reopened.get_halt(cluster) is None
        assert (await decide("after-review")).status == "reserved"
        await reopened.mark_escalation_delivered(events[0].escalation_id)
        assert await reopened.pending_escalations() == ()

    asyncio.run(run())


def test_cluster_invariant_without_terminal_requires_explicit_recovery_authority(tmp_path):
    from vsl_core import ClusterInvariantViolation, SQLiteClusterReservationStore

    data, resolver = cluster_bound_example()
    del data["invariants"][0]["on_violation"]
    spec = build_spec(data, resolve=resolver)
    store = SQLiteClusterReservationStore(tmp_path / "reservations.db")
    cluster = spec.clusters[0]

    async def aggregate(_cluster, _candidate, _items, _proposed):
        return {"headroom": 2.0, "exceeded": False, "valid": False}

    async def decide(**extra):
        return await spec.reserve_decision(
            "issue_refund", {}, store=store, reservation_id="check",
            cluster_payloads={cluster.name: 1}, aggregate_state=aggregate,
            ledger=VerbaLedger(), decision_id="check", **extra,
        )

    async def run():
        with pytest.raises(ValueError, match="explicit recovery authority"):
            await decide()
        assert await store.get_halt(cluster) is None
        with pytest.raises(ClusterInvariantViolation):
            await decide(recovery_authorities={cluster.name: "support-lead"})
        assert (await store.get_halt(cluster)).authority == spec.authorities["support-lead"]

    asyncio.run(run())


def test_cluster_authorities_are_fixed_when_spec_is_built(tmp_path):
    from vsl_core import ClusterInvariantViolation, SQLiteClusterReservationStore

    data, resolver = cluster_bound_example()
    spec = build_spec(data, resolve=resolver)
    declared = spec.authorities["finance-ops"]
    data["terminal_states"][0]["authority"] = "support-lead"
    data["clusters"][0]["cluster_pre_nodes"][0]["authority"] = "support-lead"
    spec.authorities["finance-ops"] = spec.authorities["support-lead"]
    store = SQLiteClusterReservationStore(tmp_path / "reservations.db")

    async def aggregate(_cluster, candidate, _items, _proposed):
        return {"headroom": 0.9 if candidate["case"] == "pre-node" else 2.0,
                "exceeded": False, "valid": candidate["case"] != "invariant"}

    async def decide(case):
        return await spec.reserve_decision(
            "issue_refund", {"case": case}, store=store, reservation_id=case,
            cluster_payloads={"support-refunds-desk": 1}, aggregate_state=aggregate,
            ledger=VerbaLedger(), decision_id=case,
        )

    async def run():
        with pytest.raises(AutomationDeniedException):
            await decide("pre-node")
        (event,) = await store.pending_escalations()
        assert event.authorities == (declared,)
        with pytest.raises(ClusterInvariantViolation):
            await decide("invariant")
        assert (await store.get_halt(spec.clusters[0])).authority == declared

    asyncio.run(run())


def test_cluster_halt_invalidates_an_inflight_reservation_check(tmp_path):
    from vsl_core import ClusterHalted, ClusterInvariantViolation, SQLiteClusterReservationStore

    data, resolver = cluster_bound_example()
    spec = build_spec(data, resolve=resolver)
    store = SQLiteClusterReservationStore(tmp_path / "reservations.db")

    async def run():
        waiting, proceed = asyncio.Event(), asyncio.Event()

        async def aggregate(_cluster, candidate, _items, _proposed):
            if candidate["id"] == "allowed":
                waiting.set()
                await proceed.wait()
            return {"headroom": 2.0, "exceeded": False, "valid": candidate["id"] == "allowed"}

        async def decide(identifier):
            return await spec.reserve_decision(
                "issue_refund", {"id": identifier}, store=store, reservation_id=identifier,
                cluster_payloads={"support-refunds-desk": 1}, aggregate_state=aggregate,
                ledger=VerbaLedger(), decision_id=identifier,
            )

        pending = asyncio.create_task(decide("allowed"))
        await waiting.wait()
        with pytest.raises(ClusterInvariantViolation):
            await decide("violation")
        proceed.set()
        with pytest.raises(ClusterHalted):
            await pending
        assert await store.get("allowed") is None

    asyncio.run(run())


def test_cluster_halt_survives_later_rule_error(tmp_path):
    from vsl_core import SQLiteClusterReservationStore

    data, resolver = cluster_bound_example()

    async def broken_detector(_state):
        raise RuntimeError("detector unavailable")

    resolver["refund_rules:cluster_detector"] = broken_detector
    spec = build_spec(data, resolve=resolver)
    store = SQLiteClusterReservationStore(tmp_path / "reservations.db")

    async def aggregate(_cluster, _candidate, _items, _proposed):
        return {"headroom": 2.0, "valid": False}

    async def run():
        with pytest.raises(RuntimeError, match="detector unavailable"):
            await spec.reserve_decision(
                "issue_refund", {}, store=store, reservation_id="failure",
                cluster_payloads={"support-refunds-desk": 1}, aggregate_state=aggregate,
                ledger=VerbaLedger(), decision_id="failure",
            )
        assert (await store.get_halt(spec.clusters[0])).invariant_name == "refund-cap"
        assert len(await store.pending_escalations()) == 2
        assert await store.get("failure") is None

    asyncio.run(run())


@pytest.mark.parametrize("failure", ["invariant", "missing-state"])
def test_cluster_failure_is_escalated_if_ledger_recording_fails(tmp_path, failure):
    from vsl_core import SQLiteClusterReservationStore

    class BrokenClusterLedger(VerbaLedger):
        def write_gate_decision(self, **kwargs):
            if kwargs["primitive_name"].startswith("cluster:"):
                raise OSError("ledger unavailable")
            return super().write_gate_decision(**kwargs)

    data, resolver = cluster_bound_example()
    spec = build_spec(data, resolve=resolver)
    store = SQLiteClusterReservationStore(tmp_path / "reservations.db")

    async def aggregate(_cluster, _candidate, _items, _proposed):
        return None if failure == "missing-state" else {"headroom": 2.0, "exceeded": False, "valid": False}

    async def run():
        with pytest.raises(OSError, match="ledger unavailable"):
            await spec.reserve_decision(
                "issue_refund", {}, store=store, reservation_id="failure",
                cluster_payloads={"support-refunds-desk": 1}, aggregate_state=aggregate,
                ledger=BrokenClusterLedger(), decision_id="failure",
            )
        halt = await store.get_halt(spec.clusters[0])
        assert (halt is not None) == (failure == "invariant")
        assert len(await store.pending_escalations()) == (2 if halt else 1)

    asyncio.run(run())


def test_cluster_state_provider_error_is_escalated_and_propagates(tmp_path):
    from vsl_core import SQLiteClusterReservationStore

    data, resolver = cluster_bound_example()
    spec = build_spec(data, resolve=resolver)
    store = SQLiteClusterReservationStore(tmp_path / "reservations.db")

    async def unavailable(_cluster, _candidate, _items, _proposed):
        raise RuntimeError("sensitive provider detail")

    async def run():
        with pytest.raises(RuntimeError, match="sensitive provider detail"):
            await spec.reserve_decision(
                "issue_refund", {}, store=store, reservation_id="failure",
                cluster_payloads={"support-refunds-desk": 1}, aggregate_state=unavailable,
                ledger=VerbaLedger(), decision_id="failure",
            )
        (event,) = await store.pending_escalations()
        assert event.authorities == (spec.authorities["finance-ops"],)
        assert "RuntimeError" in event.reason and "sensitive provider detail" not in event.reason
        assert await store.get("failure") is None

    asyncio.run(run())


def test_cluster_rule_exception_is_not_treated_as_a_retryable_decision(tmp_path):
    from vsl_core import ClusterGateDenied, SQLiteClusterReservationStore

    data, resolver = cluster_bound_example()
    node = data["clusters"][0]["cluster_pre_nodes"][0]
    node["intervention"] = "refund_rules:improve_cluster"
    calls = []

    async def broken_monitor(_state):
        raise ClusterGateDenied(
            reason="monitor error", identity_key="refund-agent", cluster_name="support-refunds-desk",
            failed_pre_nodes=(node["name"],),
        )

    async def intervene(_factor):
        calls.append(True)
        return True

    resolver["refund_rules:cluster_monitor"] = broken_monitor
    resolver["refund_rules:improve_cluster"] = intervene
    spec = build_spec(data, resolve=resolver)
    store = SQLiteClusterReservationStore(tmp_path / "reservations.db")

    async def aggregate(_cluster, _candidate, _items, _proposed):
        return {"headroom": 2.0, "exceeded": False}

    async def run():
        with pytest.raises(ClusterGateDenied, match="monitor error"):
            await spec.reserve_decision(
                "issue_refund", {}, store=store, reservation_id="failure",
                cluster_payloads={"support-refunds-desk": 1}, aggregate_state=aggregate,
                ledger=VerbaLedger(), decision_id="failure", enable_interventions=True,
            )
        assert calls == []
        assert len(await store.pending_escalations()) == 1

    asyncio.run(run())


def test_cluster_invariant_failure_never_runs_intervention(tmp_path):
    from vsl_core import ClusterInvariantViolation, SQLiteClusterReservationStore

    data, resolver = cluster_bound_example()
    data["clusters"][0]["cluster_pre_nodes"][0]["intervention"] = "refund_rules:improve_cluster"
    calls = []

    async def intervene(_factor):
        calls.append(True)
        return True

    resolver["refund_rules:improve_cluster"] = intervene
    spec = build_spec(data, resolve=resolver)
    store = SQLiteClusterReservationStore(tmp_path / "reservations.db")

    async def aggregate(_cluster, _candidate, _items, _proposed):
        return {"headroom": 0.9, "exceeded": False, "valid": False}

    async def run():
        with pytest.raises(ClusterInvariantViolation):
            await spec.reserve_decision(
                "issue_refund", {}, store=store, reservation_id="violation",
                cluster_payloads={"support-refunds-desk": 1}, aggregate_state=aggregate,
                ledger=VerbaLedger(), decision_id="violation", enable_interventions=True,
            )
        assert calls == []
        assert await store.get_halt(spec.clusters[0]) is not None

    asyncio.run(run())


def test_cluster_halt_prevents_intervention_not_yet_started(tmp_path):
    from vsl_core import ClusterHalted, SQLiteClusterReservationStore

    data, resolver = cluster_bound_example()
    data["clusters"][0]["cluster_pre_nodes"][0]["intervention"] = "refund_rules:improve_cluster"
    calls = []

    async def intervene(_factor):
        calls.append(True)
        return True

    resolver["refund_rules:improve_cluster"] = intervene
    spec = build_spec(data, resolve=resolver)
    store = SQLiteClusterReservationStore(tmp_path / "reservations.db")
    cluster = spec.clusters[0]

    async def run():
        waiting, proceed = asyncio.Event(), asyncio.Event()
        original_get_halt = store.get_halt

        async def delayed_get_halt(current):
            waiting.set()
            await proceed.wait()
            return await original_get_halt(current)

        async def aggregate(_cluster, _candidate, _items, _proposed):
            return {"headroom": 0.9, "exceeded": False}

        store.get_halt = delayed_get_halt
        pending = asyncio.create_task(spec.reserve_decision(
            "issue_refund", {}, store=store, reservation_id="retry",
            cluster_payloads={cluster.name: 1}, aggregate_state=aggregate,
            ledger=VerbaLedger(), decision_id="retry", enable_interventions=True,
        ))
        await waiting.wait()
        await store.halt(cluster, spec.identity_key, decision_id="other", invariant_name="refund-cap",
                         terminal_state_name="Refund Blocked", authority=spec.authorities["finance-ops"],
                         reason="invariant violated")
        proceed.set()
        with pytest.raises(ClusterHalted):
            await pending
        assert calls == []

    asyncio.run(run())


@pytest.mark.parametrize("succeeds", [True, False])
def test_intervention_recording_error_still_escalates(tmp_path, succeeds):
    from vsl_core import SQLiteClusterReservationStore

    class BrokenInterventionLedger(VerbaLedger):
        def write(self, entry_type, **kwargs):
            if kwargs.get("payload", {}).get("intervention") == "cluster_retry":
                raise OSError("ledger unavailable")
            return super().write(entry_type, **kwargs)

    data, resolver = cluster_bound_example()
    data["clusters"][0]["cluster_pre_nodes"][0]["intervention"] = "refund_rules:improve_cluster"

    async def intervene(_factor):
        return succeeds

    resolver["refund_rules:improve_cluster"] = intervene
    spec = build_spec(data, resolve=resolver)
    store = SQLiteClusterReservationStore(tmp_path / "reservations.db")

    async def aggregate(_cluster, _candidate, _items, _proposed):
        return {"headroom": 0.9, "exceeded": False}

    async def run():
        with pytest.raises(OSError, match="ledger unavailable"):
            await spec.reserve_decision(
                "issue_refund", {}, store=store, reservation_id="failure",
                cluster_payloads={"support-refunds-desk": 1}, aggregate_state=aggregate,
                ledger=BrokenInterventionLedger(), decision_id="failure", enable_interventions=True,
            )
        assert len(await store.pending_escalations()) == 1
        assert await store.get("failure") is None

    asyncio.run(run())


@pytest.mark.parametrize("behavior", [
    "improves", "exhausted", "disabled", "bad-result", "intervention-fails", "intervention-error",
    "no-retry-policy", "inadmissible", "missing-state",
])
def test_cluster_intervention_is_opt_in_bounded_and_escalates_failures(tmp_path, behavior):
    from vsl_core import SQLiteClusterReservationStore

    data, resolver = cluster_bound_example()
    node = data["clusters"][0]["cluster_pre_nodes"][0]
    node["intervention"] = "refund_rules:improve_cluster"
    node["fallback"] = {"max_retries": 2, "delta_factor": 1.7}
    if behavior == "no-retry-policy":
        node["fallback"]["on_failure"] = "AUTOMATION_DENIED"
    calls = []

    async def intervene(factor):
        calls.append(factor)
        if behavior == "bad-result":
            return "invalid"
        if behavior == "intervention-error":
            raise RuntimeError("intervention unavailable")
        return behavior != "intervention-fails"

    resolver["refund_rules:improve_cluster"] = intervene
    spec = build_spec(data, resolve=resolver)
    store = SQLiteClusterReservationStore(tmp_path / "reservations.db")
    ledger = VerbaLedger()

    async def aggregate(_cluster, _candidate, _items, _proposed):
        if behavior == "missing-state":
            return None
        headroom = 2.0 if behavior == "improves" and calls else 0.9
        return {"headroom": headroom, "exceeded": behavior == "inadmissible"}

    async def run():
        decision = spec.reserve_decision(
            "issue_refund", {}, store=store, reservation_id="retry",
            cluster_payloads={"support-refunds-desk": 1}, aggregate_state=aggregate,
            ledger=ledger, decision_id="retry", enable_interventions=behavior != "disabled",
        )
        if behavior == "improves":
            assert (await decision).status == "reserved"
            assert calls == [1.7]
            assert await store.pending_escalations() == ()
        else:
            expected = (TypeError if behavior == "bad-result" else RuntimeError
                        if behavior == "intervention-error" else AutomationDeniedException)
            with pytest.raises(expected):
                await decision
            assert len(await store.pending_escalations()) == 1
            assert await store.get("retry") is None
            assert len(calls) == {"exhausted": 2, "disabled": 0, "bad-result": 1,
                                  "intervention-fails": 1, "intervention-error": 1,
                                  "no-retry-policy": 0, "inadmissible": 0, "missing-state": 0}[behavior]

    asyncio.run(run())


@pytest.mark.parametrize("mutation", [
    "unknown", "duplicate", "ambiguous", "not-member", "no-monitor", "no-detector", "no-rules",
])
def test_spec_rejects_invalid_cluster_decision_bindings(mutation):
    data, resolver = cluster_bound_example()
    dp = data["decision_points"][0]
    cluster = data["clusters"][0]
    if mutation == "unknown":
        dp["cluster_gates"] = ["unknown"]
    elif mutation == "duplicate":
        dp["cluster_gates"].append("support-refunds-desk")
    elif mutation == "ambiguous":
        data["clusters"].append(copy.deepcopy(cluster))
    elif mutation == "not-member":
        cluster["constituents"] = ["other-agent", "credit-agent"]
    elif mutation == "no-monitor":
        del cluster["cluster_pre_nodes"][0]["monitor"]
    elif mutation == "no-detector":
        del cluster["cluster_inadmissible_states"][0]["detector"]
    else:
        cluster["cluster_pre_nodes"] = []
        cluster["cluster_inadmissible_states"] = []
        cluster["invariants"] = []
    assert any(f.level == "error" and f.path.endswith("cluster_gates") for f in check_spec(data))
    with pytest.raises(SpecError):
        build_spec(data, resolve=resolver)


def test_unbound_spec_keeps_existing_duplicate_cluster_behavior():
    data = example()
    data["clusters"].append(copy.deepcopy(data["clusters"][0]))
    assert check_spec(data) == []


def test_example_runs_end_to_end():
    result = subprocess.run(
        [sys.executable, "-W", "error::FutureWarning", str(EXAMPLE_DIR / "run_refund_spec.py")],
        capture_output=True, text=True, check=True,
    )
    lines = result.stdout.splitlines()
    assert lines[0].startswith("built refund-agent-governance v0.1.0")
    assert lines[1] == "refunded $60 on A100 (BEFORE_ACTION)"
    assert lines[2] == "blocked: Invariant 'refund-cap' violated -- entering terminal state 'Refund Blocked'"
    assert lines[3].startswith("blocked: Pre-node 'refund-within-history' insufficient Gamma")
    assert result.stderr == ""


def test_spec_as_json_needs_no_yaml(tmp_path):
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(example()), encoding="utf-8")
    assert check_spec(path) == []
    assert build_spec(path, resolve=example_resolver()).specification.name == "refund-agent-governance"


# --- check_decision and the ledger ------------------------------------------


def test_check_decision_records_each_gate_then_the_action():
    spec = build_spec(EXAMPLE, resolve=example_resolver())
    ledger = VerbaLedger()
    records = asyncio.run(spec.check_decision("issue_refund", {}, ledger=ledger, decision_id="d1"))
    assert [r.payload["primitive_name"] for r in records] == ["refund-cap", "refund-within-history"]
    assert records[1].payload["gamma_threshold"] == 1.2
    spec.record_action("issue_refund", ledger=ledger, decision_id="d1")
    assert ledger.enforcement("d1") == Enforcement.BEFORE_ACTION


def test_invariant_denial_records_block_and_terminal_and_raises():
    spec = build_spec(EXAMPLE, resolve=example_resolver(**{"refund_rules:within_cap": _false}))
    ledger = VerbaLedger()
    with pytest.raises(InvariantViolation) as exc:
        asyncio.run(spec.check_decision("issue_refund", {}, ledger=ledger, decision_id="d2"))
    assert exc.value.terminal_state_name == "Refund Blocked"
    assert exc.value.invariant_name == "refund-cap"
    gate, blocked, terminal = ledger.store.all_entries()
    assert gate.payload["allowed"] is False
    assert blocked.entry_type == LedgerEntryType.PRE_NODE and blocked.caused_by == gate.entry_id
    assert terminal.entry_type == LedgerEntryType.TERMINAL and terminal.caused_by == blocked.entry_id
    assert terminal.payload["terminal_state"] == "Refund Blocked"


def test_pre_node_denial_raises_automation_denied_not_invariant_violation():
    spec = build_spec(EXAMPLE, resolve=example_resolver(**{"refund_rules:email_topic_score": _gamma_low}))
    ledger = VerbaLedger()
    with pytest.raises(AutomationDeniedException) as exc:
        asyncio.run(spec.check_decision("email_customer", {}, ledger=ledger, decision_id="d3"))
    assert not isinstance(exc.value, InvariantViolation)
    types = [e.entry_type for e in ledger.store.all_entries()]
    # email-on-topic names no Terminal State: the block is recorded, no TERMINAL.
    assert types == [LedgerEntryType.MONITOR, LedgerEntryType.MONITOR, LedgerEntryType.PRE_NODE]


def test_compile_uses_any_adapter():
    from vsl_core.conformance.reference_adapter import PlainPythonReferenceAdapter

    spec = build_spec(EXAMPLE, resolve=example_resolver(**{"refund_rules:within_cap": _false}))
    (name, cap), _ = spec.compile(PlainPythonReferenceAdapter(), "issue_refund")
    assert name == "refund-cap"
    with pytest.raises(InvariantViolation):
        asyncio.run(cap({}))


def test_compile_gate_records_each_decision_with_pure_rules():
    from vsl_core.conformance.reference_adapter import PlainPythonReferenceAdapter

    spec = build_spec(EXAMPLE, resolve=example_resolver(**{"refund_rules:email_topic_score": _gamma_low}))
    holder = {"ledger": VerbaLedger()}
    adapter = PlainPythonReferenceAdapter()
    cap = spec.compile_gate(adapter, "refund-cap", ledger=lambda: holder["ledger"],
                            decision_id=lambda c: c["id"], instance_id="run-1")
    asyncio.run(cap({"id": "d1"}))
    spec.record_action("issue_refund", ledger=holder["ledger"], decision_id="d1", instance_id="run-1")
    (gate, _action) = holder["ledger"].store.all_entries()
    assert gate.payload["primitive_name"] == "refund-cap" and gate.payload["allowed"] is True
    assert holder["ledger"].enforcement("d1") == Enforcement.BEFORE_ACTION

    # the ledger is looked up per call, and a denying Pre-Node still records its Gamma
    holder["ledger"] = second = VerbaLedger()
    topic = spec.compile_gate(adapter, "email-on-topic", ledger=lambda: holder["ledger"], decision_id="d2")
    with pytest.raises(AutomationDeniedException):
        asyncio.run(topic({}))
    (entry,) = second.store.all_entries()
    assert entry.payload["primitive_name"] == "email-on-topic" and entry.payload["gamma_threshold"] == 1.1


def test_compile_gate_without_recording_and_its_errors():
    from vsl_core.conformance.reference_adapter import PlainPythonReferenceAdapter

    spec = build_spec(EXAMPLE, resolve=example_resolver())
    adapter = PlainPythonReferenceAdapter()
    asyncio.run(spec.compile_gate(adapter, "refund-within-history")({}))
    with pytest.raises(KeyError):
        spec.compile_gate(adapter, "no-such-gate")
    with pytest.raises(ValueError, match="decision_id"):
        spec.compile_gate(adapter, "refund-cap", ledger=VerbaLedger())
    ledger = VerbaLedger()
    gates = spec.compile(adapter, "issue_refund", ledger=ledger, decision_id="d3")
    for _, gate in gates:
        asyncio.run(gate({}))
    assert [e.payload["primitive_name"] for e in ledger.store.all_entries()] == ["refund-cap", "refund-within-history"]


def test_unknown_decision_point():
    spec = build_spec(EXAMPLE, resolve=example_resolver())
    with pytest.raises(KeyError):
        spec.gates_for("delete_account")


@pytest.mark.parametrize("recording", [False, True])
def test_spec_execution_rejects_non_boolean_rule_results(recording):
    from vsl_core.conformance.reference_adapter import PlainPythonReferenceAdapter

    async def invalid_rule(_):
        return "false"

    spec = build_spec(EXAMPLE, resolve=example_resolver(**{"refund_rules:within_cap": invalid_rule}))
    ledger = VerbaLedger()
    if recording:
        gate = spec.compile_gate(PlainPythonReferenceAdapter(), "refund-cap",
                                 ledger=ledger, decision_id="d")
        call = gate({})
    else:
        call = spec.check_decision("issue_refund", {}, ledger=ledger, decision_id="d")
    with pytest.raises(TypeError, match="must return a bool"):
        asyncio.run(call)
    assert list(ledger.store.all_entries()) == []


@pytest.mark.parametrize("mutate,path", [
    (lambda d: d.update(allowed_states=[42]), "allowed_states[0]"),
    (lambda d: d["decision_points"][0].update(gated_by=[{}]), "decision_points[0].gated_by[0]"),
    (lambda d: d["authorities"][0].update(secondary_authorities=42), "authorities[0].secondary_authorities"),
    (lambda d: d["terminal_states"][0].update(authority={}), "terminal_states[0].authority"),
    (lambda d: d["clusters"][0].update(cluster_pre_nodes=[42]), "clusters[0].cluster_pre_nodes[0]"),
    (lambda d: d["pre_nodes"][0]["gamma"].update(threshold=float("nan")), "pre_nodes[0].gamma.threshold"),
])
def test_malformed_nested_specs_report_findings_instead_of_crashing(mutate, path):
    data = example()
    mutate(data)
    assert any(f.level == "error" and f.path == path for f in check_spec(data))
    with pytest.raises(SpecError):
        build_spec(data, resolve=example_resolver())


def test_default_resolver_imports_by_name(monkeypatch):
    monkeypatch.syspath_prepend(str(EXAMPLE_DIR))
    spec = build_spec(EXAMPLE)
    assert asyncio.run(spec.invariants["refund-cap"].rule({"amount": 600})) is False


def test_dict_resolver_reports_missing_function():
    resolver = example_resolver()
    del resolver["refund_rules:within_cap"]
    with pytest.raises(SpecError, match="refund_rules:within_cap"):
        build_spec(EXAMPLE, resolve=resolver)


# --- what check refuses -----------------------------------------------------


def broken(mutate):
    data = copy.deepcopy(example())
    mutate(data)
    return check_spec(data)


def assert_error(findings, text):
    errors = messages(findings, "error")
    assert text in errors, errors


def test_threshold_at_or_below_one_is_an_error():
    findings = broken(lambda d: d["pre_nodes"][1]["gamma"].__setitem__("threshold", 1.0))
    assert_error(findings, "at or below 1.0")


def test_decision_point_without_a_gate_is_an_error():
    findings = broken(lambda d: d["decision_points"][0].__setitem__("gated_by", []))
    assert_error(findings, "every decision point needs at least one")


def test_unknown_gate_is_an_error():
    findings = broken(lambda d: d["decision_points"][0]["gated_by"].append("no-such-gate"))
    assert_error(findings, "'no-such-gate' is not a name in invariants or pre_nodes")


def test_contraindicated_operator_is_an_error():
    def mutate(d):
        d["drift_prevention"][0]["drift_class"] = "DC-I10"
        d["drift_prevention"][0]["stabilisation_operator"] = "SO-1"

    assert_error(broken(mutate), "SO-1 is contraindicated on DC-I10")


def test_enforce_as_must_match_the_gate_kind():
    findings = broken(lambda d: d["drift_prevention"][0].__setitem__("enforce_as", "pre_node"))
    assert_error(findings, "says pre_node but 'refund-cap' is an Invariant")


def test_unknown_drift_class_and_operator_are_errors():
    def mutate(d):
        d["drift_prevention"][0]["drift_class"] = "DC-X9"
        d["drift_prevention"][0]["stabilisation_operator"] = "SO-42"

    findings = broken(mutate)
    assert_error(findings, "'DC-X9' is not a drift class")
    assert_error(findings, "'SO-42' is not a stabilisation operator")


def test_cross_references_to_authorities_and_terminal_states():
    def mutate(d):
        d["specification"]["approved_by"] = "nobody"
        d["invariants"][0]["on_violation"] = "Nowhere"
        d["terminal_states"][0]["authority"] = "nobody"

    findings = broken(mutate)
    assert_error(findings, "'nobody' is not an id in authorities")
    assert_error(findings, "'Nowhere' is not a name in terminal_states")


def test_bad_function_name_is_an_error():
    findings = broken(lambda d: d["invariants"][0].__setitem__("rule", "within_cap()"))
    assert_error(findings, "is not package.module:function")


def test_duplicate_gate_names_are_errors():
    findings = broken(lambda d: d["pre_nodes"][0].__setitem__("name", "refund-cap"))
    assert_error(findings, "both an Invariant and a Pre-Node")


def test_wrong_format_version_is_an_error():
    assert_error(broken(lambda d: d.__setitem__("spec_format", "vsl-governance/0")), "must be 'vsl-governance/1'")


def test_high_stakes_below_1_2_is_a_warning_not_an_error():
    findings = broken(lambda d: d["pre_nodes"][0]["gamma"].__setitem__("threshold", 1.1))
    assert levels(findings) == ["warning"]
    assert "high-stakes" in findings[0].message


def test_pass_fail_encoding_and_huge_threshold_warn():
    def mutate(d):
        d["pre_nodes"][1]["gamma"]["encoding"] = "pass_fail"
        d["pre_nodes"][1]["gamma"]["threshold"] = 10

    findings = broken(mutate)
    assert set(levels(findings)) == {"warning"}
    assert "Invariant" in messages(findings)


def test_tier_d_drift_class_warns():
    def mutate(d):
        d["drift_prevention"][0]["drift_class"] = "DC-A1"
        d["drift_prevention"][0]["stabilisation_operator"] = "SO-9"

    findings = broken(mutate)
    assert levels(findings) == ["warning"] and "Tier D" in findings[0].message


def test_open_questions_and_todos_block_building():
    data = example()
    data["open_questions"] = ["Who owns the refund cap after the reorg?"]
    data["agent"]["in_scope"].append("TODO: confirm with Legal")
    findings = check_spec(data)
    assert levels(findings) == ["todo", "todo"]
    with pytest.raises(SpecError):
        build_spec(data, resolve=example_resolver())


def test_errors_sort_before_todos_before_warnings():
    def mutate(d):
        d["specification"]["owner"] = "TODO: someone"
        d["pre_nodes"][0]["gamma"]["threshold"] = 1.1  # warning
        d["decision_points"][1]["gated_by"] = []  # error

    assert levels(broken(mutate))[:1] == ["error"]
    lv = levels(broken(mutate))
    assert lv == sorted(lv, key=["error", "todo", "warning"].index)


# --- schema -----------------------------------------------------------------


def test_schema_offers_exactly_the_catalog_codes():
    s = schema()
    dp = s["properties"]["drift_prevention"]["items"]["properties"]
    assert [o["const"] for o in dp["drift_class"]["oneOf"]] == list(load_drift_classes())
    assert [o["const"] for o in dp["stabilisation_operator"]["oneOf"]] == list(load_stabilisation_operators())
    kinds = s["properties"]["decision_points"]["items"]["properties"]["kind"]["oneOf"]
    assert [k["const"] for k in kinds] == list(DECISION_POINT_KINDS)


def test_published_schema_matches_the_package():
    published = json.loads(PUBLISHED_SCHEMA.read_text(encoding="utf-8"))
    assert published == schema(), "regenerate: python -m vsl_core.spec schema > docs/governance-spec/vsl-governance.schema.json"


def test_example_and_template_validate_against_the_schema():
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.validate(example(), schema())
    jsonschema.validate(yaml.safe_load(template_text()), schema())


# --- explanations and docs --------------------------------------------------


@pytest.mark.parametrize("topic", sorted(CONSTRUCTS))
def test_every_construct_explains_and_is_in_the_guide(topic):
    text = explain(topic)
    assert CONSTRUCTS[topic]["title"] in text and "In vsl_core:" in text
    assert CONSTRUCTS[topic]["title"].lower() in GUIDE.read_text(encoding="utf-8").lower()


def test_explain_catalog_codes_and_aliases():
    assert explain("dc-e1").startswith("DC-E1 Threshold Assault")
    assert explain("SO-8b").startswith("SO-8b Inversion Recapture")
    assert explain("pre-nodes").startswith("Pre-Node")
    assert "Tier D" in explain("DC-A1")
    with pytest.raises(KeyError):
        explain("blockchain")


def test_guide_lists_every_drift_class_and_operator():
    guide = GUIDE.read_text(encoding="utf-8")
    for code in list(load_drift_classes()) + list(load_stabilisation_operators()):
        assert f"| {code} |" in guide, code


def test_skill_has_frontmatter_and_points_at_check():
    text = skill_text()
    assert text.startswith("---\nname: vsl-governance-spec\ndescription: ")
    assert "python -m vsl_core.spec check" in text


# --- CLI --------------------------------------------------------------------


def test_cli_new_check_explain_skill(tmp_path, capsys):
    assert cli(["new", str(tmp_path)]) == 0
    assert (tmp_path / "vsl-governance.yaml").read_text(encoding="utf-8") == template_text()
    assert json.loads((tmp_path / "vsl-governance.schema.json").read_text(encoding="utf-8")) == schema()
    assert cli(["new", str(tmp_path)]) == 0  # existing files are left alone
    assert "left as is" in capsys.readouterr().err
    assert cli(["check", str(tmp_path / "vsl-governance.yaml")]) == 1
    assert cli(["check", str(EXAMPLE)]) == 0
    assert "build_spec() will accept it" in capsys.readouterr().out
    assert cli(["explain", "invariant"]) == 0
    assert cli(["explain", "nothing"]) == 2
    assert cli(["skill", str(tmp_path / "skills")]) == 0
    assert (tmp_path / "skills" / "SKILL.md").read_text(encoding="utf-8") == skill_text()

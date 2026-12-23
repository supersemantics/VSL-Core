import asyncio

import pytest

from vsl_core.cluster import Cluster, ClusterInadmissibleState, ClusterPreNode
from vsl_core.constructs import Invariant
from vsl_core.identity import ClusterKey, IdentityKey
from vsl_core.metrics import GammaEstimate


def test_cluster_construction_with_matching_key():
    a = IdentityKey.generate()
    b = IdentityKey.generate()
    key = ClusterKey.from_constituents((a, b))
    cluster = Cluster(name="trading_system_network", cluster_key=key, constituents=(a, b))
    assert cluster.constituents == (a, b)


def test_cluster_rejects_constituent_not_covered_by_cluster_key():
    a = IdentityKey.generate()
    b = IdentityKey.generate()
    c = IdentityKey.generate()
    key = ClusterKey.from_constituents((a, b))  # does not cover c
    with pytest.raises(ValueError):
        Cluster(name="bad_cluster", cluster_key=key, constituents=(a, b, c))


def test_cluster_rejects_key_covering_extra_constituent():
    a, b, c = (IdentityKey(name) for name in ("a", "b", "c"))
    with pytest.raises(ValueError, match="match exactly"):
        Cluster(name="bad", cluster_key=ClusterKey.from_constituents((a, b, c)), constituents=(a, b))


def test_cluster_accepts_same_members_in_different_order():
    a, b = IdentityKey("a"), IdentityKey("b")
    cluster = Cluster(name="net", cluster_key=ClusterKey.from_constituents((b, a)), constituents=(a, b))
    assert cluster.constituents == (a, b)


def test_cluster_requires_at_least_two_unique_constituents():
    a, b = IdentityKey("a"), IdentityKey("b")
    key = ClusterKey.from_constituents((a, b))
    with pytest.raises(ValueError, match="at least two"):
        Cluster(name="single", cluster_key=ClusterKey.from_constituents((a,)), constituents=(a,))
    with pytest.raises(ValueError, match="unique"):
        Cluster(name="duplicate", cluster_key=key, constituents=(a, a))


def test_add_constituent_returns_new_cluster_with_recomputed_key():
    a = IdentityKey.generate()
    b = IdentityKey.generate()
    c = IdentityKey.generate()
    key_ab = ClusterKey.from_constituents((a, b))
    cluster = Cluster(name="net", cluster_key=key_ab, constituents=(a, b))

    expanded = cluster.add_constituent(c)

    assert expanded is not cluster
    assert c in expanded.constituents
    assert expanded.cluster_key.value != cluster.cluster_key.value
    # original untouched
    assert c not in cluster.constituents


def test_membership_changes_are_immutable_revision_snapshots():
    a, b, c = (IdentityKey(name) for name in ("a", "b", "c"))
    original = Cluster(name="net", cluster_key=ClusterKey.from_constituents((a, b)), constituents=(a, b))
    expanded = original.add_constituent(c)
    restored = expanded.remove_constituent(c)
    assert (original.membership_revision, original.predecessor_cluster_key) == (1, None)
    assert (expanded.membership_revision, expanded.predecessor_cluster_key) == (2, original.cluster_key.value)
    assert (restored.membership_revision, restored.predecessor_cluster_key) == (3, expanded.cluster_key.value)
    assert restored.cluster_key.value == original.cluster_key.value
    assert original.constituents == (a, b)


def test_membership_operations_reject_duplicates_unknowns_and_too_few_members():
    a, b, c = (IdentityKey(name) for name in ("a", "b", "c"))
    cluster = Cluster(name="net", cluster_key=ClusterKey.from_constituents((a, b)), constituents=(a, b))
    cluster.require_constituent(a)
    with pytest.raises(ValueError, match="not a constituent"):
        cluster.require_constituent(c)
    with pytest.raises(TypeError, match="IdentityKey"):
        cluster.require_constituent("a")
    with pytest.raises(ValueError, match="unique"):
        cluster.add_constituent(a)
    with pytest.raises(ValueError, match="not a constituent"):
        cluster.remove_constituent(c)
    with pytest.raises(ValueError, match="at least two"):
        cluster.remove_constituent(a)


@pytest.mark.parametrize("revision,predecessor", [(0, None), (True, None), (1, "old"), (2, None), (2, " ")])
def test_cluster_rejects_invalid_revision_metadata(revision, predecessor):
    members = (IdentityKey("a"), IdentityKey("b"))
    with pytest.raises(ValueError):
        Cluster(name="net", cluster_key=ClusterKey.from_constituents(members), constituents=members,
                membership_revision=revision, predecessor_cluster_key=predecessor)


def test_cluster_rejects_same_key_as_predecessor():
    members = (IdentityKey("a"), IdentityKey("b"))
    key = ClusterKey.from_constituents(members)
    with pytest.raises(ValueError, match="must change"):
        Cluster(name="net", cluster_key=key, constituents=members,
                membership_revision=2, predecessor_cluster_key=key.value)


def test_cluster_inadmissible_state_carries_note_as_first_class_field():
    state = ClusterInadmissibleState(
        name="cascade_failure",
        description="Combined tendency toward cascade",
        signature="aggregate_order_flow_KL > cluster_threshold",
        note="Individual system Gamma > 1 is insufficient. Cluster-level governance is required.",
    )
    assert "insufficient" in state.note


def test_cluster_pre_node_construction():
    pre_node = ClusterPreNode(
        name="cascade_circuit_breaker",
        trigger_description="cluster_gamma < 1.2 OR high_frequency_withdrawal_detected",
        authority="market_surveillance_governance_authority",
    )
    assert pre_node.fallback.max_retries == 3


def _cluster(*, nodes=(), invariants=(), states=()):
    members = (IdentityKey("refund"), IdentityKey("credit"))
    return Cluster(name="desk", cluster_key=ClusterKey.from_constituents(members), constituents=members,
                   cluster_pre_nodes=nodes, invariants=invariants, cluster_inadmissible_states=states)


def test_evaluate_all_cluster_rules_on_the_same_aggregate_state():
    seen = []

    async def monitor(state):
        seen.append(("monitor", state))
        return GammaEstimate(gamma_hat=state["headroom"])

    async def invariant(state):
        seen.append(("invariant", state))
        return state["valid"]

    async def detector(state):
        seen.append(("detector", state))
        return state["exceeded"]

    node = ClusterPreNode("budget", "aggregate headroom", "finance", monitor=monitor, gamma_threshold=1.2)
    rule = Invariant("valid", "aggregate validity", invariant)
    state = ClusterInadmissibleState("exceeded", "over budget", "total > limit", detector=detector)
    cluster = _cluster(nodes=(node,), invariants=(rule,), states=(state,))
    snapshot = {"headroom": 1.2, "valid": False, "exceeded": True}
    report = asyncio.run(cluster.evaluate(snapshot))

    assert [name for name, _ in seen] == ["monitor", "invariant", "detector"]
    assert all(value is snapshot for _, value in seen)
    assert (report.cluster_key, report.membership_revision) == (cluster.cluster_key.value, 1)
    assert (report.pre_nodes[0].estimate.gamma_hat, report.pre_nodes[0].gamma_threshold) == (1.2, 1.2)
    assert not report.pre_nodes[0].satisfied
    assert not report.invariants[0].holds
    assert report.inadmissible_states[0].detected
    assert not report.passes


@pytest.mark.parametrize("headroom,valid,exceeded,passes", [
    (1.21, True, False, True),
    (1.2, True, False, False),
    (2.0, False, False, False),
    (2.0, True, True, False),
])
def test_cluster_evaluation_combines_results(headroom, valid, exceeded, passes):
    async def monitor(state):
        return GammaEstimate(gamma_hat=state["headroom"])

    async def rule(state):
        return state["valid"]

    async def detector(state):
        return state["exceeded"]

    cluster = _cluster(
        nodes=(ClusterPreNode("budget", "headroom", "finance", monitor=monitor, gamma_threshold=1.2),),
        invariants=(Invariant("valid", "valid", rule),),
        states=(ClusterInadmissibleState("exceeded", "over", "total > limit", detector=detector),),
    )
    report = asyncio.run(cluster.evaluate({"headroom": headroom, "valid": valid, "exceeded": exceeded}))
    assert report.passes is passes


def test_cluster_detects_combined_payout_even_when_individual_limit_holds():
    async def monitor(state):
        total = state["refunds"] + state["credits"] + state["proposed"]
        return GammaEstimate(gamma_hat=state["budget"] / total)

    async def individual_limit(state):
        return state["proposed"] <= 10

    async def detector(state):
        return state["refunds"] + state["credits"] + state["proposed"] > state["budget"]

    cluster = _cluster(
        nodes=(ClusterPreNode("budget", "aggregate payout", "finance", monitor=monitor),),
        invariants=(Invariant("individual-cap", "individual cap", individual_limit),),
        states=(ClusterInadmissibleState("over-budget", "exceeds budget", "total > budget", detector=detector),),
    )
    report = asyncio.run(cluster.evaluate({"refunds": 75, "credits": 20, "proposed": 10, "budget": 100}))
    assert report.invariants[0].holds
    assert not report.pre_nodes[0].satisfied
    assert report.inadmissible_states[0].detected
    assert not report.passes


def test_evaluation_rejects_missing_rules_before_running_any_monitor():
    calls = []

    async def monitor(_):
        calls.append(True)
        return GammaEstimate(gamma_hat=2)

    node = ClusterPreNode("budget", "headroom", "finance", monitor=monitor)
    state = ClusterInadmissibleState("exceeded", "over", "total > limit")
    with pytest.raises(ValueError, match="no executable detector"):
        asyncio.run(_cluster(nodes=(node,), states=(state,)).evaluate({}))
    assert not calls
    with pytest.raises(ValueError, match="no executable monitor"):
        asyncio.run(_cluster(nodes=(ClusterPreNode("missing", "headroom", "finance"),)).evaluate({}))
    with pytest.raises(ValueError, match="no rules"):
        asyncio.run(_cluster().evaluate({}))


@pytest.mark.parametrize("bad_kind", ["monitor", "invariant", "detector"])
def test_evaluation_rejects_invalid_callable_results(bad_kind):
    async def invalid(_):
        return "false"

    if bad_kind == "monitor":
        cluster = _cluster(nodes=(ClusterPreNode("bad", "bad", "finance", monitor=invalid),))
    elif bad_kind == "invariant":
        cluster = _cluster(invariants=(Invariant("bad", "bad", invalid),))
    else:
        cluster = _cluster(states=(ClusterInadmissibleState("bad", "bad", "bad", detector=invalid),))
    with pytest.raises(TypeError):
        asyncio.run(cluster.evaluate({}))


def test_evaluation_propagates_monitor_failures():
    async def monitor(_):
        raise RuntimeError("aggregate store unavailable")

    cluster = _cluster(nodes=(ClusterPreNode("budget", "headroom", "finance", monitor=monitor),))
    with pytest.raises(RuntimeError, match="aggregate store unavailable"):
        asyncio.run(cluster.evaluate({}))

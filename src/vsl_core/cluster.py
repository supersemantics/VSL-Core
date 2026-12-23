"""Layer 0/2 Cluster construct: a higher-order identity formed by
coordination of multiple Nodes, generating governance requirements absent
at the Node level.

Canonical failure mode (Flash Crash, 2010): individual Gamma > 1, Cluster
Gamma = 0.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Awaitable, Callable

from .constructs import DriftMonitor, Fallback, FormationLayerIntervention, Invariant, _invariant_result
from .identity import ClusterKey, IdentityKey
from .metrics import GammaEstimate, ROBUST_GAMMA_DEFAULT_THRESHOLD, _validate_gamma_threshold


@dataclass(frozen=True)
class ClusterInadmissibleState:
    """A Cluster-level Inadmissible State.

    `note` is a first-class field, not a comment: the spec's own Cluster
    example carries a warning sentence ("Individual system Gamma > 1 is
    insufficient. Cluster-level governance is required.") that is the
    single most important sentence in the whole construct and should be
    programmatically retrievable by anything built on top of this package.
    """

    name: str
    description: str
    signature: str
    note: str = ""
    detector: Callable[[Any], Awaitable[bool]] | None = None

    def __post_init__(self) -> None:
        if self.detector is not None and not callable(self.detector):
            raise TypeError("Cluster inadmissible-state detector must be callable.")


@dataclass(frozen=True)
class ClusterPreNode:
    """A Cluster-level Pre-Node for aggregate/cross-constituent signals."""

    name: str
    trigger_description: str
    authority: str
    intervention: FormationLayerIntervention | None = None
    fallback: Fallback = field(default_factory=Fallback)
    monitor: DriftMonitor | None = None
    gamma_threshold: float = ROBUST_GAMMA_DEFAULT_THRESHOLD

    def __post_init__(self) -> None:
        if self.monitor is not None and not callable(self.monitor):
            raise TypeError("Cluster Pre-Node monitor must be callable.")
        _validate_gamma_threshold(self.gamma_threshold)


@dataclass(frozen=True)
class ClusterPreNodeResult:
    name: str
    estimate: GammaEstimate
    gamma_threshold: float
    satisfied: bool


@dataclass(frozen=True)
class ClusterInvariantResult:
    name: str
    holds: bool


@dataclass(frozen=True)
class ClusterStateResult:
    name: str
    detected: bool


@dataclass(frozen=True)
class ClusterEvaluation:
    """Results for one caller-supplied aggregate state, not an authorization."""

    cluster_key: str
    membership_revision: int
    pre_nodes: tuple[ClusterPreNodeResult, ...]
    invariants: tuple[ClusterInvariantResult, ...]
    inadmissible_states: tuple[ClusterStateResult, ...]

    @property
    def passes(self) -> bool:
        return (all(result.satisfied for result in self.pre_nodes)
                and all(result.holds for result in self.invariants)
                and not any(result.detected for result in self.inadmissible_states))


@dataclass(frozen=True)
class Cluster:
    """A higher-order identity formed by coordination of multiple Nodes.

    Membership changes return a new snapshot with an incremented revision
    and the previous membership key. History and authentication are the
    caller's responsibility.
    """

    name: str
    cluster_key: ClusterKey
    constituents: tuple[IdentityKey, ...]
    cluster_inadmissible_states: tuple[ClusterInadmissibleState, ...] = ()
    cluster_pre_nodes: tuple[ClusterPreNode, ...] = ()
    invariants: tuple[Invariant, ...] = ()
    membership_revision: int = 1
    predecessor_cluster_key: str | None = None

    def __post_init__(self) -> None:
        members = tuple(self.constituents)
        object.__setattr__(self, "constituents", members)
        if not isinstance(self.cluster_key, ClusterKey):
            raise TypeError("cluster_key must be a ClusterKey.")
        expected = ClusterKey.from_constituents(members)
        if len(members) < 2:
            raise ValueError("A Cluster needs at least two constituents.")
        if (self.cluster_key.value != expected.value
                or set(self.cluster_key.constituent_keys) != set(members)):
            raise ValueError(
                f"Cluster {self.name!r} cluster_key must match exactly its declared constituents."
            )
        if type(self.membership_revision) is not int or self.membership_revision < 1:
            raise ValueError("membership_revision must be a positive integer.")
        if self.membership_revision == 1:
            if self.predecessor_cluster_key is not None:
                raise ValueError("The first membership revision cannot have a predecessor.")
        elif not isinstance(self.predecessor_cluster_key, str) or not self.predecessor_cluster_key.strip():
            raise ValueError("A later membership revision needs a predecessor_cluster_key.")
        elif self.predecessor_cluster_key == self.cluster_key.value:
            raise ValueError("A membership revision must change the cluster key.")

    def add_constituent(self, identity_key: IdentityKey) -> "Cluster":
        """Return a new membership revision with the constituent added."""
        return self._with_constituents(self.constituents + (identity_key,))

    def remove_constituent(self, identity_key: IdentityKey) -> "Cluster":
        """Return a new membership revision with the constituent removed."""
        self.require_constituent(identity_key)
        return self._with_constituents(tuple(c for c in self.constituents if c != identity_key))

    def require_constituent(self, identity_key: IdentityKey) -> None:
        """Reject a non-member; the caller must authenticate the identity."""
        if not isinstance(identity_key, IdentityKey):
            raise TypeError("identity_key must be an IdentityKey.")
        if identity_key not in self.constituents:
            raise ValueError(f"Identity {identity_key.value!r} is not a constituent of cluster {self.name!r}.")

    async def evaluate(
        self, aggregate_state: Any, *,
        _on_invariant_violation: Callable[[Invariant], Awaitable[None]] | None = None,
    ) -> ClusterEvaluation:
        """Evaluate every declared rule against caller-supplied aggregate state.

        This does not fetch or reserve shared state, authenticate an agent,
        record decisions, or prevent an action. The caller must provide a
        coherent snapshot and handle errors and outcomes before acting.
        """
        if not (self.cluster_pre_nodes or self.invariants or self.cluster_inadmissible_states):
            raise ValueError(f"Cluster {self.name!r} has no rules to evaluate.")
        monitors: list[tuple[ClusterPreNode, DriftMonitor]] = []
        for node in self.cluster_pre_nodes:
            if node.monitor is None:
                raise ValueError(f"Cluster Pre-Node {node.name!r} has no executable monitor.")
            monitors.append((node, node.monitor))
        detectors: list[tuple[ClusterInadmissibleState, Callable[[Any], Awaitable[bool]]]] = []
        for state in self.cluster_inadmissible_states:
            if state.detector is None:
                raise ValueError(f"Cluster inadmissible state {state.name!r} has no executable detector.")
            detectors.append((state, state.detector))

        pre_nodes = []
        for node, monitor in monitors:
            estimate = await monitor(aggregate_state)
            if not isinstance(estimate, GammaEstimate):
                raise TypeError(f"Cluster Pre-Node {node.name!r} monitor must return a GammaEstimate.")
            pre_nodes.append(ClusterPreNodeResult(
                node.name, estimate, node.gamma_threshold, estimate.sufficient(node.gamma_threshold)
            ))
        invariants = []
        for inv in self.invariants:
            holds = _invariant_result(await inv.rule(aggregate_state), inv.name)
            if not holds and _on_invariant_violation is not None:
                await _on_invariant_violation(inv)
            invariants.append(ClusterInvariantResult(inv.name, holds))
        states = []
        for state, detector in detectors:
            detected = await detector(aggregate_state)
            if not isinstance(detected, bool):
                raise TypeError(f"Cluster inadmissible state {state.name!r} detector must return a bool.")
            states.append(ClusterStateResult(state.name, detected))
        return ClusterEvaluation(
            cluster_key=self.cluster_key.value,
            membership_revision=self.membership_revision,
            pre_nodes=tuple(pre_nodes),
            invariants=tuple(invariants),
            inadmissible_states=tuple(states),
        )

    def _with_constituents(self, constituents: tuple[IdentityKey, ...]) -> "Cluster":
        return replace(
            self,
            cluster_key=ClusterKey.from_constituents(constituents),
            constituents=constituents,
            membership_revision=self.membership_revision + 1,
            predecessor_cluster_key=self.cluster_key.value,
        )

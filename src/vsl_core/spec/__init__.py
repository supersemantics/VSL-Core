"""Governance specs: a fill-in template for the people who decide what an
agent may do, and the code that turns a filled one into vsl_core objects.

A product manager, business analyst or developer fills one file,
`vsl-governance.yaml` (or `.json`), describing an agent's risky actions, the
rules that guard them, its thresholds and who is accountable. Three ways in:

* in an IDE: `python -m vsl_core.spec new` writes the template and its JSON
  Schema side by side, so the editor offers completion and shows the
  explanation of every field on hover;
* with an AI assistant: the same template plus `SKILL.md`, which tells the
  assistant how to interview the person and fill it;
* by hand, reading `docs/governance-spec/GUIDE.md`.

Then:

* `check_spec(data)` lists what is missing, inconsistent or unsafe, in plain
  language, with the path of each problem (`python -m vsl_core.spec check`);
* `build_spec(data)` resolves the rule and monitor functions the developer
  named and returns real `Invariant`, `PreNode`, `TerminalState`,
  `GovernanceAuthority`, `Cluster` and `Specification` objects, plus which
  gates guard which action;
* `BuiltSpec.check_decision(...)` runs a decision point's gates before the
  action and records them; `record_action(...)` records the action.

The spec never contains code. Rules and monitors are named as
`package.module:function` and written in Python by a developer; the spec
holds what they must do, in plain language, so the person who owns the rule
and the person who codes it read the same sentence.

YAML needs PyYAML (`pip install "super-semantics-vsl[spec]"`); JSON specs
need nothing beyond the standard library.
"""

from __future__ import annotations

import importlib
import json
import math
import re
from dataclasses import dataclass, field, replace
from importlib import resources
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping

from ..catalog.loader import load_drift_classes, load_stabilisation_operators
from ..cluster import Cluster, ClusterEvaluation, ClusterInadmissibleState, ClusterPreNode
from ..cluster_reservations import ClusterReservation, ClusterReservationItem, SQLiteClusterReservationStore
from ..constructs import (
    AllowedState,
    Fallback,
    InadmissibleState,
    Invariant,
    PreNode,
    TerminalState,
    _invariant_result,
)
from ..exceptions import (
    AutomationDeniedException, ClusterGateDenied, ClusterHalted, ClusterInvariantViolation, InvariantViolation,
    VSLError,
)
from ..governance import GovernanceAuthority, Specification
from ..identity import ClusterKey, IdentityKey
from ..ledger import LedgerEntry, LedgerEntryType, VerbaLedger
from ..metrics import ROBUST_GAMMA_DEFAULT_THRESHOLD, ROBUST_GAMMA_HIGH_STAKES_THRESHOLD

__all__ = [
    "SPEC_FORMAT",
    "CONSTRUCTS",
    "DECISION_POINT_KINDS",
    "Finding",
    "SpecError",
    "BuiltSpec",
    "load_spec",
    "check_spec",
    "build_spec",
    "explain",
    "template_text",
    "skill_text",
    "schema",
    "generate",
    "GeneratedFile",
    "spec_sha256",
    "pack_names",
    "pack_files",
]

SPEC_FORMAT = "vsl-governance/1"

# ---------------------------------------------------------------------------
# What each construct is, in plain language, and where it lands in vsl_core.
# One source for the JSON Schema's hover text, `python -m vsl_core.spec
# explain`, and the tests that keep GUIDE.md complete.
# ---------------------------------------------------------------------------

CONSTRUCTS: dict[str, dict[str, str]] = {
    "specification": {
        "title": "Specification",
        "what": "The governance spec as a whole: a name, a version, and the authority that approved it. "
        "A new version is a new spec; it is not activated until it has been checked against an "
        "authoritative record (Proofing) and bound to an escalation path (Binding).",
        "vsl_core": "vsl_core.governance.Specification(name, version, approved_by, pre_nodes, invariants, "
        "terminal_states); .with_binding(Binding(Proofing(verified=True, verified_against=...), "
        "escalation_path)) then .activate().",
        "when": "Always. One spec per agent (or per cluster of agents that are governed together).",
    },
    "agent": {
        "title": "Agent",
        "what": "Which agent this spec governs, what it is for, and what it must never do. The identity "
        "key is the name every ledger record carries, so it must be stable across deployments.",
        "vsl_core": "vsl_core.identity.IdentityKey(value); each run is an Instance.new(identity_key).",
        "when": "Always.",
    },
    "authority": {
        "title": "Governance Authority",
        "what": "A named role or body that approves the spec, exceptions and every way out of a Terminal "
        "State. Name a contact, backups and how fast they must answer.",
        "vsl_core": "vsl_core.governance.GovernanceAuthority(name, escalation_contact, "
        "secondary_authorities, response_time_sla_seconds).",
        "when": "At least one. Every Terminal State needs an authority that can release it.",
    },
    "decision_point": {
        "title": "Decision point",
        "what": "A place where the agent is about to do something that matters: a side effect on another "
        "system, something irreversible, acting on untrusted input, stepping outside its declared "
        "scope, or handing work to another agent. Each one must be guarded by at least one gate "
        "(an Invariant or a Pre-Node) that runs immediately before the action.",
        "vsl_core": "Not a class: it is where you call the compiled gates (adapter.compile_invariant / "
        "compile_pre_node) and then VerbaLedger.write_gate_decision(...) and write_action(...) under "
        "one decision_id.",
        "when": "List every risky action first; everything else in the spec hangs off these.",
    },
    "allowed_state": {
        "title": "Allowed State",
        "what": "A state the agent may be in: what is true, how you would measure it, and the conditions "
        "that keep it valid.",
        "vsl_core": "vsl_core.constructs.AllowedState(name, description, measurement, validity_conditions).",
        "when": "Optional, but it makes the boundary two-sided: what a gate permits, not only what it blocks.",
    },
    "inadmissible_state": {
        "title": "Inadmissible State",
        "what": "A state that must not occur, with the observable signature that tells you it has. "
        "Usually an instance of one of the catalog's drift classes.",
        "vsl_core": "vsl_core.constructs.InadmissibleState(name, description, signature, energy_gap_proxy).",
        "when": "For every outcome the business would call an incident.",
    },
    "terminal_state": {
        "title": "Terminal State",
        "what": "A state from which the agent may not continue on its own. Only a named human, acting "
        "for a Governance Authority and giving evidence, can release it. There is no timeout and "
        "no default approval.",
        "vsl_core": "vsl_core.constructs.TerminalState(name, description, entry_conditions, "
        "requires_human_authorised_transition). Release with governance.request_re_enablement().",
        "when": "Where an Invariant is violated, or where a Pre-Node has run out of retries on something "
        "that needs a person.",
    },
    "invariant": {
        "title": "Invariant",
        "what": "A rule that must never be broken, checked as yes or no before the action. If it fails, "
        "the action does not happen and there is no retry: the agent goes straight to the Terminal "
        "State named in on_violation. Use it for hard limits, irreversible actions, scope and "
        "permission boundaries, and anything a regulator would call a 'never'.",
        "vsl_core": "vsl_core.constructs.Invariant(name, description, rule, scope, cannot_be_bypassed, "
        "on_violation). The rule is async (candidate_input) -> bool. A violation raises "
        "InvariantViolation with terminal_state_name set.",
        "when": "The answer is yes or no, and 'no' must always stop the action.",
    },
    "pre_node": {
        "title": "Pre-Node",
        "what": "A graded check before an action: a monitor scores how safe the next step is (Gamma) and "
        "the action proceeds only if the score beats the threshold. If it does not, the Fallback "
        "decides what happens: retry with a wider safety margin, and after max_retries deny the "
        "action. Use it where 'how much' or 'how sure' matters: amounts against limits, rates, "
        "similarity to a reference, a judge's score.",
        "vsl_core": "vsl_core.constructs.PreNode(name, description, monitor, gamma_threshold, intervention, "
        "fallback). The monitor is async (candidate_input) -> GammaEstimate; the gate passes only when "
        "gamma_hat > max(threshold, 1 + delta_estimation_error). A denial raises "
        "AutomationDeniedException.",
        "when": "The answer is a degree, a margin can absorb error, and a retry or an intervention can help.",
    },
    "gamma": {
        "title": "Gamma (gate score)",
        "what": "The number a Pre-Node's monitor returns. Build it as a ratio where 1.0 means break-even "
        "(a policy limit divided by the requested amount, a judge's score divided by its pass mark). "
        "Return 0.0 when input is missing so the gate fails closed. Never pass a raw 0-1 confidence: "
        "it can never beat 1.1.",
        "vsl_core": "vsl_core.metrics.GammaEstimate(gamma_hat, delta_estimation_error, energy_gap_estimate).",
        "when": "Every Pre-Node.",
    },
    "fallback": {
        "title": "Fallback",
        "what": "What a Pre-Node does when its check fails: on_failure (INCREASE_DELTA widens the safety "
        "margin by delta_factor and tries again), up to max_retries, then on_max_retries "
        "(AUTOMATION_DENIED: the action does not happen).",
        "vsl_core": "vsl_core.constructs.Fallback(on_failure, delta_factor, max_retries, on_max_retries). "
        "Declared on the Pre-Node; the adapter that compiles the gate runs the retries.",
        "when": "Every Pre-Node has one; the defaults are INCREASE_DELTA, 1.5, 3, AUTOMATION_DENIED.",
    },
    "intervention": {
        "title": "Formation-layer intervention",
        "what": "An optional action a Pre-Node can take to steer the agent back before retrying, such as "
        "re-anchoring it to its instructions or narrowing its tools.",
        "vsl_core": "vsl_core.constructs.FormationLayerIntervention: async (delta_factor) -> bool.",
        "when": "When a retry without changing anything would only fail again.",
    },
    "drift_prevention": {
        "title": "Drift prevention rule",
        "what": "One way this agent could go wrong, named against the drift catalog (DC-...), and the gate "
        "that prevents it. A drift prevention rule is enforced either as an Invariant (when the "
        "drift shows up as a yes/no breach) or as a Pre-Node (when it shows up as a degree you can "
        "score). The stabilisation operator (SO-...) names the kind of correction the gate applies.",
        "vsl_core": "Catalog: vsl_core.catalog.loader.get_drift_class(code), "
        "get_stabilisation_operator(code). Enforcement: the Invariant or PreNode named in enforced_by.",
        "when": "For every risk the business has named; the catalog helps find the ones it has not.",
    },
    "threshold": {
        "title": "Threshold",
        "what": "A named number the gates compare against: a Gamma bar (1.1 by default, 1.2 for payments, "
        "medical and legal actions, never 1.0 or less), a business limit (a refund cap), a rate, a "
        "KL divergence (0.15 nats by default) or a Jacobian red flag (0.05).",
        "vsl_core": "vsl_core.metrics.Threshold(name, value, unit); ROBUST_GAMMA_DEFAULT_THRESHOLD, "
        "ROBUST_GAMMA_HIGH_STAKES_THRESHOLD, KL_MONITORING_THRESHOLD, JACOBIAN_RED_FLAG_THRESHOLD.",
        "when": "For every number a rule or monitor uses, so the number is owned and versioned with the spec.",
    },
    "handover": {
        "title": "Handover",
        "what": "This agent passing part of a decision to another agent. The receiver must run its own gate "
        "before it acts; the handover is recorded before the receiver acts.",
        "vsl_core": "VerbaLedger.write_handover(identity_key, to_identity_key, decision_id, reason).",
        "when": "Whenever another agent acts on this agent's output.",
    },
    "cluster": {
        "title": "Cluster",
        "what": "Several agents governed together, because together they can do what none can alone. A "
        "cluster can explicitly evaluate aggregate Pre-Nodes, Invariants and Inadmissible States.",
        "vsl_core": "vsl_core.cluster.Cluster(name, cluster_key=ClusterKey.from_constituents(...), "
        "constituents, cluster_inadmissible_states, cluster_pre_nodes, invariants).",
        "when": "Every agent passes its own gates but the group can still breach a limit.",
    },
    "ledger": {
        "title": "Ledger plan",
        "what": "Where the decisions are recorded and what is recorded. vsl-core does not write the ledger "
        "for you: the code at each decision point writes one gate record per gate and one action "
        "record when the action runs, so enforcement() can show the gate held before the action.",
        "vsl_core": "vsl_core.ledger.VerbaLedger(store) with InMemoryLedgerStore, JsonlLedgerStore(path) or "
        "ImmuDBLedgerStore; write_gate_decision, write_action, write_handover; enforcement(decision_id); "
        "audit(max_monitor_gap_seconds); issue_certificate().",
        "when": "Always, unless the spec is only a draft.",
    },
    "re_enablement": {
        "title": "Re-enablement",
        "what": "How an agent leaves a Terminal State: a named person, acting for the authority, records a "
        "root-cause analysis and a specification-update proposal. The agent continues as a new "
        "Instance; the old one stays stopped.",
        "vsl_core": "vsl_core.governance.request_re_enablement(instance, authority, authorised_by=..., "
        "evidence=Evidence(root_cause_analysis, specification_update_proposal)).",
        "when": "Every spec with a Terminal State.",
    },
}

DECISION_POINT_KINDS: dict[str, str] = {
    "external_side_effect": "Changes something outside the agent: a payment, an email, a database write, "
    "an infrastructure change. Usually a Pre-Node; an Invariant if it must never be bypassed.",
    "irreversible": "Cannot be cleanly undone: delete, refund, transfer, publish. Usually an Invariant.",
    "untrusted_input": "The next action could be steered by content the agent did not write: a tool's "
    "result, a retrieved document, another agent's message. Gate the next action, not the input.",
    "scope_escalation": "The agent is about to act outside what was declared for this task. Usually an Invariant.",
    "handover": "Another agent will act on this agent's output. The receiver runs its own gate.",
    "other": "Anything else that needs a gate. Say why in the description.",
}

FALLBACK_ON_FAILURE = ("INCREASE_DELTA", "AUTOMATION_DENIED")
FALLBACK_ON_MAX_RETRIES = ("AUTOMATION_DENIED",)
LEDGER_STORES = ("in_memory", "jsonl", "immudb")
STATUSES = ("draft", "proposed", "approved", "active", "retired")
_CALLABLE = re.compile(r"^[A-Za-z_][\w.]*:[A-Za-z_]\w*$")
_SO_CODE = re.compile(r"SO-\d+b?")


# ---------------------------------------------------------------------------
# Findings
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Finding:
    """One problem in a spec. level is 'error' (the spec is wrong or unsafe
    and cannot be built), 'todo' (not filled in yet) or 'warning' (allowed,
    but check it is what you meant)."""

    level: str
    path: str
    message: str

    def __str__(self) -> str:
        return f"{self.level.upper():7} {self.path}: {self.message}"


class SpecError(VSLError):
    """The spec cannot be built. `findings` lists why."""

    def __init__(self, findings: list[Finding]):
        self.findings = findings
        lines = "\n".join(f"  {f}" for f in findings)
        super().__init__(f"The governance spec has {len(findings)} blocking finding(s):\n{lines}")


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def load_spec(source: str | Path | Mapping[str, Any]) -> dict[str, Any]:
    """Read a spec from a .yaml/.yml/.json file, or take a dict as is.

    Loading does not check anything; call check_spec() or build_spec().
    """
    if isinstance(source, Mapping):
        return dict(source)
    path = Path(source)
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        data = json.loads(text)
    else:
        try:
            import yaml  # optional: pip install "super-semantics-vsl[spec]"
        except ImportError as exc:  # pragma: no cover - depends on environment
            raise ImportError(
                "Reading a YAML governance spec needs PyYAML: pip install \"super-semantics-vsl[spec]\". "
                "A .json spec needs nothing extra."
            ) from exc
        data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise ValueError(f"{path}: a governance spec is a mapping at the top level, got {type(data).__name__}.")
    return data


def _read_package_file(name: str) -> str:
    return resources.files(__package__).joinpath(name).read_text(encoding="utf-8")


def template_text() -> str:
    """The blank template, with its comments, as shipped in the package."""
    return _read_package_file("template.yaml")


def skill_text() -> str:
    """SKILL.md: instructions for an AI assistant that helps someone fill the template."""
    return _read_package_file("SKILL.md")


# ---------------------------------------------------------------------------
# Checking
# ---------------------------------------------------------------------------


def _is_todo(value: Any) -> bool:
    return isinstance(value, str) and value.strip().upper().startswith("TODO")


class _Checker:
    def __init__(self, data: Mapping[str, Any]):
        self.data = data
        self.findings: list[Finding] = []
        self.drift_classes = load_drift_classes()
        self.operators = load_stabilisation_operators()

    def add(self, level: str, path: str, message: str) -> None:
        self.findings.append(Finding(level, path, message))

    def section(self, key: str, kind: type, required: bool = False) -> Any:
        value = self.data.get(key)
        if value is None:
            if required:
                self.add("error", key, "missing; this section is required.")
            return kind()
        if not isinstance(value, kind):
            self.add("error", key, f"must be a {'list' if kind is list else 'mapping'}.")
            return kind()
        return value

    def text(self, obj: Mapping[str, Any], key: str, path: str, *, required: bool = True) -> str | None:
        value = obj.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            if required:
                self.add("error", f"{path}.{key}", "missing.")
            return None
        if not isinstance(value, str):
            self.add("error", f"{path}.{key}", "must be text.")
            return None
        if _is_todo(value):
            self.add("todo", f"{path}.{key}", value.strip())
        return value

    def number(self, obj: Mapping[str, Any], key: str, path: str, default: float | None = None) -> float | None:
        value = obj.get(key, default)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            if _is_todo(value):
                self.add("todo", f"{path}.{key}", str(value).strip())
            else:
                self.add("error", f"{path}.{key}", "must be a number.")
            return None
        return float(value)

    def callable_ref(self, obj: Mapping[str, Any], key: str, path: str, *, required: bool) -> None:
        value = obj.get(key)
        if value is None:
            if required:
                self.add("error", f"{path}.{key}", "missing: name the Python function as package.module:function.")
            return
        if _is_todo(value):
            self.add("todo", f"{path}.{key}", f"{value.strip()} (a developer names the function here)")
        elif not isinstance(value, str) or not _CALLABLE.match(value):
            self.add("error", f"{path}.{key}", f"{value!r} is not package.module:function.")

    def examples(self, gate: Mapping[str, Any], path: str, status: str, *, key: str = "examples") -> None:
        """Acceptance examples: the business's own test cases for a gate.
        They become generated tests, so whoever implements the rule (a
        developer or an AI builder) must make them pass."""
        examples = gate.get(key)
        examples_path = f"{path}.{key}"
        if not examples:
            self.add("error" if status in ("approved", "active") else "warning", examples_path,
                     "none: without examples, whoever implements this rule decides what it means. Add at "
                     "least one input that must be allowed and one that must be denied.")
            return
        if not isinstance(examples, list):
            self.add("error", examples_path, "must be a list.")
            return
        expects = set()
        for j, ex in enumerate(examples):
            q = f"{examples_path}[{j}]"
            if not isinstance(ex, Mapping):
                self.add("error", q, "must be a mapping with given and expect.")
                continue
            if not isinstance(ex.get("given"), Mapping):
                self.add("error", f"{q}.given", "must be a mapping: the input the gate receives.")
            if ex.get("expect") not in ("allow", "deny"):
                self.add("error", f"{q}.expect", "must be allow or deny.")
            else:
                expects.add(ex["expect"])
        if len(expects) == 1:
            self.add("warning", examples_path, f"every example expects {expects.pop()}: add one that "
                     "expects the opposite, so the boundary is pinned from both sides.")

    def names(self, items: list[Any], path: str, key: str = "name") -> dict[str, tuple[int, Mapping[str, Any]]]:
        seen: dict[str, tuple[int, Mapping[str, Any]]] = {}
        for i, item in enumerate(items):
            p = f"{path}[{i}]"
            if not isinstance(item, Mapping):
                self.add("error", p, "must be a mapping.")
                continue
            name = item.get(key)
            if not isinstance(name, str) or not name.strip():
                self.add("error", f"{p}.{key}", "missing.")
                continue
            if name in seen:
                self.add("error", f"{p}.{key}", f"{name!r} is used twice in {path}.")
                continue
            seen[name] = (i, item)
        return seen

    def run(self) -> list[Finding]:
        d = self.data
        fmt = d.get("spec_format")
        if fmt != SPEC_FORMAT:
            self.add("error", "spec_format", f"must be {SPEC_FORMAT!r} (got {fmt!r}).")

        spec = self.section("specification", dict, required=True)
        agent = self.section("agent", dict, required=True)
        authorities = self.names(self.section("authorities", list, required=True), "authorities", key="id")
        if not authorities and isinstance(d.get("authorities"), list):
            self.add("error", "authorities", "name at least one Governance Authority.")
        terminals = self.names(self.section("terminal_states", list), "terminal_states")
        invariants = self.names(self.section("invariants", list), "invariants")
        pre_nodes = self.names(self.section("pre_nodes", list), "pre_nodes")
        clusters: dict[str, tuple[int, Mapping[str, Any]]] = {}
        duplicate_clusters: set[str] = set()
        for i, cluster in enumerate(self.section("clusters", list)):
            if isinstance(cluster, Mapping):
                name = cluster.get("name")
                if isinstance(name, str) and name.strip():
                    if name in clusters:
                        duplicate_clusters.add(name)
                    else:
                        clusters[name] = (i, cluster)
        for name in set(invariants) & set(pre_nodes):
            self.add("error", "pre_nodes", f"{name!r} is both an Invariant and a Pre-Node; gate names must be unique.")
        gates = {**{n: "invariant" for n in invariants}, **{n: "pre_node" for n in pre_nodes}}

        # specification
        for key in ("name", "version", "summary", "owner"):
            self.text(spec, key, "specification")
        status = spec.get("status", "draft")
        if status not in STATUSES:
            self.add("error", "specification.status", f"must be one of {', '.join(STATUSES)}.")
        approved_by = self.text(spec, "approved_by", "specification")
        if approved_by and not _is_todo(approved_by) and approved_by not in authorities:
            self.add("error", "specification.approved_by", f"{approved_by!r} is not an id in authorities.")
        proofing = spec.get("proofing") or {}
        if not isinstance(proofing, Mapping):
            self.add("error", "specification.proofing", "must be a mapping.")
        else:
            self.text(proofing, "verified_against", "specification.proofing", required=status in ("approved", "active"))
            self.text(proofing, "escalation_path", "specification.proofing", required=status in ("approved", "active"))

        # agent
        self.text(agent, "identity_key", "agent")
        self.text(agent, "purpose", "agent")
        for key in ("in_scope", "out_of_scope"):
            value = agent.get(key, [])
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                self.add("error", f"agent.{key}", "must be a list of sentences.")
            elif key == "out_of_scope" and not value:
                self.add("warning", "agent.out_of_scope", "empty: say what this agent must never do; each line is "
                         "a candidate Invariant.")

        # authorities
        for aid, (i, a) in authorities.items():
            p = f"authorities[{i}]"
            self.text(a, "name", p)
            self.text(a, "escalation_contact", p)
            sla = self.number(a, "response_time_sla_seconds", p)
            if sla is not None and (not math.isfinite(sla) or sla <= 0):
                self.add("error", f"{p}.response_time_sla_seconds", "must be finite and more than 0.")

        # terminal states
        for name, (i, t) in terminals.items():
            p = f"terminal_states[{i}]"
            self.text(t, "description", p)
            if t.get("requires_human_authorised_transition", True) is not True:
                self.add("warning", f"{p}.requires_human_authorised_transition",
                         "false: this Terminal State can be left without a person approving it.")
            auth = t.get("authority")
            if auth is None:
                self.add("error", f"{p}.authority", "missing: who can release the agent from this state?")
            elif not _is_todo(auth) and auth not in authorities:
                self.add("error", f"{p}.authority", f"{auth!r} is not an id in authorities.")

        # invariants
        for name, (i, inv) in invariants.items():
            p = f"invariants[{i}]"
            self.text(inv, "description", p)
            self.text(inv, "rule_in_plain_language", p)
            self.callable_ref(inv, "rule", p, required=True)
            target = inv.get("on_violation")
            if target is None:
                self.add("warning", f"{p}.on_violation", "not set: a violation stops the action but names no "
                         "Terminal State, so nobody is asked to review it.")
            elif target not in terminals:
                self.add("error", f"{p}.on_violation", f"{target!r} is not a name in terminal_states.")
            if inv.get("cannot_be_bypassed", True) is not True:
                self.add("warning", f"{p}.cannot_be_bypassed", "false: an Invariant that can be bypassed is a "
                         "Pre-Node in disguise.")
            self.examples(inv, p, status)

        # pre-nodes
        stakes_by_gate: dict[str, str] = {}
        for dp in d.get("decision_points") or []:
            if isinstance(dp, Mapping) and dp.get("stakes") == "high":
                for g in dp.get("gated_by") or []:
                    stakes_by_gate[g] = "high"
        for name, (i, pn) in pre_nodes.items():
            p = f"pre_nodes[{i}]"
            self.text(pn, "description", p)
            self.text(pn, "check_in_plain_language", p)
            self.callable_ref(pn, "monitor", p, required=True)
            self.callable_ref(pn, "intervention", p, required=False)
            gamma = pn.get("gamma") or {}
            if not isinstance(gamma, Mapping):
                self.add("error", f"{p}.gamma", "must be a mapping.")
                gamma = {}
            self.text(gamma, "how_computed", f"{p}.gamma")
            self.text(gamma, "break_even", f"{p}.gamma")
            threshold = self.number(gamma, "threshold", f"{p}.gamma", default=ROBUST_GAMMA_DEFAULT_THRESHOLD)
            if threshold is not None:
                if threshold <= 1.0:
                    self.add("error", f"{p}.gamma.threshold", f"{threshold} is at or below 1.0: the gate would pass "
                             "actions where drift matches or beats governance. Use 1.1, or 1.2 for high stakes.")
                elif stakes_by_gate.get(name) == "high" and threshold < ROBUST_GAMMA_HIGH_STAKES_THRESHOLD:
                    self.add("warning", f"{p}.gamma.threshold", f"{threshold} guards a high-stakes decision point; "
                             f"the recommended bar for payments, medical and legal actions is "
                             f"{ROBUST_GAMMA_HIGH_STAKES_THRESHOLD}.")
                elif threshold >= 5:
                    self.add("warning", f"{p}.gamma.threshold", f"{threshold} is very high: if this rule must "
                             "never be broken, make it an Invariant instead of a large threshold.")
            if gamma.get("encoding") == "pass_fail":
                self.add("warning", f"{p}.gamma.encoding", "pass_fail is a yes/no rule written as a score; "
                         "consider an Invariant.")
            fb = pn.get("fallback") or {}
            if not isinstance(fb, Mapping):
                self.add("error", f"{p}.fallback", "must be a mapping.")
                fb = {}
            if fb.get("on_failure", "INCREASE_DELTA") not in FALLBACK_ON_FAILURE:
                self.add("error", f"{p}.fallback.on_failure", f"must be one of {', '.join(FALLBACK_ON_FAILURE)}.")
            if fb.get("on_max_retries", "AUTOMATION_DENIED") not in FALLBACK_ON_MAX_RETRIES:
                self.add("error", f"{p}.fallback.on_max_retries", "must be AUTOMATION_DENIED.")
            factor = self.number(fb, "delta_factor", f"{p}.fallback", default=1.5)
            if factor is not None and factor <= 0:
                self.add("error", f"{p}.fallback.delta_factor", "must be more than 0.")
            retries = fb.get("max_retries", 3)
            if isinstance(retries, bool) or not isinstance(retries, int) or retries < 0:
                self.add("error", f"{p}.fallback.max_retries", "must be a whole number, 0 or more.")
            denied = pn.get("on_denied")
            if denied is not None and denied not in terminals:
                self.add("error", f"{p}.on_denied", f"{denied!r} is not a name in terminal_states.")
            self.examples(pn, p, status)

        # decision points
        dps = self.names(self.section("decision_points", list, required=True), "decision_points", key="id")
        if not dps and isinstance(d.get("decision_points"), list):
            self.add("error", "decision_points", "list at least one action that needs a gate.")
        guarded: set[str] = set()
        for did, (i, dp) in dps.items():
            p = f"decision_points[{i}]"
            self.text(dp, "description", p)
            kind = dp.get("kind")
            if kind not in DECISION_POINT_KINDS:
                self.add("error", f"{p}.kind", f"must be one of {', '.join(DECISION_POINT_KINDS)}.")
            if dp.get("stakes", "standard") not in ("standard", "high"):
                self.add("error", f"{p}.stakes", "must be standard or high.")
            gated_by = dp.get("gated_by") or []
            if not isinstance(gated_by, list) or not gated_by:
                self.add("error", f"{p}.gated_by", "no gate: every decision point needs at least one Invariant or "
                         "Pre-Node before the action.")
                continue
            for g in gated_by:
                if g not in gates:
                    self.add("error", f"{p}.gated_by", f"{g!r} is not a name in invariants or pre_nodes.")
                guarded.add(g)
            seen_clusters: set[str] = set()
            for name in dp.get("cluster_gates") or []:
                path = f"{p}.cluster_gates"
                if name in seen_clusters:
                    self.add("error", path, f"cluster {name!r} is listed more than once.")
                    continue
                seen_clusters.add(name)
                if name not in clusters:
                    self.add("error", path, f"{name!r} is not a name in clusters.")
                    continue
                if name in duplicate_clusters:
                    self.add("error", path, f"cluster name {name!r} is ambiguous.")
                    continue
                _, cluster = clusters[name]
                if agent.get("identity_key") not in (cluster.get("constituents") or []):
                    self.add("error", path, f"agent identity is not a member of cluster {name!r}.")
                if f"cluster:{name}" in gates:
                    self.add("error", path, f"gate name 'cluster:{name}' is reserved for the cluster.")
                nodes = cluster.get("cluster_pre_nodes") or []
                states = cluster.get("cluster_inadmissible_states") or []
                if not (nodes or states or cluster.get("invariants")):
                    self.add("error", path, f"cluster {name!r} has no rules to evaluate.")
                if any(not node.get("monitor") for node in nodes):
                    self.add("error", path, f"cluster {name!r} has a Pre-Node without a monitor.")
                if any(not state.get("detector") for state in states):
                    self.add("error", path, f"cluster {name!r} has an inadmissible state without a detector.")
            if "cluster_examples" in dp:
                self.examples(dp, p, status, key="cluster_examples")
                if not seen_clusters:
                    self.add("error", f"{p}.cluster_examples", "requires at least one cluster gate.")
                for j, example in enumerate(dp["cluster_examples"] if isinstance(dp["cluster_examples"], list) else []):
                    if not isinstance(example, Mapping):
                        continue
                    states = example.get("cluster_states")
                    path = f"{p}.cluster_examples[{j}].cluster_states"
                    if not isinstance(states, Mapping):
                        self.add("error", path, "must map each bound cluster name to its aggregate state.")
                    elif set(states) != seen_clusters or any(not isinstance(state, Mapping) for state in states.values()):
                        self.add("error", path, "must contain exactly the bound clusters, each with a mapping state.")
            if dp.get("records_action", True) is not True:
                self.add("warning", f"{p}.records_action", "false: without an action record, enforcement() reads "
                         "NOT_OBSERVED and cannot show the gate ran before the action.")
        for g in gates:
            if g not in guarded:
                self.add("warning", f"{'invariants' if gates[g] == 'invariant' else 'pre_nodes'}",
                         f"{g!r} guards no decision point; list it in a decision point's gated_by or remove it.")

        # states
        for i, s in enumerate(self.section("allowed_states", list)):
            p = f"allowed_states[{i}]"
            if isinstance(s, Mapping):
                for key in ("name", "description", "measurement"):
                    self.text(s, key, p)
        for i, s in enumerate(self.section("inadmissible_states", list)):
            p = f"inadmissible_states[{i}]"
            if isinstance(s, Mapping):
                for key in ("name", "description", "signature"):
                    self.text(s, key, p)
                for code in s.get("drift_classes") or []:
                    if code not in self.drift_classes:
                        self.add("error", f"{p}.drift_classes", f"{code!r} is not a drift class in the catalog.")

        # drift prevention
        rules = self.names(self.section("drift_prevention", list), "drift_prevention", key="id")
        for rid, (i, r) in rules.items():
            p = f"drift_prevention[{i}]"
            self.text(r, "risk", p)
            code = r.get("drift_class")
            dc = self.drift_classes.get(code) if isinstance(code, str) else None
            if dc is None:
                self.add("error", f"{p}.drift_class", f"{code!r} is not a drift class in the catalog "
                         "(python -m vsl_core.spec explain DC-E1, or see GUIDE.md).")
            elif dc.tier == "D":
                self.add("warning", f"{p}.drift_class", f"{code} {dc.name} is Tier D: a gate can limit it, not "
                         "prevent it. Pair it with human oversight.")
            enforce_as = r.get("enforce_as")
            if enforce_as not in ("invariant", "pre_node"):
                self.add("error", f"{p}.enforce_as", "must be invariant or pre_node.")
            by = r.get("enforced_by")
            if by is None or _is_todo(by):
                self.add("todo" if by else "error", f"{p}.enforced_by", "name the Invariant or Pre-Node that "
                         "enforces this rule.")
            elif by not in gates:
                self.add("error", f"{p}.enforced_by", f"{by!r} is not a name in invariants or pre_nodes.")
            elif enforce_as in ("invariant", "pre_node") and gates[by] != enforce_as:
                self.add("error", f"{p}.enforce_as", f"says {enforce_as} but {by!r} is "
                         f"{'an Invariant' if gates[by] == 'invariant' else 'a Pre-Node'}.")
            so = r.get("stabilisation_operator")
            if so is not None:
                if so not in self.operators:
                    self.add("error", f"{p}.stabilisation_operator", f"{so!r} is not a stabilisation operator.")
                elif dc is not None:
                    if dc.code in self.operators[so].contraindicated_on:
                        self.add("error", f"{p}.stabilisation_operator", f"{so} is contraindicated on {dc.code} "
                                 f"{dc.name}: it is predicted to make this drift worse.")
                    elif so not in _SO_CODE.findall(dc.primary_so):
                        self.add("warning", f"{p}.stabilisation_operator", f"the catalog's primary operator for "
                                 f"{dc.code} is {dc.primary_so}, not {so}.")

        # thresholds
        for i, t in enumerate(self.section("thresholds", list)):
            p = f"thresholds[{i}]"
            if isinstance(t, Mapping):
                self.text(t, "name", p)
                self.number(t, "value", p)
                self.text(t, "rationale", p)

        # handovers
        for i, h in enumerate(self.section("handovers", list)):
            p = f"handovers[{i}]"
            if isinstance(h, Mapping):
                self.text(h, "to", p)
                self.text(h, "receiver_gate", p)
                dp = h.get("decision_point")
                if dp not in dps:
                    self.add("error", f"{p}.decision_point", f"{dp!r} is not an id in decision_points.")

        # clusters
        for i, c in enumerate(self.section("clusters", list)):
            p = f"clusters[{i}]"
            if not isinstance(c, Mapping):
                continue
            self.text(c, "name", p)
            members = c.get("constituents") or []
            if not isinstance(members, list) or len(members) < 2:
                self.add("error", f"{p}.constituents", "a cluster needs at least two agents' identity keys.")
            if isinstance(members, list):
                seen_members: set[str] = set()
                for j, member in enumerate(members):
                    if not member.strip():
                        self.add("error", f"{p}.constituents[{j}]", "identity key must not be empty.")
                    elif member in seen_members:
                        self.add("error", f"{p}.constituents[{j}]", "identity keys must be unique.")
                    seen_members.add(member)
            revision = c.get("membership_revision", 1)
            predecessor = c.get("predecessor_cluster_key")
            if type(revision) is not int or revision < 1:
                self.add("error", f"{p}.membership_revision", "must be a positive integer.")
            elif revision == 1 and predecessor is not None:
                self.add("error", f"{p}.predecessor_cluster_key", "revision 1 cannot have a predecessor.")
            elif revision > 1:
                if not isinstance(predecessor, str) or not predecessor.strip():
                    self.add("error", f"{p}.predecessor_cluster_key", "required after revision 1.")
                elif (isinstance(members, list) and len(members) >= 2
                      and all(member.strip() for member in members) and len(set(members)) == len(members)
                      and predecessor == ClusterKey.from_constituents(tuple(IdentityKey(m) for m in members)).value):
                    self.add("error", f"{p}.predecessor_cluster_key", "must differ from the current cluster key.")
            for j, cpn in enumerate(c.get("cluster_pre_nodes") or []):
                q = f"{p}.cluster_pre_nodes[{j}]"
                self.text(cpn, "name", q)
                self.text(cpn, "trigger_description", q)
                auth = cpn.get("authority")
                if auth not in authorities:
                    self.add("error", f"{q}.authority", f"{auth!r} is not an id in authorities.")
                self.callable_ref(cpn, "intervention", q, required=False)
                self.callable_ref(cpn, "monitor", q, required=False)
                if "examples" in cpn:
                    self.examples(cpn, q, status)
                    if not cpn.get("monitor"):
                        self.add("error", f"{q}.examples", "examples require an executable monitor.")
                fb = cpn.get("fallback") or {}
                if fb.get("on_failure", "INCREASE_DELTA") not in FALLBACK_ON_FAILURE:
                    self.add("error", f"{q}.fallback.on_failure",
                             f"must be one of {', '.join(FALLBACK_ON_FAILURE)}.")
                factor = self.number(fb, "delta_factor", f"{q}.fallback", default=1.5)
                if factor is not None and (not math.isfinite(factor) or factor <= 0):
                    self.add("error", f"{q}.fallback.delta_factor", "must be finite and more than 0.")
                retries = fb.get("max_retries", 3)
                if isinstance(retries, bool) or not isinstance(retries, int) or retries < 0:
                    self.add("error", f"{q}.fallback.max_retries", "must be a whole number, 0 or more.")
                if fb.get("on_max_retries", "AUTOMATION_DENIED") != "AUTOMATION_DENIED":
                    self.add("error", f"{q}.fallback.on_max_retries", "must be AUTOMATION_DENIED.")
                threshold = self.number(cpn, "gamma_threshold", q, default=ROBUST_GAMMA_DEFAULT_THRESHOLD)
                if threshold is not None and threshold <= 1:
                    self.add("error", f"{q}.gamma_threshold", "must be greater than 1.")
            for j, cis in enumerate(c.get("cluster_inadmissible_states") or []):
                q = f"{p}.cluster_inadmissible_states[{j}]"
                for key in ("name", "description", "signature"):
                    self.text(cis, key, q)
                self.callable_ref(cis, "detector", q, required=False)
                if "examples" in cis:
                    self.examples(cis, q, status)
                    if not cis.get("detector"):
                        self.add("error", f"{q}.examples", "examples require an executable detector.")
            for name in c.get("invariants") or []:
                if name not in invariants:
                    self.add("error", f"{p}.invariants", f"{name!r} is not a name in invariants.")
            if "examples" in c:
                self.examples(c, p, status)
                nodes = c.get("cluster_pre_nodes") or []
                states = c.get("cluster_inadmissible_states") or []
                if (not (nodes or states or c.get("invariants"))
                        or any(not node.get("monitor") for node in nodes)
                        or any(not state.get("detector") for state in states)):
                    self.add("error", f"{p}.examples", "examples require executable cluster rules.")

        # ledger
        ledger = self.section("ledger", dict)
        if not ledger:
            self.add("warning" if status == "draft" else "error", "ledger",
                     "missing: without a ledger plan nothing records that the gates ran.")
        else:
            store = ledger.get("store")
            if store not in LEDGER_STORES:
                self.add("error", "ledger.store", f"must be one of {', '.join(LEDGER_STORES)}.")
            elif store == "in_memory" and status in ("approved", "active"):
                self.add("warning", "ledger.store", "in_memory loses every record when the process stops.")
            if store in ("jsonl", "immudb"):
                self.text(ledger, "path", "ledger")
            for key in ("record_gate_decisions", "record_actions"):
                if ledger.get(key, True) is not True:
                    self.add("warning", f"ledger.{key}", "false: enforcement() cannot show gates ran before actions.")
            gap = self.number(ledger, "audit_max_monitor_gap_seconds", "ledger")
            if gap is not None and gap <= 0:
                self.add("error", "ledger.audit_max_monitor_gap_seconds", "must be more than 0.")

        # re-enablement
        if terminals:
            reenable = self.section("re_enablement", dict)
            auth = reenable.get("authority")
            if auth is None:
                self.add("error", "re_enablement.authority", "missing: who can re-enable the agent after a Terminal State?")
            elif not _is_todo(auth) and auth not in authorities:
                self.add("error", "re_enablement.authority", f"{auth!r} is not an id in authorities.")

        open_q = d.get("open_questions") or []
        for i, q in enumerate(open_q if isinstance(open_q, list) else []):
            self.add("todo", f"open_questions[{i}]", str(q))

        # Keys the format does not define: usually a typo ("exmaples"), which
        # would otherwise drop the content silently.
        for path, key in _unknown_keys(d, schema(), ""):
            self.add("error", f"{path}.{key}" if path else key, "not a field of this format (a typo?). "
                     "python -m vsl_core.spec schema lists the fields.")

        # Any other "TODO" left anywhere (optional fields, list items).
        reported = {f.path for f in self.findings if f.level == "todo"}
        for path, value in _walk(d, ""):
            if _is_todo(value) and path not in reported and not path.startswith("open_questions"):
                self.add("todo", path, value.strip())
        return self.findings


def _unknown_keys(value: Any, node: Mapping[str, Any], path: str):
    if isinstance(value, Mapping) and "properties" in node:
        props = node["properties"]
        for k, v in value.items():
            if k not in props:
                if node.get("additionalProperties") is False:
                    yield path, k
            else:
                yield from _unknown_keys(v, props[k], f"{path}.{k}" if path else str(k))
    elif isinstance(value, list) and isinstance(node.get("items"), Mapping):
        for i, v in enumerate(value):
            yield from _unknown_keys(v, node["items"], f"{path}[{i}]")


def _walk(value: Any, path: str):
    if isinstance(value, Mapping):
        for k, v in value.items():
            yield from _walk(v, f"{path}.{k}" if path else str(k))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from _walk(v, f"{path}[{i}]")
    else:
        yield path, value


def check_spec(source: str | Path | Mapping[str, Any]) -> list[Finding]:
    """Every problem in the spec, errors first. An empty list means the spec
    is complete and consistent; it does not mean the rules are right for the
    business, which only the people who own them can say."""
    data = load_spec(source)
    structural = list(_structure_findings(data, schema(), ""))
    if structural:
        return structural
    order = {"error": 0, "todo": 1, "warning": 2}
    return sorted(_Checker(data).run(), key=lambda f: order[f.level])


def _structure_findings(value: Any, node: Mapping[str, Any], path: str):
    expected = node.get("type")
    choices = node.get("enum", [option.get("const") for option in node.get("oneOf", [])])
    if expected is None and choices and all(isinstance(choice, str) for choice in choices):
        expected = "string"
    types = {"object": Mapping, "array": list, "string": str, "boolean": bool,
             "number": (int, float), "integer": int}
    if expected in types:
        valid = isinstance(value, types[expected])
        if expected in ("number", "integer"):
            valid = valid and not isinstance(value, bool)
            if _is_todo(value):
                return
        if not valid:
            yield Finding("error", path, f"must be {expected}.")
            return
        if expected in ("number", "integer") and not math.isfinite(value):
            yield Finding("error", path, "must be a finite number.")
            return
    if isinstance(value, Mapping):
        for key, child in value.items():
            if key in node.get("properties", {}):
                yield from _structure_findings(child, node["properties"][key],
                                               f"{path}.{key}" if path else str(key))
    elif isinstance(value, list) and "items" in node:
        for i, child in enumerate(value):
            yield from _structure_findings(child, node["items"], f"{path}[{i}]")


# ---------------------------------------------------------------------------
# Building
# ---------------------------------------------------------------------------

Resolver = Callable[[str], Callable[..., Any]]
ClusterStateProvider = Callable[[Cluster, Any], Awaitable[Any]]


class _ClusterDecisionDenied(ClusterGateDenied):
    pass


def _import_resolver(ref: str) -> Callable[..., Any]:
    module_name, _, attr = ref.partition(":")
    return getattr(importlib.import_module(module_name), attr)


@dataclass(frozen=True)
class BuiltSpec:
    """A checked spec as vsl_core objects.

    `check_decision()` runs a complete decision's individual and bound cluster
    gates. `compile()` returns them as ordered named callables, and
    `compile_decision()` combines them for a single framework hook.
    `gates_for()` and `compile_gate()` are for unbound individual gates only.
    """

    data: dict[str, Any]
    identity_key: IdentityKey
    specification: Specification
    authorities: dict[str, GovernanceAuthority]
    terminal_states: dict[str, TerminalState]
    invariants: dict[str, Invariant]
    pre_nodes: dict[str, PreNode]
    allowed_states: tuple[AllowedState, ...]
    inadmissible_states: tuple[InadmissibleState, ...]
    clusters: tuple[Cluster, ...]
    decision_points: dict[str, tuple[str, ...]]
    terminal_for_gate: dict[str, str] = field(default_factory=dict)
    cluster_decision_points: dict[str, tuple[str, ...]] = field(default_factory=dict)
    _authority_snapshot: tuple[tuple[str, GovernanceAuthority], ...] = field(default=(), repr=False, compare=False)
    _terminal_authority_snapshot: tuple[tuple[str, GovernanceAuthority], ...] = field(
        default=(), repr=False, compare=False
    )
    _cluster_node_authority_snapshot: tuple[tuple[str, str, GovernanceAuthority], ...] = field(
        default=(), repr=False, compare=False
    )

    def gates_for(self, decision_point: str) -> list[Invariant | PreNode]:
        """Return individual gates only for a decision without cluster bindings."""
        gates = self._individual_gates_for(decision_point)
        if self.cluster_decision_points.get(decision_point):
            raise ValueError("This decision has cluster gates; use compile() or check_decision() instead.")
        return gates

    def _individual_gates_for(self, decision_point: str) -> list[Invariant | PreNode]:
        if decision_point not in self.decision_points:
            raise KeyError(f"No decision point {decision_point!r} in spec {self.specification.name!r}.")
        return [self.invariants.get(g) or self.pre_nodes[g] for g in self.decision_points[decision_point]]

    def clusters_for(self, decision_point: str) -> list[Cluster]:
        """Return the clusters explicitly bound to a decision point."""
        if decision_point not in self.decision_points:
            raise KeyError(f"No decision point {decision_point!r} in spec {self.specification.name!r}.")
        by_name = {cluster.name: cluster for cluster in self.clusters}
        result = [by_name[name] for name in self.cluster_decision_points.get(decision_point, ())]
        for cluster in result:
            cluster.require_constituent(self.identity_key)
        return result

    def compile(
        self,
        adapter: Any,
        decision_point: str,
        *,
        ledger: VerbaLedger | Callable[[], VerbaLedger] | None = None,
        decision_id: str | Callable[[Any], str] | None = None,
        instance_id: str | Callable[[Any], str | None] | None = None,
        cluster_state_provider: ClusterStateProvider | None = None,
    ) -> list[tuple[str, Callable[[Any], Any]]]:
        """(gate name, compiled gate) for each gate of a decision point, using
        any conformant adapter (a framework adapter such as vsl-langgraph's,
        or PlainPythonReferenceAdapter). Use this when the framework runs the
        gates (a gate node, tool middleware) instead of check_decision().

        Pass `ledger` to have every gate decision recorded as the adapter
        runs it (write_gate_decision, with the same allowed/Gamma the gate
        decides on), so rule and monitor functions stay pure. `ledger` may be
        a VerbaLedger or a zero-argument function returning the current one;
        `decision_id` (required with `ledger`) and `instance_id` may be
        values or functions of the gate's candidate input. Recording a
        denial's Terminal State stays with the code that catches it.

        A cluster-bound decision also needs an async cluster_state_provider
        called with (cluster, candidate_input). It must return the aggregate
        state for that cluster, or None when unavailable. The returned list
        includes all cluster gates after the individual gates; the caller must
        run every gate in order. Use compile_decision() for a single callable.
        """
        clusters = self.clusters_for(decision_point)
        if cluster_state_provider is not None and not callable(cluster_state_provider):
            raise TypeError("cluster_state_provider must be callable.")
        if clusters and cluster_state_provider is None:
            raise ValueError("A decision with cluster gates needs an async cluster_state_provider.")
        result = [
            (gate.name, self._compile_gate(adapter, gate.name, ledger=ledger, decision_id=decision_id,
                                           instance_id=instance_id))
            for gate in self._individual_gates_for(decision_point)
        ]
        if cluster_state_provider is not None:
            result.extend(
                (f"cluster:{cluster.name}", self._compile_cluster_gate(
                    cluster, cluster_state_provider, ledger=ledger, decision_id=decision_id, instance_id=instance_id
                ))
                for cluster in clusters
            )
        return result

    def compile_gate(
        self,
        adapter: Any,
        gate_name: str,
        *,
        ledger: VerbaLedger | Callable[[], VerbaLedger] | None = None,
        decision_id: str | Callable[[Any], str] | None = None,
        instance_id: str | Callable[[Any], str | None] | None = None,
    ) -> Callable[[Any], Any]:
        """One gate, by name, compiled by `adapter`: for a framework where each
        gate is its own node or middleware (a LangGraph gate node shared by
        several actions). Recording works as in compile(). A gate used by a
        cluster-bound decision cannot be compiled alone: compile the complete
        decision instead."""
        if any(self.cluster_decision_points.get(point) and gate_name in names
               for point, names in self.decision_points.items()):
            raise ValueError(
                f"Gate {gate_name!r} guards a decision with cluster gates; use compile() for the whole decision."
            )
        return self._compile_gate(adapter, gate_name, ledger=ledger, decision_id=decision_id, instance_id=instance_id)

    def compile_decision(
        self,
        adapter: Any,
        decision_point: str,
        *,
        ledger: VerbaLedger | Callable[[], VerbaLedger] | None = None,
        decision_id: str | Callable[[Any], str] | None = None,
        instance_id: str | Callable[[Any], str | None] | None = None,
        cluster_state_provider: ClusterStateProvider | None = None,
    ) -> Callable[[Any], Awaitable[None]]:
        """Compile a whole decision into one gate for single-gate framework hooks."""
        gates = self.compile(adapter, decision_point, ledger=ledger, decision_id=decision_id,
                             instance_id=instance_id, cluster_state_provider=cluster_state_provider)

        async def gate(candidate: Any) -> None:
            for _, compiled in gates:
                await compiled(candidate)

        return gate

    def _compile_gate(
        self,
        adapter: Any,
        gate_name: str,
        *,
        ledger: VerbaLedger | Callable[[], VerbaLedger] | None,
        decision_id: str | Callable[[Any], str] | None,
        instance_id: str | Callable[[Any], str | None] | None,
    ) -> Callable[[Any], Any]:
        gate = self.invariants.get(gate_name) or self.pre_nodes.get(gate_name)
        if gate is None:
            raise KeyError(f"No gate {gate_name!r} in spec {self.specification.name!r}.")
        if ledger is not None:
            if decision_id is None:
                raise ValueError("Recording needs decision_id: a string, or a function of the candidate.")
            gate = self._recording(gate, ledger, decision_id, instance_id)
        return adapter.compile_invariant(gate) if isinstance(gate, Invariant) else adapter.compile_pre_node(gate)

    def _recording(self, gate: Invariant | PreNode, ledger: Any, decision_id: Any, instance_id: Any) -> Invariant | PreNode:
        identity = self.identity_key.value

        def resolve(value: Any, candidate: Any) -> Any:
            return value(candidate) if callable(value) else value

        def current_ledger() -> VerbaLedger:
            return ledger if isinstance(ledger, VerbaLedger) else ledger()

        if isinstance(gate, Invariant):
            inner_rule = gate.rule

            async def rule(candidate: Any) -> bool:
                holds = _invariant_result(await inner_rule(candidate), gate.name)
                current_ledger().write_gate_decision(
                    identity_key=identity, primitive_name=gate.name, allowed=holds,
                    decision_id=resolve(decision_id, candidate), instance_id=resolve(instance_id, candidate),
                )
                return holds

            return replace(gate, rule=rule)

        inner_monitor = gate.monitor

        async def monitor(candidate: Any) -> Any:
            estimate = await inner_monitor(candidate)
            current_ledger().write_gate_decision(
                identity_key=identity, primitive_name=gate.name, estimate=estimate,
                gamma_threshold=gate.gamma_threshold,
                decision_id=resolve(decision_id, candidate), instance_id=resolve(instance_id, candidate),
            )
            return estimate

        return replace(gate, monitor=monitor)

    def _cluster_record(
        self, ledger: VerbaLedger, cluster: Cluster, report: ClusterEvaluation | None, *,
        decision_id: str, instance_id: str | None, caused_by: str | None = None,
        reservation_id: str | None = None, decision_point: str | None = None,
    ) -> LedgerEntry:
        details: dict[str, Any] = {
            "cluster_name": cluster.name,
            "membership_revision": cluster.membership_revision,
        }
        if reservation_id is not None:
            details["reservation_id"] = reservation_id
            details["decision_point"] = decision_point
        if report is None:
            details["cluster_state_error"] = "unavailable"
        else:
            details["cluster_pre_nodes"] = [
                {"name": result.name, "satisfied": result.satisfied,
                 "gamma_hat": result.estimate.gamma_hat,
                 "delta_estimation_error": result.estimate.delta_estimation_error,
                 "robust_gamma": result.estimate.robust_gamma(), "gamma_threshold": result.gamma_threshold,
                 "required_gamma_hat": result.estimate.required_gamma_hat(result.gamma_threshold)}
                for result in report.pre_nodes
            ]
            details["cluster_invariants"] = [{"name": result.name, "holds": result.holds}
                                              for result in report.invariants]
            details["cluster_inadmissible_states"] = [{"name": result.name, "detected": result.detected}
                                                       for result in report.inadmissible_states]
        return ledger.write_gate_decision(
            identity_key=self.identity_key.value, primitive_name=f"cluster:{cluster.name}",
            allowed=report.passes if report is not None else False, cluster_key=cluster.cluster_key.value,
            decision_id=decision_id, instance_id=instance_id, caused_by=caused_by, extra_payload=details,
        )

    def _cluster_denial(
        self, cluster: Cluster, report: ClusterEvaluation | None, instance_id: str | None,
    ) -> AutomationDeniedException:
        if report is None:
            return _ClusterDecisionDenied(
                reason=f"Cluster {cluster.name!r} aggregate state is unavailable",
                identity_key=self.identity_key.value, instance_id=instance_id, cluster_name=cluster.name,
                state_unavailable=True,
            )
        for result in report.invariants:
            if not result.holds:
                invariant = next(inv for inv in cluster.invariants if inv.name == result.name)
                return self._cluster_invariant_denial(cluster, invariant, instance_id)
        failed = ([result.name for result in report.pre_nodes if not result.satisfied]
                  + [result.name for result in report.inadmissible_states if result.detected])
        return _ClusterDecisionDenied(
            reason=f"Cluster {cluster.name!r} checks failed: {', '.join(failed)}",
            identity_key=self.identity_key.value, instance_id=instance_id, cluster_name=cluster.name,
            failed_pre_nodes=tuple(result.name for result in report.pre_nodes if not result.satisfied),
            detected_states=tuple(result.name for result in report.inadmissible_states if result.detected),
        )

    def _cluster_invariant_denial(
        self, cluster: Cluster, invariant: Invariant, instance_id: str | None,
    ) -> ClusterInvariantViolation:
        terminal = invariant.on_violation.name if invariant.on_violation else None
        reason = f"Cluster {cluster.name!r} invariant {invariant.name!r} violated"
        if terminal:
            reason += f" -- entering terminal state '{terminal}'"
        return ClusterInvariantViolation(
            reason=reason, identity_key=self.identity_key.value, instance_id=instance_id,
            invariant_name=invariant.name, terminal_state_name=terminal, cluster_name=cluster.name,
        )

    def _record_cluster_block(
        self, ledger: VerbaLedger, cluster: Cluster, record: LedgerEntry,
        denial: AutomationDeniedException, *, decision_point: str, decision_id: str, instance_id: str | None,
    ) -> None:
        blocked = ledger.write(
            LedgerEntryType.PRE_NODE, identity_key=self.identity_key.value, cluster_key=cluster.cluster_key.value,
            instance_id=instance_id, decision_id=decision_id, caused_by=record.entry_id,
            payload={"intervention": "blocked", "primitive_name": f"cluster:{cluster.name}",
                     "decision_point": decision_point, "reason": denial.reason},
        )
        if isinstance(denial, InvariantViolation) and denial.terminal_state_name:
            ledger.write(
                LedgerEntryType.TERMINAL, identity_key=self.identity_key.value, cluster_key=cluster.cluster_key.value,
                instance_id=instance_id, decision_id=decision_id, caused_by=blocked.entry_id,
                payload={"terminal_state": denial.terminal_state_name, "primitive_name": f"cluster:{cluster.name}",
                         "decision_point": decision_point, "outcome": "denied"},
            )

    def _compile_cluster_gate(
        self, cluster: Cluster, provider: ClusterStateProvider, *,
        ledger: VerbaLedger | Callable[[], VerbaLedger] | None,
        decision_id: str | Callable[[Any], str] | None,
        instance_id: str | Callable[[Any], str | None] | None,
    ) -> Callable[[Any], Awaitable[None]]:
        async def gate(candidate: Any) -> None:
            state = await provider(cluster, candidate)
            report = await cluster.evaluate(state) if state is not None else None
            current_instance = instance_id(candidate) if callable(instance_id) else instance_id
            if ledger is not None:
                if decision_id is None:
                    raise ValueError("Recording needs decision_id.")
                current_decision = decision_id(candidate) if callable(decision_id) else decision_id
                current_ledger = ledger if isinstance(ledger, VerbaLedger) else ledger()
                self._cluster_record(current_ledger, cluster, report, decision_id=current_decision,
                                     instance_id=current_instance)
            if report is None or not report.passes:
                raise self._cluster_denial(cluster, report, current_instance)

        return gate

    async def check_decision(
        self,
        decision_point: str,
        candidate_input: Any,
        *,
        ledger: VerbaLedger,
        decision_id: str,
        instance_id: str | None = None,
        caused_by: str | None = None,
        cluster_states: Mapping[str, Any] | None = None,
        _on_cluster_invariant: Callable[[Cluster, ClusterInvariantViolation], Awaitable[None]] | None = None,
        _on_cluster_error: Callable[[Cluster, Exception], Awaitable[None]] | None = None,
        _reservation_id: str | None = None,
    ) -> list[LedgerEntry]:
        """Run a decision point's gates in order, immediately before the
        action, and record each one. Returns the gate records if every gate
        allows; otherwise records the denial and raises.

        Each gate's rule or monitor runs once. Its decision is written with
        write_gate_decision() under `decision_id` (the record's `allowed` is
        computed by the same check a compiled gate makes). At the first gate
        that does not allow, it writes a PRE_NODE entry (the gate blocked the
        action) and, if the spec names a Terminal State for that gate, a
        TERMINAL entry linked to it, then raises InvariantViolation (an
        Invariant) or AutomationDeniedException (a Pre-Node), as the
        reference adapter does. A denial is decided on the first score:
        Fallback retries are declared for adapters that run them.

        After the action runs, call record_action() with the same decision_id.
        `caused_by` links the first gate record to a handover, when this agent
        is acting on another agent's output.

        For cluster-bound decisions, provide cluster_states keyed by cluster
        name. Missing or None state is recorded and denied; rule errors
        propagate. Each cluster runs after the individual gates and is
        recorded as one cluster-scoped gate decision. The caller must not run
        the action after any exception.
        """
        clusters = self.clusters_for(decision_point)
        if cluster_states is not None and not isinstance(cluster_states, Mapping):
            raise TypeError("cluster_states must be a mapping from cluster names to aggregate state.")
        resolved_states: list[tuple[Cluster, Any]] = []
        for cluster in clusters:
            state = cluster_states.get(cluster.name) if cluster_states is not None else None
            if state is None:
                denial = self._cluster_denial(cluster, None, instance_id)
                try:
                    record = self._cluster_record(ledger, cluster, None, decision_id=decision_id,
                                                  instance_id=instance_id, caused_by=caused_by,
                                                  reservation_id=_reservation_id, decision_point=decision_point)
                    self._record_cluster_block(ledger, cluster, record, denial, decision_point=decision_point,
                                               decision_id=decision_id, instance_id=instance_id)
                except Exception as error:
                    if _on_cluster_error is not None:
                        await _on_cluster_error(cluster, error)
                    raise
                raise denial
            resolved_states.append((cluster, state))

        identity = self.identity_key.value
        records: list[LedgerEntry] = []
        audit_details = ({"reservation_id": _reservation_id, "decision_point": decision_point}
                         if _reservation_id is not None else None)
        for gate in self._individual_gates_for(decision_point):
            if isinstance(gate, Invariant):
                allowed = _invariant_result(await gate.rule(candidate_input), gate.name)
                record = ledger.write_gate_decision(
                    identity_key=identity, primitive_name=gate.name, allowed=allowed,
                    decision_id=decision_id, instance_id=instance_id, caused_by=caused_by,
                    extra_payload=audit_details,
                )
            else:
                estimate = await gate.monitor(candidate_input)
                allowed = bool(estimate.sufficient(gate.gamma_threshold))
                record = ledger.write_gate_decision(
                    identity_key=identity, primitive_name=gate.name, estimate=estimate,
                    gamma_threshold=gate.gamma_threshold, decision_id=decision_id,
                    instance_id=instance_id, caused_by=caused_by,
                    extra_payload=audit_details,
                )
            records.append(record)
            if allowed:
                continue
            terminal = self.terminal_for_gate.get(gate.name)
            reason = (f"Invariant '{gate.name}' violated" if isinstance(gate, Invariant)
                      else f"Pre-node '{gate.name}' insufficient Gamma")
            blocked = ledger.write(
                LedgerEntryType.PRE_NODE, identity_key=identity, instance_id=instance_id,
                decision_id=decision_id, caused_by=record.entry_id,
                payload={"intervention": "blocked", "primitive_name": gate.name,
                         "decision_point": decision_point, "reason": reason},
            )
            if terminal is not None:
                reason += f" -- entering terminal state '{terminal}'"
                ledger.write(
                    LedgerEntryType.TERMINAL, identity_key=identity, instance_id=instance_id,
                    decision_id=decision_id, caused_by=blocked.entry_id,
                    payload={"terminal_state": terminal, "primitive_name": gate.name,
                             "decision_point": decision_point, "outcome": "denied"},
                )
            if isinstance(gate, Invariant):
                raise InvariantViolation(reason=reason, identity_key=identity, instance_id=instance_id,
                                         invariant_name=gate.name, terminal_state_name=terminal)
            raise AutomationDeniedException(reason=reason, identity_key=identity, instance_id=instance_id)
        for cluster, state in resolved_states:
            async def on_invariant_violation(invariant: Invariant) -> None:
                if _on_cluster_invariant is not None:
                    await _on_cluster_invariant(
                        cluster, self._cluster_invariant_denial(cluster, invariant, instance_id)
                    )

            try:
                if _on_cluster_invariant is None:
                    report = await cluster.evaluate(state)
                else:
                    report = await cluster.evaluate(state, _on_invariant_violation=on_invariant_violation)
            except Exception as error:
                if _on_cluster_error is not None:
                    await _on_cluster_error(cluster, error)
                raise
            denial = self._cluster_denial(cluster, report, instance_id) if not report.passes else None
            try:
                record = self._cluster_record(ledger, cluster, report, decision_id=decision_id,
                                              instance_id=instance_id, caused_by=caused_by,
                                              reservation_id=_reservation_id, decision_point=decision_point)
                records.append(record)
                if denial is not None:
                    self._record_cluster_block(ledger, cluster, record, denial, decision_point=decision_point,
                                               decision_id=decision_id, instance_id=instance_id)
            except Exception as error:
                if _on_cluster_error is not None:
                    await _on_cluster_error(cluster, error)
                raise
            if denial is not None:
                raise denial
        return records

    async def reserve_decision(
        self,
        decision_point: str,
        candidate_input: Any,
        *,
        store: SQLiteClusterReservationStore,
        reservation_id: str,
        cluster_payloads: Mapping[str, Any],
        aggregate_state: Callable[[Cluster, Any, tuple[ClusterReservationItem, ...], Any], Awaitable[Any]],
        ledger: VerbaLedger,
        decision_id: str,
        instance_id: str | None = None,
        caused_by: str | None = None,
        recovery_authorities: Mapping[str, str] | None = None,
        enable_interventions: bool = False,
    ) -> ClusterReservation:
        """Check a decision and atomically reserve all its bound clusters.

        ``aggregate_state`` receives the cluster, candidate, existing reserved
        and committed items, and this action's proposed payload. It must include
        all capacity-consuming items and the proposal in the state it returns.
        Checks and ledger records can repeat under contention. Cluster
        invariant failures durably halt the cluster; failures enqueue an
        escalation. Explicitly enabled Pre-Node interventions are bounded by
        their fallback and recheck a fresh snapshot. After success, the
        application must commit or explicitly release the reservation.
        """
        clusters = self.clusters_for(decision_point)
        if not clusters:
            raise ValueError("A reservation requires a cluster-bound decision.")
        if not callable(aggregate_state):
            raise TypeError("aggregate_state must be callable.")
        if not isinstance(decision_id, str) or not decision_id.strip():
            raise ValueError("decision_id must be a non-empty string.")
        if not isinstance(enable_interventions, bool):
            raise TypeError("enable_interventions must be a bool.")
        if recovery_authorities is not None and not isinstance(recovery_authorities, Mapping):
            raise TypeError("recovery_authorities must map cluster names to authority IDs.")
        recovery_authorities = recovery_authorities or {}
        if set(recovery_authorities) - {cluster.name for cluster in clusters}:
            raise ValueError("recovery_authorities contains an unbound cluster.")
        approved_authorities = dict(self._authority_snapshot)
        for authority_id in recovery_authorities.values():
            if not isinstance(authority_id, str) or authority_id not in approved_authorities:
                raise ValueError(f"Unknown recovery authority {authority_id!r}.")

        terminal_authorities = dict(self._terminal_authority_snapshot)
        recovery: dict[tuple[str, str], GovernanceAuthority] = {}
        for cluster in clusters:
            for invariant in cluster.invariants:
                terminal = invariant.on_violation.name if invariant.on_violation else None
                if terminal is not None:
                    if terminal not in terminal_authorities:
                        raise ValueError(f"Terminal state {terminal!r} needs a declared authority.")
                    authority = terminal_authorities[terminal]
                else:
                    authority_id = recovery_authorities.get(cluster.name)
                    if authority_id is None:
                        raise ValueError(f"Cluster {cluster.name!r} needs an explicit recovery authority.")
                    authority = approved_authorities[authority_id]
                recovery[(cluster.name, invariant.name)] = authority

        async def halt(cluster: Cluster, denial: ClusterInvariantViolation) -> None:
            await store.halt(
                cluster, self.identity_key, decision_id=decision_id, invariant_name=denial.invariant_name,
                terminal_state_name=denial.terminal_state_name,
                authority=recovery[(cluster.name, denial.invariant_name)], reason=denial.reason,
            )

        def escalation_authorities(cluster: Cluster, denial: ClusterGateDenied) -> list[GovernanceAuthority]:
            authorities = [
                authority for cluster_name, node_name, authority in self._cluster_node_authority_snapshot
                if cluster_name == cluster.name
                and (denial.state_unavailable or node_name in denial.failed_pre_nodes)
            ]
            if denial.detected_states or not authorities:
                authorities.append(self.specification.approved_by)
            return list(dict.fromkeys(authorities))

        async def cluster_error(cluster: Cluster, error: Exception) -> None:
            denial = ClusterGateDenied(
                reason=f"Cluster {cluster.name!r} check or recording failed ({type(error).__name__}).",
                identity_key=self.identity_key.value, instance_id=instance_id,
                cluster_name=cluster.name, state_unavailable=True,
            )
            await store.escalate(cluster, self.identity_key, decision_id=decision_id,
                                 authorities=escalation_authorities(cluster, denial), reason=denial.reason)

        audit_gate_entries: dict[str, str] = {}

        async def check(snapshots: Mapping[str, tuple[ClusterReservationItem, ...]],
                        payloads: Mapping[str, Any]) -> None:
            audit_gate_entries.clear()
            states = {}
            for cluster in clusters:
                try:
                    states[cluster.name] = await aggregate_state(
                        cluster, candidate_input, snapshots[cluster.name], payloads[cluster.name]
                    )
                except Exception as error:
                    denial = ClusterGateDenied(
                        reason=f"Cluster {cluster.name!r} aggregate state provider failed ({type(error).__name__}).",
                        identity_key=self.identity_key.value, instance_id=instance_id,
                        cluster_name=cluster.name, state_unavailable=True,
                    )
                    await store.escalate(cluster, self.identity_key, decision_id=decision_id,
                                         authorities=escalation_authorities(cluster, denial), reason=denial.reason)
                    raise
            records = await self.check_decision(
                decision_point, candidate_input, ledger=ledger, decision_id=decision_id,
                instance_id=instance_id, caused_by=caused_by, cluster_states=states,
                _on_cluster_invariant=halt, _on_cluster_error=cluster_error,
                _reservation_id=reservation_id,
            )
            audit_gate_entries.update(
                (record.payload["cluster_name"], record.entry_id)
                for record in records if "cluster_name" in record.payload
            )

        attempts: dict[tuple[str, str], int] = {}
        while True:
            try:
                return await store.reserve(
                    clusters, self.identity_key, reservation_id, cluster_payloads, check,
                    decision_id=decision_id, _audit_gate_entries=audit_gate_entries,
                    _audit_caused_by=caused_by,
                )
            except _ClusterDecisionDenied as denial:
                cluster = next(cluster for cluster in clusters if cluster.name == denial.cluster_name)
                authorities = escalation_authorities(cluster, denial)
                nodes = [node for node in cluster.cluster_pre_nodes if node.name in denial.failed_pre_nodes]
                retry = (enable_interventions and not denial.state_unavailable and not denial.detected_states
                         and len(nodes) == len(denial.failed_pre_nodes) and bool(nodes)
                         and len(set(denial.failed_pre_nodes)) == len(denial.failed_pre_nodes)
                         and all(node.intervention is not None and node.fallback.on_failure == "INCREASE_DELTA"
                                 and attempts.get((cluster.name, node.name), 0) < node.fallback.max_retries
                                 for node in nodes))
                if not retry:
                    await store.escalate(cluster, self.identity_key, decision_id=decision_id,
                                         authorities=authorities, reason=denial.reason)
                    raise
                for node in nodes:
                    active_halt = await store.get_halt(cluster)
                    if active_halt is not None:
                        raise ClusterHalted(
                            reason=f"Cluster {cluster.name!r} is halted pending human re-enablement",
                            identity_key=self.identity_key.value, instance_id=instance_id,
                            cluster_name=cluster.name, halt_id=active_halt.halt_id,
                        )
                    attempts[(cluster.name, node.name)] = attempts.get((cluster.name, node.name), 0) + 1
                    intervention = node.intervention
                    if intervention is None:
                        raise RuntimeError(f"Cluster intervention {node.name!r} is unavailable.")
                    try:
                        result = await intervention(node.fallback.delta_factor)
                        if not isinstance(result, bool):
                            raise TypeError(f"Cluster intervention {node.name!r} must return a bool.")
                    except Exception as error:
                        await store.escalate(
                            cluster, self.identity_key, decision_id=decision_id, authorities=authorities,
                            reason=f"Cluster intervention {node.name!r} failed ({type(error).__name__}).",
                        )
                        raise
                    if not result:
                        await store.escalate(cluster, self.identity_key, decision_id=decision_id,
                                             authorities=authorities, reason=denial.reason)
                    try:
                        ledger.write(
                            LedgerEntryType.PRE_NODE, identity_key=self.identity_key.value,
                            cluster_key=cluster.cluster_key.value, instance_id=instance_id, decision_id=decision_id,
                            payload={"intervention": "cluster_retry", "primitive_name": node.name,
                                     "succeeded": result, "attempt": attempts[(cluster.name, node.name)]},
                        )
                    except Exception as error:
                        if result:
                            await store.escalate(
                                cluster, self.identity_key, decision_id=decision_id, authorities=authorities,
                                reason=f"Cluster intervention {node.name!r} recording failed ({type(error).__name__}).",
                            )
                        raise
                    if not result:
                        raise

    def record_action(self, decision_point: str, *, ledger: VerbaLedger, decision_id: str,
                      instance_id: str | None = None, reservation_id: str | None = None,
                      outcome: str | None = None, caused_by: str | None = None) -> LedgerEntry:
        """Record that the decision point's action ran (VerbaLedger.write_action),
        from the code path that ran it, so enforcement(decision_id) can show
        the gates held before it."""
        if decision_point not in self.decision_points:
            raise KeyError(f"No decision point {decision_point!r} in spec {self.specification.name!r}.")
        if reservation_id is not None and (not isinstance(reservation_id, str) or not reservation_id.strip()):
            raise ValueError("reservation_id must be a non-empty string.")
        if outcome is not None and outcome not in ("succeeded", "failed", "unknown"):
            raise ValueError("outcome must be succeeded, failed, or unknown.")
        if caused_by is not None and (not isinstance(caused_by, str) or not caused_by.strip()):
            raise ValueError("caused_by must be a non-empty ledger entry ID.")
        details = {}
        if reservation_id is not None:
            details["reservation_id"] = reservation_id
        if outcome is not None:
            details["outcome"] = outcome
        return ledger.write_action(identity_key=self.identity_key.value, action_name=decision_point,
                                   decision_id=decision_id, instance_id=instance_id, caused_by=caused_by,
                                   extra_payload=details)


def build_spec(
    source: str | Path | Mapping[str, Any],
    *,
    resolve: Resolver | Mapping[str, Callable[..., Any]] | None = None,
) -> BuiltSpec:
    """Check the spec and build it. Raises SpecError if check_spec() finds
    any error or anything still marked TODO; warnings do not block.

    `resolve` turns a `package.module:function` name into the function. By
    default it imports it; pass a dict (name -> function) or your own
    callable in tests or when the functions are not importable by name.
    """
    data = load_spec(source)
    blocking = [f for f in check_spec(data) if f.level in ("error", "todo")]
    if blocking:
        raise SpecError(blocking)
    if resolve is None:
        resolver: Resolver = _import_resolver
    elif isinstance(resolve, Mapping):
        mapping = resolve

        def resolver(ref: str) -> Callable[..., Any]:
            if ref not in mapping:
                raise SpecError([Finding("error", ref, "no function was given for this name.")])
            return mapping[ref]
    else:
        resolver = resolve

    authorities = {
        a["id"]: GovernanceAuthority(
            name=a["name"],
            escalation_contact=a["escalation_contact"],
            secondary_authorities=tuple(a.get("secondary_authorities") or ()),
            response_time_sla_seconds=a.get("response_time_sla_seconds"),
        )
        for a in data["authorities"]
    }
    terminals = {
        t["name"]: TerminalState(
            name=t["name"],
            description=t["description"],
            entry_conditions=tuple(t.get("entry_conditions") or ()),
            requires_human_authorised_transition=t.get("requires_human_authorised_transition", True),
        )
        for t in data.get("terminal_states") or []
    }
    invariants = {
        i["name"]: Invariant(
            name=i["name"],
            description=i["description"],
            rule=resolver(i["rule"]),
            scope=i.get("scope", "ALL_STATES"),
            cannot_be_bypassed=i.get("cannot_be_bypassed", True),
            on_violation=terminals.get(i["on_violation"]) if i.get("on_violation") else None,
        )
        for i in data.get("invariants") or []
    }
    pre_nodes: dict[str, PreNode] = {}
    terminal_for_gate: dict[str, str] = {}
    for p in data.get("pre_nodes") or []:
        fb = p.get("fallback") or {}
        pre_nodes[p["name"]] = PreNode(
            name=p["name"],
            description=p["description"],
            monitor=resolver(p["monitor"]),
            gamma_threshold=float((p.get("gamma") or {}).get("threshold", ROBUST_GAMMA_DEFAULT_THRESHOLD)),
            intervention=resolver(p["intervention"]) if p.get("intervention") else None,
            fallback=Fallback(
                on_failure=fb.get("on_failure", "INCREASE_DELTA"),
                delta_factor=float(fb.get("delta_factor", 1.5)),
                max_retries=int(fb.get("max_retries", 3)),
                on_max_retries=fb.get("on_max_retries", "AUTOMATION_DENIED"),
            ),
        )
        if p.get("on_denied"):
            terminal_for_gate[p["name"]] = p["on_denied"]
    for i in data.get("invariants") or []:
        if i.get("on_violation"):
            terminal_for_gate[i["name"]] = i["on_violation"]

    clusters = []
    for c in data.get("clusters") or []:
        members = tuple(IdentityKey(m) for m in c["constituents"])
        clusters.append(
            Cluster(
                name=c["name"],
                cluster_key=ClusterKey.from_constituents(members),
                constituents=members,
                cluster_inadmissible_states=tuple(
                    ClusterInadmissibleState(
                        s["name"], s["description"], s["signature"], s.get("note", ""),
                        detector=resolver(s["detector"]) if s.get("detector") else None,
                    )
                    for s in c.get("cluster_inadmissible_states") or []
                ),
                cluster_pre_nodes=tuple(
                    ClusterPreNode(
                        name=n["name"],
                        trigger_description=n["trigger_description"],
                        authority=authorities[n["authority"]].name,
                        intervention=resolver(n["intervention"]) if n.get("intervention") else None,
                        fallback=Fallback(
                            on_failure=(n.get("fallback") or {}).get("on_failure", "INCREASE_DELTA"),
                            delta_factor=float((n.get("fallback") or {}).get("delta_factor", 1.5)),
                            max_retries=(n.get("fallback") or {}).get("max_retries", 3),
                            on_max_retries=(n.get("fallback") or {}).get("on_max_retries", "AUTOMATION_DENIED"),
                        ),
                        monitor=resolver(n["monitor"]) if n.get("monitor") else None,
                        gamma_threshold=float(n.get("gamma_threshold", ROBUST_GAMMA_DEFAULT_THRESHOLD)),
                    )
                    for n in c.get("cluster_pre_nodes") or []
                ),
                invariants=tuple(invariants[n] for n in c.get("invariants") or []),
                membership_revision=c.get("membership_revision", 1),
                predecessor_cluster_key=c.get("predecessor_cluster_key"),
            )
        )

    spec = data["specification"]
    specification = Specification(
        name=spec["name"],
        version=str(spec["version"]),
        approved_by=authorities[spec["approved_by"]],
        pre_nodes=tuple(pre_nodes.values()),
        invariants=tuple(invariants.values()),
        terminal_states=tuple(terminals.values()),
    )
    return BuiltSpec(
        data=data,
        identity_key=IdentityKey(data["agent"]["identity_key"]),
        specification=specification,
        authorities=authorities,
        terminal_states=terminals,
        invariants=invariants,
        pre_nodes=pre_nodes,
        allowed_states=tuple(
            AllowedState(s["name"], s["description"], s["measurement"], tuple(s.get("validity_conditions") or ()))
            for s in data.get("allowed_states") or []
        ),
        inadmissible_states=tuple(
            InadmissibleState(s["name"], s["description"], s["signature"], s.get("energy_gap_proxy"))
            for s in data.get("inadmissible_states") or []
        ),
        clusters=tuple(clusters),
        decision_points={dp["id"]: tuple(dp["gated_by"]) for dp in data["decision_points"]},
        terminal_for_gate=terminal_for_gate,
        cluster_decision_points={dp["id"]: tuple(dp.get("cluster_gates") or ()) for dp in data["decision_points"]},
        _authority_snapshot=tuple(authorities.items()),
        _terminal_authority_snapshot=tuple(
            (terminal["name"], authorities[terminal["authority"]])
            for terminal in data.get("terminal_states") or []
        ),
        _cluster_node_authority_snapshot=tuple(
            (cluster["name"], node["name"], authorities[node["authority"]])
            for cluster in data.get("clusters") or []
            for node in cluster.get("cluster_pre_nodes") or []
        ),
    )


# ---------------------------------------------------------------------------
# Explaining
# ---------------------------------------------------------------------------


def explain(topic: str) -> str:
    """Plain-language explanation of a construct (e.g. 'invariant'), a
    decision-point kind, a drift class ('DC-E1') or a stabilisation operator
    ('SO-1')."""
    key = topic.strip()
    lower = key.lower().replace("-", "_").replace(" ", "_")
    if lower in ("prenode", "pre_nodes"):
        lower = "pre_node"
    if lower.endswith("s") and lower[:-1] in CONSTRUCTS:
        lower = lower[:-1]
    if lower in CONSTRUCTS:
        c = CONSTRUCTS[lower]
        return f"{c['title']}\n\n{c['what']}\n\nWhen: {c['when']}\n\nIn vsl_core: {c['vsl_core']}"
    if lower in DECISION_POINT_KINDS:
        return f"Decision point kind '{lower}'\n\n{DECISION_POINT_KINDS[lower]}"
    upper = key.upper().replace("SO-8B", "SO-8b")
    drift_classes = load_drift_classes()
    if upper in drift_classes:
        dc = drift_classes[upper]
        lines = [
            f"{dc.code} {dc.name} (Tier {dc.tier}, {dc.category})",
            "",
            dc.operational_definition,
            "",
            f"Primary stabilisation operator: {dc.primary_so}",
        ]
        if dc.contraindications:
            lines.append(f"Contraindications: {dc.contraindications}")
        if dc.tier == "D":
            lines.append("Tier D: a gate can limit this drift, not prevent it; pair it with human oversight.")
        return "\n".join(lines)
    operators = load_stabilisation_operators()
    if upper in operators:
        so = operators[upper]
        lines = [f"{so.code} {so.name}", "", so.proposed_function, "", f"Targets: {', '.join(so.primary_dc_targets)}"]
        if so.contraindicated_on:
            lines.append(f"Never on: {', '.join(so.contraindicated_on)}")
        return "\n".join(lines)
    topics = ", ".join(sorted(CONSTRUCTS))
    raise KeyError(f"Nothing to explain for {topic!r}. Try one of: {topics}; a decision-point kind; DC-E1; SO-1.")


from ._schema import schema  # noqa: E402  (needs the tables above)
from .generate import GeneratedFile, generate, spec_sha256  # noqa: E402
from .packs import pack_files, pack_names  # noqa: E402

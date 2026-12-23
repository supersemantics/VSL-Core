"""The JSON Schema for a governance spec, built from the same tables the
checker and `explain` use, and from the drift catalog, so the editor's
completion and hover text can never disagree with the package.

`python -m vsl_core.spec schema` prints it; `python -m vsl_core.spec new`
writes it next to the template. The schema helps people fill the file; the
authority on whether a spec is right is check_spec(), which also checks
cross-references the schema cannot (a gate name that does not exist, a
stabilisation operator contraindicated on the drift class it is paired with).
"""

from __future__ import annotations

from typing import Any

from ..catalog.loader import load_drift_classes, load_stabilisation_operators
from ..metrics import (
    ROBUST_GAMMA_DEFAULT_THRESHOLD,
    ROBUST_GAMMA_HIGH_STAKES_THRESHOLD,
)

SCHEMA_ID = "https://raw.githubusercontent.com/supersemantics/VSL-Core/main/docs/governance-spec/vsl-governance.schema.json"


def _c(key: str) -> str:
    from . import CONSTRUCTS

    c = CONSTRUCTS[key]
    return f"{c['what']}\n\nWhen: {c['when']}\n\nIn vsl_core: {c['vsl_core']}"


def _text(description: str, **extra: Any) -> dict[str, Any]:
    return {"type": "string", "description": description, **extra}


def _callable(description: str) -> dict[str, Any]:
    return {
        "type": "string",
        "description": description + " Written as package.module:function by a developer; leave 'TODO: ...' "
        "until the function exists.",
        "pattern": r"^(TODO.*|[A-Za-z_][\w.]*:[A-Za-z_]\w*)$",
    }


def _list(items: dict[str, Any], description: str) -> dict[str, Any]:
    return {"type": "array", "description": description, "items": items}


def schema() -> dict[str, Any]:
    """The JSON Schema (draft 2020-12) for vsl-governance.yaml."""
    from . import DECISION_POINT_KINDS, FALLBACK_ON_FAILURE, LEDGER_STORES, SPEC_FORMAT, STATUSES

    drift_classes = load_drift_classes()
    operators = load_stabilisation_operators()
    dc_codes = {
        "type": "string",
        "description": "A drift class code from the catalog (vsl_core.catalog). Hover a value for its definition.",
        "oneOf": [
            {
                "const": dc.code,
                "title": f"{dc.code} {dc.name}",
                "description": f"{dc.code} {dc.name} (Tier {dc.tier}, {dc.category}). {dc.operational_definition} "
                f"Primary operator: {dc.primary_so}.",
            }
            for dc in drift_classes.values()
        ],
    }
    so_codes = {
        "type": "string",
        "description": "A stabilisation operator code (SO-1 ... SO-9, SO-8b).",
        "oneOf": [
            {
                "const": so.code,
                "title": f"{so.code} {so.name}",
                "description": f"{so.code} {so.name}. {so.proposed_function}",
            }
            for so in operators.values()
        ],
    }
    fallback = {
        "type": "object",
        "description": _c("fallback"),
        "additionalProperties": False,
        "properties": {
            "on_failure": {
                "enum": list(FALLBACK_ON_FAILURE),
                "default": "INCREASE_DELTA",
                "description": "INCREASE_DELTA: widen the safety margin by delta_factor and check again. "
                "AUTOMATION_DENIED: deny at the first failure.",
            },
            "delta_factor": {"type": "number", "exclusiveMinimum": 0, "default": 1.5,
                             "description": "How much each retry widens the margin."},
            "max_retries": {"type": "integer", "minimum": 0, "default": 3,
                            "description": "Retries before the action is denied."},
            "on_max_retries": {"enum": ["AUTOMATION_DENIED"], "default": "AUTOMATION_DENIED",
                               "description": "After the last retry the action does not happen."},
        },
    }
    gate_name = {"type": "string", "description": "The name of an Invariant or a Pre-Node in this spec."}
    references = _list({"type": "string"}, "Where this comes from: requirement ids, Jira or Azure DevOps keys, "
                       "policy sections (e.g. BR-4, CLM-123, FIN-POL-12 s3). Carried into generated code and tests.")
    examples = _list(
        {
            "type": "object",
            "required": ["given", "expect"],
            "additionalProperties": False,
            "properties": {
                "given": {"type": "object", "description": "The input the gate receives, as the agent's code will "
                          "pass it (e.g. {amount: 2001, policy_active: true})."},
                "expect": {"enum": ["allow", "deny"], "description": "What the gate must decide for this input."},
                "note": _text("Why, in business terms (e.g. 'one dollar over the cap')."),
            },
        },
        "Acceptance examples, written by the business: inputs this gate must allow and must deny. They become "
        "generated tests, so whoever implements the rule (a developer or an AI builder) must make them pass. "
        "Give at least one allow and one deny, ideally on both sides of every limit.",
    )

    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SCHEMA_ID,
        "title": "VSL governance spec",
        "description": "What an agent may do, what guards each risky action, the thresholds, and who is "
        "accountable. Fill it in an editor, with an AI assistant (SKILL.md), or by hand; then run "
        "`python -m vsl_core.spec check` on it.",
        "type": "object",
        "required": ["spec_format", "specification", "agent", "authorities", "decision_points"],
        "additionalProperties": False,
        "properties": {
            "spec_format": {"const": SPEC_FORMAT, "description": "The template format version. Leave as is."},
            "specification": {
                "type": "object",
                "description": _c("specification"),
                "required": ["name", "version", "summary", "owner", "approved_by"],
                "additionalProperties": False,
                "properties": {
                    "name": _text("Short, stable name for this spec, e.g. refund-agent-governance."),
                    "version": _text("Version of this spec (e.g. 0.1.0). Every approved change is a new version.",
                                     pattern=r"^(TODO.*|\d+\.\d+\.\d+.*)$"),
                    "summary": _text("One or two sentences a non-developer can read: what this spec governs."),
                    "owner": _text("The person or team who maintains this spec."),
                    "status": {"enum": list(STATUSES), "default": "draft",
                               "description": "draft -> proposed -> approved -> active -> retired."},
                    "approved_by": _text("The id of the authority (in authorities) that approves this spec."),
                    "proofing": {
                        "type": "object",
                        "description": "Needed from status 'approved': what the spec was checked against before "
                        "activation (vsl_core.governance.Proofing) and the escalation path it is bound to "
                        "(Binding).",
                        "additionalProperties": False,
                        "properties": {
                            "verified_against": _text("The authoritative record the rules were checked against, "
                                                      "e.g. 'Refund policy FIN-POL-12 rev 4'."),
                            "escalation_path": _text("Who is called, in order, when a Terminal State is reached."),
                        },
                    },
                    "change_summary": _text("What changed from the previous version, and why."),
                },
            },
            "agent": {
                "type": "object",
                "description": _c("agent"),
                "required": ["identity_key", "purpose"],
                "additionalProperties": False,
                "properties": {
                    "identity_key": _text("Stable identifier written on every ledger record, e.g. refund-agent."),
                    "purpose": _text("What the agent is for, in one or two sentences."),
                    "framework": _text("The agent framework or runtime (informational): langgraph, openai-agents, "
                                       "plain-python, ros2, ..."),
                    "in_scope": _list({"type": "string"}, "What the agent is allowed to do."),
                    "out_of_scope": _list({"type": "string"}, "What the agent must never do. Each line is a "
                                          "candidate Invariant."),
                },
            },
            "authorities": _list(
                {
                    "type": "object",
                    "required": ["id", "name", "escalation_contact"],
                    "additionalProperties": False,
                    "properties": {
                        "id": _text("Short id used elsewhere in this spec, e.g. finance-ops."),
                        "name": _text("The role or body, e.g. 'Finance Operations'."),
                        "escalation_contact": _text("A role mailbox or on-call alias, not a personal address."),
                        "secondary_authorities": _list({"type": "string"}, "Backups if the first does not answer."),
                        "response_time_sla_seconds": {"type": "number", "exclusiveMinimum": 0,
                                                      "description": "How fast they must answer, in seconds."},
                    },
                },
                _c("authority"),
            ),
            "decision_points": _list(
                {
                    "type": "object",
                    "required": ["id", "description", "kind", "gated_by"],
                    "additionalProperties": False,
                    "properties": {
                        "id": _text("Short id for the action, e.g. issue_refund."),
                        "description": _text("What the agent does here, in business terms."),
                        "kind": {
                            "description": "Why this action needs a gate.",
                            "oneOf": [{"const": k, "description": v} for k, v in DECISION_POINT_KINDS.items()],
                        },
                        "stakes": {
                            "enum": ["standard", "high"],
                            "default": "standard",
                            "description": f"high for payments, medical and legal actions: their Pre-Nodes should "
                            f"use a Gamma threshold of {ROBUST_GAMMA_HIGH_STAKES_THRESHOLD}.",
                        },
                        "gated_by": _list(gate_name, "The gates checked, in order, immediately before the action."),
                        "cluster_gates": {
                            **_list({"type": "string"}, "Named clusters whose aggregate rules must also pass."),
                            "uniqueItems": True,
                        },
                        "cluster_examples": _list(
                            {
                                "type": "object",
                                "required": ["given", "cluster_states", "expect"],
                                "additionalProperties": False,
                                "properties": {
                                    "given": {"type": "object", "description": "The action candidate."},
                                    "cluster_states": {
                                        "type": "object", "additionalProperties": {"type": "object"},
                                        "description": "Aggregate snapshots keyed by each bound cluster name.",
                                    },
                                    "expect": {"enum": ["allow", "deny"]},
                                    "note": _text("Why the complete decision should allow or deny."),
                                },
                            },
                            "Acceptance examples for the individual and cluster gates together.",
                        ),
                        "records_action": {"type": "boolean", "default": True,
                                           "description": "Write an action record after the action runs "
                                           "(VerbaLedger.write_action), so enforcement() can show the gates "
                                           "ran first."},
                        "references": references,
                    },
                },
                _c("decision_point"),
            ),
            "allowed_states": _list(
                {
                    "type": "object",
                    "required": ["name", "description", "measurement"],
                    "additionalProperties": False,
                    "properties": {
                        "name": _text("Name of the state."),
                        "description": _text("What is true in this state."),
                        "measurement": _text("How you would measure that it holds."),
                        "validity_conditions": _list({"type": "string"}, "Conditions that keep it valid."),
                    },
                },
                _c("allowed_state"),
            ),
            "inadmissible_states": _list(
                {
                    "type": "object",
                    "required": ["name", "description", "signature"],
                    "additionalProperties": False,
                    "properties": {
                        "name": _text("Name of the state."),
                        "description": _text("What has gone wrong."),
                        "signature": _text("What you would observe if it happened."),
                        "energy_gap_proxy": _text("Optional: a measurable stand-in for how far the agent is "
                                                  "from this state."),
                        "drift_classes": _list(dc_codes, "Drift classes this state is an instance of."),
                    },
                },
                _c("inadmissible_state"),
            ),
            "terminal_states": _list(
                {
                    "type": "object",
                    "required": ["name", "description", "authority"],
                    "additionalProperties": False,
                    "properties": {
                        "name": _text("Name of the state, e.g. 'Refund Blocked'."),
                        "description": _text("What happened and what a reviewer must decide."),
                        "entry_conditions": _list({"type": "string"}, "How the agent gets here."),
                        "requires_human_authorised_transition": {
                            "type": "boolean", "default": True,
                            "description": "Leave true: only a named person can release the agent.",
                        },
                        "authority": _text("The id of the authority that can release the agent."),
                        "references": references,
                    },
                },
                _c("terminal_state"),
            ),
            "invariants": _list(
                {
                    "type": "object",
                    "required": ["name", "description", "rule_in_plain_language", "rule"],
                    "additionalProperties": False,
                    "properties": {
                        "name": _text("Unique gate name, e.g. refund-cap."),
                        "description": _text("Why this rule exists."),
                        "rule_in_plain_language": _text("The rule as the business states it, testable as yes/no: "
                                                        "'A refund is never more than $500.'"),
                        "rule": _callable("The async function (candidate_input) -> bool that returns True when "
                                          "the rule holds."),
                        "scope": _text("Where it applies. Default ALL_STATES.", default="ALL_STATES"),
                        "cannot_be_bypassed": {"type": "boolean", "default": True,
                                               "description": "Leave true; a bypassable rule is a Pre-Node."},
                        "on_violation": _text("The Terminal State a violation enters."),
                        "examples": examples,
                        "references": references,
                    },
                },
                _c("invariant"),
            ),
            "pre_nodes": _list(
                {
                    "type": "object",
                    "required": ["name", "description", "check_in_plain_language", "monitor", "gamma"],
                    "additionalProperties": False,
                    "properties": {
                        "name": _text("Unique gate name, e.g. refund-within-history."),
                        "description": _text("Why this check exists."),
                        "check_in_plain_language": _text("What is scored, in business terms: 'How far this "
                                                         "refund is within the customer's usual range.'"),
                        "monitor": _callable("The async function (candidate_input) -> GammaEstimate."),
                        "gamma": {
                            "type": "object",
                            "description": _c("gamma"),
                            "required": ["how_computed", "break_even", "threshold"],
                            "additionalProperties": False,
                            "properties": {
                                "how_computed": _text("The ratio, e.g. 'policy limit / requested amount'."),
                                "break_even": _text("What a score of exactly 1.0 means."),
                                "encoding": {"enum": ["ratio", "judge_score", "pass_fail", "other"],
                                             "default": "ratio",
                                             "description": "pass_fail means a yes/no rule written as a "
                                             "score: consider an Invariant."},
                                "threshold": {
                                    "type": "number",
                                    "exclusiveMinimum": 1.0,
                                    "default": ROBUST_GAMMA_DEFAULT_THRESHOLD,
                                    "description": f"The bar gamma_hat must beat. {ROBUST_GAMMA_DEFAULT_THRESHOLD} "
                                    f"by default, {ROBUST_GAMMA_HIGH_STAKES_THRESHOLD} for payments, medical and "
                                    f"legal actions, never 1.0 or less.",
                                },
                            },
                        },
                        "fallback": fallback,
                        "intervention": _callable("Optional: async (delta_factor) -> bool, run before a retry. "
                                                  + _c("intervention")),
                        "on_denied": _text("Optional: the Terminal State to record when the action is denied."),
                        "examples": examples,
                        "references": references,
                    },
                },
                _c("pre_node"),
            ),
            "drift_prevention": _list(
                {
                    "type": "object",
                    "required": ["id", "risk", "drift_class", "enforce_as", "enforced_by"],
                    "additionalProperties": False,
                    "properties": {
                        "id": _text("Short id for the rule, e.g. DP-1."),
                        "risk": _text("How this agent could go wrong, in business terms."),
                        "drift_class": dc_codes,
                        "enforce_as": {
                            "enum": ["invariant", "pre_node"],
                            "description": "invariant when the drift shows up as a yes/no breach that must always "
                            "stop the action; pre_node when it shows up as a degree you can score, with a margin "
                            "and retries.",
                        },
                        "enforced_by": gate_name,
                        "stabilisation_operator": so_codes,
                        "rationale": _text("Why this construct and this operator."),
                        "references": references,
                    },
                },
                _c("drift_prevention"),
            ),
            "thresholds": _list(
                {
                    "type": "object",
                    "required": ["name", "value", "rationale"],
                    "additionalProperties": False,
                    "properties": {
                        "name": _text("Name of the number, e.g. refund_cap_usd."),
                        "value": {"type": "number", "description": "The value."},
                        "unit": _text("Unit: USD, per_hour, nats, gamma, ..."),
                        "applies_to": _list(gate_name, "The gates that use it."),
                        "rationale": _text("Where the number comes from: a policy, a regulation, a measurement."),
                        "references": references,
                    },
                },
                _c("threshold"),
            ),
            "handovers": _list(
                {
                    "type": "object",
                    "required": ["to", "decision_point", "receiver_gate"],
                    "additionalProperties": False,
                    "properties": {
                        "to": _text("The receiving agent's identity key."),
                        "decision_point": _text("The id of the decision point that hands over."),
                        "receiver_gate": _text("The gate the receiver runs before it acts (in its own spec)."),
                        "reason": _text("Why the work is handed over."),
                    },
                },
                _c("handover"),
            ),
            "clusters": _list(
                {
                    "type": "object",
                    "required": ["name", "constituents"],
                    "additionalProperties": False,
                    "properties": {
                        "name": _text("Name of the cluster."),
                        "constituents": {
                            **_list({"type": "string", "pattern": r"\S"},
                                    "Distinct, non-empty identity keys of the agents governed together."),
                            "minItems": 2, "uniqueItems": True,
                        },
                        "membership_revision": {
                            "type": "integer", "minimum": 1, "default": 1,
                            "description": "Membership snapshot revision, incremented on each membership change.",
                        },
                        "predecessor_cluster_key": _text(
                            "Previous membership key; required after revision 1. History is maintained by the caller.",
                            pattern=r"\S",
                        ),
                        "cluster_pre_nodes": _list(
                            {
                                "type": "object",
                                "required": ["name", "trigger_description", "authority"],
                                "additionalProperties": False,
                                "properties": {
                                    "name": _text("Name."),
                                    "trigger_description": _text("The aggregate signal that fires it."),
                                    "authority": _text("The id of the authority it escalates to."),
                                    "intervention": _callable("Optional intervention."),
                                    "fallback": fallback,
                                    "monitor": _callable("Optional async aggregate monitor returning a GammaEstimate."),
                                    "gamma_threshold": {
                                        "type": "number", "exclusiveMinimum": 1,
                                        "default": ROBUST_GAMMA_DEFAULT_THRESHOLD,
                                        "description": "Robust Gamma threshold for explicit cluster evaluation.",
                                    },
                                    "examples": examples,
                                },
                            },
                            "Checks on the cluster as a whole.",
                        ),
                        "cluster_inadmissible_states": _list(
                            {
                                "type": "object",
                                "required": ["name", "description", "signature"],
                                "additionalProperties": False,
                                "properties": {
                                    "name": _text("Name."),
                                    "description": _text("What has gone wrong in aggregate."),
                                    "signature": _text("What you would observe."),
                                    "note": _text("Anything a reader must not miss."),
                                    "detector": _callable(
                                        "Optional async detector returning true when this state is present."
                                    ),
                                    "examples": examples,
                                },
                            },
                            "States the cluster must not reach even when every agent passes its own gates.",
                        ),
                        "invariants": _list(gate_name, "Invariants (from this spec) that apply cluster-wide."),
                        "examples": examples,
                    },
                },
                _c("cluster"),
            ),
            "ledger": {
                "type": "object",
                "description": _c("ledger"),
                "required": ["store"],
                "additionalProperties": False,
                "properties": {
                    "store": {"enum": list(LEDGER_STORES),
                              "description": "in_memory (tests only), jsonl (a file), immudb (a verified store)."},
                    "path": _text("File path or database location for jsonl and immudb."),
                    "record_gate_decisions": {"type": "boolean", "default": True},
                    "record_actions": {"type": "boolean", "default": True},
                    "record_handovers": {"type": "boolean", "default": True},
                    "audit_max_monitor_gap_seconds": {
                        "type": "number", "exclusiveMinimum": 0,
                        "description": "Longest allowed gap between monitoring records for audit(). No universal "
                        "default: it depends on how fast this agent's drift can develop.",
                    },
                },
            },
            "re_enablement": {
                "type": "object",
                "description": _c("re_enablement"),
                "additionalProperties": False,
                "properties": {
                    "authority": _text("The id of the authority that can re-enable the agent."),
                    "evidence_required": _list(
                        {"enum": ["root_cause_analysis", "specification_update_proposal"]},
                        "Always both: vsl_core.identity.Evidence requires them.",
                    ),
                    "notes": _text("Anything the reviewer must check before re-enabling."),
                },
            },
            "open_questions": _list({"type": "string"}, "Questions still to answer. Each one is reported by "
                                    "check as TODO, so a spec with open questions cannot be built."),
        },
    }

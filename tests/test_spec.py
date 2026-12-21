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

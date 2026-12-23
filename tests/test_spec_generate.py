"""Generated gates and tests, and the instruction packs for AI builders.

The TypeScript and Deno output was verified against @supersemantics/vsl-core
0.3.0 (vitest, tsc --strict, deno test); these tests pin the Python side and
the shape of what is generated, without Node or Deno."""

import copy
import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from vsl_core.spec import check_spec, generate, pack_files, pack_names, spec_sha256
from vsl_core.spec.__main__ import main as cli
from vsl_core.spec.packs import AUTHOR_PACKS, BUILD_PACKS, reference_text

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_DIR = ROOT / "examples" / "governance-spec"
EXAMPLE = EXAMPLE_DIR / "refund-agent.yaml"


def example() -> dict:
    return yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))


# --- examples in the spec ---------------------------------------------------


def test_gate_without_examples_warns_in_draft_and_blocks_when_approved():
    data = example()
    del data["invariants"][0]["examples"]
    (finding,) = check_spec(data)
    assert finding.level == "warning" and finding.path == "invariants[0].examples"
    data["specification"]["status"] = "approved"
    assert [f.level for f in check_spec(data)] == ["error"]


def test_examples_must_pin_both_sides():
    data = example()
    data["invariants"][1]["examples"] = [{"given": {"to": "a", "ticket_email": "a"}, "expect": "allow"}]
    (finding,) = check_spec(data)
    assert finding.level == "warning" and "opposite" in finding.message


def test_malformed_examples_are_errors():
    data = example()
    data["pre_nodes"][0]["examples"] = [{"given": "amount 60", "expect": "yes"}]
    assert {f.path for f in check_spec(data)} == {"pre_nodes[0].examples[0].given"}
    data["pre_nodes"][0]["examples"][0]["given"] = {"amount": 60}
    assert {f.path for f in check_spec(data)} == {"pre_nodes[0].examples[0].expect"}


def test_misspelt_keys_are_errors():
    data = example()
    data["invariants"][0]["exmaples"] = data["invariants"][0].pop("examples")
    data["agent"]["purpos"] = "x"
    paths = {f.path for f in check_spec(data) if f.level == "error"}
    assert {"invariants[0].exmaples", "agent.purpos"} <= paths


# --- generate ---------------------------------------------------------------


@pytest.mark.parametrize("target", ["typescript", "deno"])
@pytest.mark.parametrize("kind", ["monitor", "detector"])
def test_generation_rejects_unsupported_executable_cluster_rules(target, kind):
    data = example()
    cluster = data["clusters"][0]
    if kind == "monitor":
        cluster["cluster_pre_nodes"][0]["monitor"] = "refund_rules:aggregate_monitor"
    else:
        cluster["cluster_inadmissible_states"][0]["detector"] = "refund_rules:aggregate_detector"
    assert check_spec(data) == []
    with pytest.raises(ValueError, match="does not yet support executable cluster"):
        generate(data, target)


@pytest.mark.parametrize("target", ["typescript", "deno"])
def test_generation_rejects_cluster_bound_decisions(target):
    data = example()
    data["decision_points"][0]["cluster_gates"] = ["support-refunds-desk"]
    cluster = data["clusters"][0]
    cluster["cluster_pre_nodes"] = []
    cluster["cluster_inadmissible_states"] = []
    assert check_spec(data) == []
    with pytest.raises(ValueError, match="does not yet support cluster-bound"):
        generate(data, target)


@pytest.mark.parametrize("target", ["typescript", "deno"])
@pytest.mark.parametrize("kind", ["intervention", "examples"])
def test_typescript_generation_does_not_silently_drop_cluster_features(target, kind):
    data = example()
    cluster = data["clusters"][0]
    if kind == "intervention":
        cluster["cluster_pre_nodes"][0]["intervention"] = "refund_rules:improve"
    else:
        cluster["cluster_pre_nodes"] = []
        cluster["cluster_inadmissible_states"] = []
        cluster["examples"] = [{"given": {"amount": 1}, "expect": "allow"}]
    with pytest.raises(ValueError, match="does not yet support executable cluster"):
        generate(data, target)


def test_generate_cli_reports_unsupported_cluster_rules(tmp_path, capsys):
    data = example()
    data["clusters"][0]["cluster_pre_nodes"][0]["monitor"] = "refund_rules:aggregate_monitor"
    path = tmp_path / "spec.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    assert cli(["generate", str(path), "--target", "typescript", "--out", str(tmp_path / "out")]) == 1
    assert "does not yet support executable cluster" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def cluster_example():
    data = example()
    cluster = data["clusters"][0]
    node = cluster["cluster_pre_nodes"][0]
    state = cluster["cluster_inadmissible_states"][0]
    node.update(
        monitor="cluster_rules:headroom", intervention="cluster_rules:intervene",
        examples=[{"given": {"gamma": 2.0}, "expect": "allow"}, {"given": {"gamma": 0.9}, "expect": "deny"}],
    )
    state.update(
        detector="cluster_rules:exceeded",
        examples=[{"given": {"exceeded": False}, "expect": "allow"},
                  {"given": {"exceeded": True}, "expect": "deny"}],
    )
    good = {"amount": 100, "gamma": 2.0, "exceeded": False}
    bad = {"amount": 100, "gamma": 2.0, "exceeded": True}
    cluster["examples"] = [{"given": good, "expect": "allow"}, {"given": bad, "expect": "deny"}]
    data["decision_points"][0]["cluster_gates"] = [cluster["name"]]
    data["decision_points"][0]["cluster_examples"] = [
        {"given": {"amount": 20, "customer_history": [100]}, "cluster_states": {cluster["name"]: good},
         "expect": "allow"},
        {"given": {"amount": 20, "customer_history": [100]}, "cluster_states": {cluster["name"]: bad},
         "expect": "deny"},
    ]
    return data


@pytest.mark.parametrize("change,path", [
    (lambda data: data["decision_points"][0]["cluster_examples"][0].update(cluster_states={}),
     "decision_points[0].cluster_examples[0].cluster_states"),
    (lambda data: data["clusters"][0]["cluster_pre_nodes"][0]["examples"][0].update(expect="yes"),
     "clusters[0].cluster_pre_nodes[0].examples[0].expect"),
    (lambda data: data["clusters"][0]["cluster_inadmissible_states"][0].pop("detector"),
     "clusters[0].cluster_inadmissible_states[0].examples"),
])
def test_cluster_acceptance_examples_are_validated(change, path):
    data = cluster_example()
    change(data)
    assert any(f.level == "error" and f.path == path for f in check_spec(data))


def test_cluster_examples_match_published_schema():
    jsonschema = pytest.importorskip("jsonschema")
    schema_path = ROOT / "docs" / "governance-spec" / "vsl-governance.schema.json"
    published = json.loads(schema_path.read_text(encoding="utf-8"))
    data = cluster_example()
    jsonschema.validate(data, published)
    data["decision_points"][0]["cluster_examples"][0]["cluster_states"]["support-refunds-desk"] = []
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, published)


def test_python_cluster_generation_runs_acceptance_examples_and_detects_broken_rules(tmp_path, capsys):
    data = cluster_example()
    assert check_spec(data) == []
    spec = tmp_path / "spec.yaml"
    spec.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    out = tmp_path / "governance"
    out.mkdir()
    (out / "refund_rules.py").write_text((EXAMPLE_DIR / "refund_rules.py").read_text(encoding="utf-8"),
                                         encoding="utf-8")
    assert cli(["generate", str(spec), "--target", "python", "--out", str(out)]) == 0
    stub = out / "cluster_rules.py"
    assert "async def headroom(" in stub.read_text(encoding="utf-8")
    assert "async def exceeded(" in stub.read_text(encoding="utf-8")
    assert "async def intervene(delta_factor: float)" in stub.read_text(encoding="utf-8")
    assert "detectors return True when input is missing" in stub.read_text(encoding="utf-8")
    stub.write_text(
        "from vsl_core import GammaEstimate\n"
        "async def headroom(state): return GammaEstimate(gamma_hat=state['gamma'])\n"
        "async def exceeded(state): return state['exceeded']\n"
        "async def intervene(delta_factor): return True\n", encoding="utf-8",
    )
    assert cli(["generate", str(spec), "--target", "python", "--out", str(out), "--check"]) == 0
    (out / "test_cluster_runtime.py").write_text(
        "import asyncio\n"
        "from governance_generated import load, CLUSTER_DECISION_POINTS\n"
        "from vsl_core import SQLiteClusterReservationStore, VerbaLedger\n"
        "def test_generated_binding_can_reserve_and_audit(tmp_path):\n"
        "    async def run():\n"
        "        built = load()\n"
        "        assert CLUSTER_DECISION_POINTS['issue_refund'] == ['support-refunds-desk']\n"
        "        store = SQLiteClusterReservationStore(tmp_path / 'cluster.db')\n"
        "        async def aggregate(cluster, candidate, existing, proposed):\n"
        "            return {'amount': 100, 'gamma': 2.0, 'exceeded': False}\n"
        "        reservation = await built.reserve_decision('issue_refund', {'amount': 20, "
        "'customer_history': [100]}, store=store, reservation_id='r1', "
        "cluster_payloads={'support-refunds-desk': 20}, aggregate_state=aggregate, "
        "ledger=VerbaLedger(), decision_id='d1')\n"
        "        event, = await store.audit_events(reservation.reservation_id)\n"
        "        assert event.gate_entry_id and event.decision_id == 'd1'\n"
        "        await store.commit(reservation.reservation_id)\n"
        "    asyncio.run(run())\n", encoding="utf-8",
    )
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(out)]
    passed = subprocess.run(command, capture_output=True, text=True, env=env, cwd=tmp_path)
    assert passed.returncode == 0, passed.stdout + passed.stderr
    assert "23 passed" in passed.stdout
    stub.write_text(stub.read_text(encoding="utf-8").replace("return state['exceeded']", "return False"),
                    encoding="utf-8")
    failed = subprocess.run(command, capture_output=True, text=True, env=env, cwd=tmp_path)
    assert failed.returncode == 1 and "deny" in failed.stdout
    assert "missing:" not in capsys.readouterr().out
    stub.write_text(stub.read_text(encoding="utf-8").replace("async def exceeded(", "async def other("),
                    encoding="utf-8")
    assert cli(["generate", str(spec), "--target", "python", "--out", str(out), "--check"]) == 1
    assert "missing: exceeded" in capsys.readouterr().out


def test_generated_cluster_decisions_require_acceptance_examples(tmp_path):
    data = cluster_example()
    del data["decision_points"][0]["cluster_examples"]
    spec = tmp_path / "spec.yaml"
    spec.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    out = tmp_path / "governance"
    out.mkdir()
    (out / "refund_rules.py").write_text((EXAMPLE_DIR / "refund_rules.py").read_text(encoding="utf-8"),
                                         encoding="utf-8")
    (out / "cluster_rules.py").write_text(
        "from vsl_core import GammaEstimate\n"
        "async def headroom(state): return GammaEstimate(gamma_hat=state['gamma'])\n"
        "async def exceeded(state): return state['exceeded']\n"
        "async def intervene(delta_factor): return True\n", encoding="utf-8",
    )
    assert cli(["generate", str(spec), "--target", "python", "--out", str(out)]) == 0
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(out),
         "-k", "bound_decisions_have_cluster_examples"],
        capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT / "src")}, cwd=tmp_path,
    )
    assert result.returncode == 1 and "add cluster_examples" in result.stdout


def test_generated_cluster_decision_examples_require_cluster_denial(tmp_path):
    data = cluster_example()
    data["decision_points"][0]["cluster_examples"][1]["given"]["amount"] = 9999
    spec = tmp_path / "spec.yaml"
    spec.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    out = tmp_path / "governance"
    out.mkdir()
    (out / "refund_rules.py").write_text((EXAMPLE_DIR / "refund_rules.py").read_text(encoding="utf-8"),
                                         encoding="utf-8")
    (out / "cluster_rules.py").write_text(
        "from vsl_core import GammaEstimate\n"
        "async def headroom(state): return GammaEstimate(gamma_hat=state['gamma'])\n"
        "async def exceeded(state): return state['exceeded']\n"
        "async def intervene(delta_factor): return True\n", encoding="utf-8",
    )
    assert cli(["generate", str(spec), "--target", "python", "--out", str(out)]) == 0
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(out)],
        capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT / "src")}, cwd=tmp_path,
    )
    assert result.returncode == 1 and "InvariantViolation" in result.stdout


def test_python_generation_rejects_conflicting_cluster_callable_signatures():
    data = cluster_example()
    data["clusters"][0]["cluster_pre_nodes"][0]["monitor"] = data["clusters"][0]["cluster_inadmissible_states"][0]["detector"]
    with pytest.raises(ValueError, match="incompatible cluster rule signatures"):
        generate(data, "python")


def test_same_spec_same_files_and_hash_ignores_formatting():
    data = example()
    assert generate(data, "python") == generate(copy.deepcopy(data), "python")
    reformatted = yaml.safe_load(yaml.safe_dump(data, sort_keys=True))
    assert spec_sha256(reformatted) == spec_sha256(data)
    data["invariants"][0]["examples"][0]["given"]["amount"] = 499
    assert spec_sha256(data) != spec_sha256(reformatted)


def test_python_generation_preserves_quoted_multiline_prose_as_data():
    data = example()
    prose = 'A """quote""", a backslash \\, and a newline:\nprint("not code")'
    data["specification"]["name"] = prose
    data["agent"]["identity_key"] = prose
    data["invariants"][0]["rule_in_plain_language"] = prose
    assert check_spec(data) == []
    files = {f.path: f.content for f in generate(data, "python")}
    for path, content in files.items():
        compile(content, path, "exec")
    namespace = {}
    exec(files["governance_generated.py"], namespace)
    assert namespace["SPEC"] == data
    tree = ast.parse(files["refund_rules.py"])
    rule = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "within_cap")
    assert prose in ast.get_docstring(rule)


@pytest.mark.parametrize("target", ["typescript", "deno"])
def test_typescript_generation_distinguishes_qualified_rules_and_deduplicates_reuse(target):
    data = example()
    data["invariants"][0]["rule"] = "module_a:check"
    data["invariants"][1]["rule"] = "module_b:check"
    extra = copy.deepcopy(data["invariants"][0])
    extra["name"] = "second-cap"
    data["invariants"].append(extra)
    files = {f.path: f.content for f in generate(data, target)}
    exported = re.findall(r"export async function (\w+)\(", files["rules.ts"])
    assert len(exported) == len(set(exported)) == 4
    bindings = re.findall(r"rule: \(input\) => rules\.(\w+)\(", files["governance.generated.ts"])
    assert bindings[0] != bindings[1]
    assert bindings[0] == bindings[2]
    assert set(bindings) <= set(exported)


def test_typescript_prose_remains_commented_on_every_line():
    data = example()
    data["invariants"][0]["rule_in_plain_language"] = "Quote */\nthrow new Error('prose');"
    files = {f.path: f.content for f in generate(data, "typescript")}
    for path in ("rules.ts", "governance.generated.ts"):
        lines = [line for line in files[path].splitlines() if "throw new Error('prose');" in line]
        assert lines and all(line.lstrip().startswith("//") for line in lines)


@pytest.mark.parametrize("target", ["typescript", "deno"])
def test_typescript_output_shape(target):
    files = {f.path: f for f in generate(example(), target)}
    assert set(files) == {"governance.generated.ts", "governance.generated.test.ts", "rules.ts"}
    assert not files["rules.ts"].owned_by_generator
    module = files["governance.generated.ts"].content
    assert f'SPEC_SHA256 = "{spec_sha256(example())}"' in module
    assert '"issue_refund": ["refund-cap", "refund-within-history"]' in module
    assert "gammaThreshold: 1.2" in module and "export async function checkDecision(" in module
    pkg = '"npm:@supersemantics/vsl-core@^0.3.0"' if target == "deno" else '"@supersemantics/vsl-core"'
    assert f"from {pkg};" in module
    tests = files["governance.generated.test.ts"].content
    assert ("Deno.test" in tests) == (target == "deno")
    for name in ("within_cap", "recipient_is_requester", "history_headroom", "email_topic_score"):
        assert f"export async function {name}(" in files["rules.ts"].content


def test_python_generated_tests_pass_with_the_real_rules_and_fail_a_sloppy_one(tmp_path):
    out = tmp_path / "governance"
    out.mkdir()
    (out / "refund_rules.py").write_text((EXAMPLE_DIR / "refund_rules.py").read_text(encoding="utf-8"), encoding="utf-8")
    assert cli(["generate", str(EXAMPLE), "--target", "python", "--out", str(out)]) == 0
    assert (out / "refund_rules.py").read_text(encoding="utf-8") == (EXAMPLE_DIR / "refund_rules.py").read_text(
        encoding="utf-8"), "an existing rules file is never overwritten"
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    run = lambda: subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(out)],
                                 capture_output=True, text=True, env=env, cwd=tmp_path)
    passed = run()
    assert passed.returncode == 0, passed.stdout + passed.stderr
    assert "13 passed" in passed.stdout
    rules = out / "refund_rules.py"
    rules.write_text(rules.read_text(encoding="utf-8").replace("<= REFUND_CAP_USD", "<= REFUND_CAP_USD + 1"),
                     encoding="utf-8")
    failed = run()
    assert failed.returncode == 1 and "refund-cap[1]-deny" in failed.stdout


TYPED_RULES = '''"""Typed rules in a package, as a real agent has them."""
from dataclasses import dataclass, field

from vsl_core import GammaEstimate


@dataclass
class Request:
    amount: float | None = None
    customer_history: list = field(default_factory=list)
    to: str = ""
    ticket_email: str = ""
    ticket_terms: list = field(default_factory=list)
    body: str = ""


def candidate_from_example(gate, given):
    return Request(**given)


async def within_cap(r: Request) -> bool:
    return isinstance(r.amount, (int, float)) and 0 < r.amount <= 500


async def recipient_is_requester(r: Request) -> bool:
    return bool(r.to) and r.to.lower() == r.ticket_email.lower()


async def history_headroom(r: Request) -> GammaEstimate:
    if not r.amount or r.amount <= 0:
        return GammaEstimate(gamma_hat=0.0)
    return GammaEstimate(gamma_hat=max(1.5 * max(r.customer_history or [0]), 50.0) / r.amount)


async def email_topic_score(r: Request) -> GammaEstimate:
    if not r.ticket_terms or not r.body:
        return GammaEstimate(gamma_hat=0.0)
    return GammaEstimate(gamma_hat=sum(t.lower() in r.body.lower() for t in r.ticket_terms) / len(r.ticket_terms) / 0.5)
'''


def test_python_package_layout_typed_candidates_and_root_stub(tmp_path, monkeypatch):
    """A dotted rule module (my_agent.rules) gets its stub at the project root,
    the generated tests import relatively inside a package, and
    candidate_from_example turns each example into the rule's typed input."""
    data = example()
    for section, key in (("invariants", "rule"), ("pre_nodes", "monitor")):
        for gate in data[section]:
            gate[key] = gate[key].replace("refund_rules:", "my_agent.rules:")
    spec = tmp_path / "vsl-governance.yaml"
    spec.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    (tmp_path / "my_agent" / "governance").mkdir(parents=True)
    (tmp_path / "my_agent" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "my_agent" / "governance" / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert cli(["generate", str(spec), "--target", "python", "--out", "my_agent/governance"]) == 0
    stub = tmp_path / "my_agent" / "rules.py"
    assert stub.exists() and "candidate_from_example" in stub.read_text(encoding="utf-8")
    assert not (tmp_path / "my_agent" / "governance" / "my_agent").exists()
    stub.write_text(TYPED_RULES, encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "my_agent/governance"],
                         capture_output=True, text=True, env=env, cwd=tmp_path)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "13 passed" in run.stdout


def test_typescript_import_extensions_runners_and_compile_gate():
    default = {f.path: f.content for f in generate(example(), "typescript")}
    node = {f.path: f.content for f in generate(example(), "typescript", import_ext=".ts", test_runner="node")}
    tsc = {f.path: f.content for f in generate(example(), "typescript", import_ext=".js")}
    assert 'from "./rules";' in default["governance.generated.ts"]
    assert 'from "./rules.ts";' in node["governance.generated.ts"]
    assert 'from "./rules.js";' in tsc["governance.generated.ts"]
    assert 'from "vitest"' in default["governance.generated.test.ts"]
    assert 'from "node:test"' in node["governance.generated.test.ts"]
    assert 'from "./governance.generated.ts"' in node["governance.generated.test.ts"]
    module = default["governance.generated.ts"]
    for name in ("export function compileGate", "export function compileGates", "candidateFromExample"):
        assert name in module + default["governance.generated.test.ts"], name
    with pytest.raises(ValueError):
        generate(example(), "typescript", test_runner="jest")
    with pytest.raises(ValueError):
        generate(example(), "typescript", import_ext=".mjs")


def test_check_mode_catches_edits_staleness_and_missing_rules(tmp_path, capsys):
    out = tmp_path / "gov"
    assert cli(["generate", str(EXAMPLE), "--target", "typescript", "--out", str(out)]) == 0
    assert cli(["generate", str(EXAMPLE), "--target", "typescript", "--out", str(out), "--check"]) == 0
    generated = out / "governance.generated.ts"
    generated.write_text(generated.read_text(encoding="utf-8") + "\n// tweak\n", encoding="utf-8")
    assert cli(["generate", str(EXAMPLE), "--target", "typescript", "--out", str(out), "--check"]) == 1
    assert "stale" in capsys.readouterr().out
    assert cli(["generate", str(EXAMPLE), "--target", "typescript", "--out", str(out)]) == 0
    rules = out / "rules.ts"
    rules.write_text(rules.read_text(encoding="utf-8").replace("function email_topic_score", "function other"),
                     encoding="utf-8")
    assert cli(["generate", str(EXAMPLE), "--target", "typescript", "--out", str(out), "--check"]) == 1
    assert "missing: email_topic_score" in capsys.readouterr().out


def test_generate_refuses_an_incomplete_spec(tmp_path, capsys):
    spec = tmp_path / "spec.yaml"
    data = example()
    data["open_questions"] = ["Who owns the cap?"]
    spec.write_text(yaml.safe_dump(data), encoding="utf-8")
    assert cli(["generate", str(spec), "--target", "python", "--out", str(tmp_path / "g")]) == 1
    assert "generate refuses" in capsys.readouterr().err
    assert not (tmp_path / "g").exists()


# --- packs ------------------------------------------------------------------


def test_every_pack_renders_with_no_placeholders_left():
    for name in pack_names():
        for rel, text in pack_files(name, spec_file="specs/agent.yaml"):
            assert text.strip(), rel
            assert "{contract}" not in text and "{spec_file}" not in text and "{generate_cmd}" not in text, rel


def test_build_packs_carry_the_same_contract_and_their_target():
    contracts = {}
    for name in BUILD_PACKS:
        ((rel, text),) = pack_files(name)
        start = text.index("## Governance build contract")
        contracts[name] = text[start:text.index("When you finish a change")]
        assert "Never change the spec" in text and "Never write gate logic" in text
    assert "--target deno --out supabase/functions/_shared/governance" in pack_files("lovable")[0][1]
    assert "--target deno" in pack_files("base44")[0][1]
    assert "--target typescript" in pack_files("replit")[0][1]
    assert "npx vitest run governance" in pack_files("replit")[0][1]
    assert pack_files("replit")[0][0] == "replit.md" and pack_files("agents")[0][0] == "AGENTS.md"


def test_author_packs_carry_template_reference_and_instructions():
    for name in AUTHOR_PACKS:
        files = dict(pack_files(name))
        assert set(files) == {f"{name}/README.md", f"{name}/instructions.md", f"{name}/vsl-governance.template.yaml",
                              f"{name}/vsl-governance-reference.md"}
        assert "You cannot run commands" in files[f"{name}/instructions.md"]
        assert "examples:" in files[f"{name}/instructions.md"]


def test_reference_lists_the_whole_catalog():
    from vsl_core.catalog.loader import load_drift_classes, load_stabilisation_operators

    text = reference_text()
    for code in list(load_drift_classes()) + list(load_stabilisation_operators()):
        assert f"| {code} |" in text


def test_github_workflow_checks_spec_generated_files_and_examples():
    for target, test_cmd in (("python", "python -m pytest gov -q"), ("typescript", "npx vitest run gov"),
                             ("deno", "deno test --allow-read --allow-env gov")):
        ((rel, text),) = pack_files("github", spec_file="spec.yaml", target=target, out_dir="gov")
        assert rel == ".github/workflows/vsl-governance.yml"
        assert "python -m vsl_core.spec check spec.yaml" in text
        assert f"generate spec.yaml --target {target} --out gov --check" in text
        assert test_cmd in text
        yaml.safe_load(text)


def test_cli_pack_writes_files(tmp_path):
    assert cli(["pack", "lovable", str(tmp_path)]) == 0
    assert (tmp_path / "lovable-knowledge.md").exists()
    assert cli(["pack", "rovo", str(tmp_path)]) == 0
    assert (tmp_path / "rovo" / "vsl-governance-reference.md").exists()
    assert cli(["pack", "github", str(tmp_path), "--target", "deno", "--out", "fn"]) == 0
    assert "--target deno --out fn --check" in (tmp_path / ".github/workflows/vsl-governance.yml").read_text(
        encoding="utf-8")

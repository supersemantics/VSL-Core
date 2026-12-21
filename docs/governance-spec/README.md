# Governance specs: a template for the people who own the rules

A governance spec is one file, `vsl-governance.yaml`, that says what an
agent may do, what can go wrong at each risky action, which rule or check
stops it, the thresholds, and who is accountable. Product managers and
business analysts write the rules in plain language; developers name the
Python functions that implement them; vsl-core checks the file and builds it
into real gates.

| You are | You fill | You read |
|---|---|---|
| Product manager / business analyst | the agent, authorities, decision points, drift prevention rules, plain-language rules and checks, thresholds, Terminal States | the template's comments, [GUIDE.md](GUIDE.md) |
| Developer | `rule:` and `monitor:` function names, the ledger plan; then the code at each decision point | [GUIDE.md](GUIDE.md) "From spec to running code", the [worked example](../../examples/governance-spec/) |
| An AI assistant | the interview, on behalf of either | [SKILL.md](../../src/vsl_core/spec/SKILL.md) |

## Get the template

```
pip install "super-semantics-vsl[spec]"
python -m vsl_core.spec new governance/
```

This writes `governance/vsl-governance.yaml` (the template, with every
section explained in comments) and `governance/vsl-governance.schema.json`
(its JSON Schema). `[spec]` adds PyYAML; a spec written as JSON needs nothing
extra.

## Fill it: three ways

**In an IDE.** The template's first line links it to the schema. In VS Code
with the Red Hat YAML extension, or a JetBrains IDE, hover any field for its
explanation, and press Ctrl+Space for the allowed values: drift class codes
show their names and definitions, stabilisation operators their purpose.

**With Claude or another AI assistant.** Install the skill into your
project, then ask the assistant to help you fill the spec:

```
python -m vsl_core.spec skill
```

This writes `.claude/skills/vsl-governance-spec/SKILL.md`. The skill tells
the assistant to interview you in a fixed order, write your answers in your
own words, never invent a rule or a number (it writes `TODO` instead), and
run `check` at the end. With an assistant that does not read skills, give it
the template and SKILL.md as context.

**By hand.** Work top to bottom; the comments say who fills each section.
`python -m vsl_core.spec explain <topic>` explains any construct
(`invariant`, `pre_node`, `gamma`, ...), drift class (`DC-E1`) or
stabilisation operator (`SO-2`).

## Check it

```
python -m vsl_core.spec check governance/vsl-governance.yaml
```

Findings are `error` (wrong or unsafe: an action with no gate, a threshold at
or below 1.0, an operator that makes its drift class worse), `todo` (not
filled in yet) or `warning` (allowed, check it is what you meant). The exit
code is non-zero while any error or TODO remains, so `check` can run in CI.

Nested field types and finite numeric values are checked before semantic
cross-references. Fix structural errors first to see the remaining findings;
`build_spec` reports them as `SpecError` rather than failing during construction.

## Build it

```python
from vsl_core.spec import build_spec

spec = build_spec("governance/vsl-governance.yaml")
await spec.check_decision("issue_refund", request, ledger=ledger, decision_id=decision_id)
# ... the action ...
spec.record_action("issue_refund", ledger=ledger, decision_id=decision_id)
```

`build_spec` refuses a spec with errors or TODOs. It imports the rule and
monitor functions the spec names and returns real `Invariant`, `PreNode`,
`TerminalState`, `GovernanceAuthority`, `Cluster` and `Specification`
objects. `check_decision` runs the decision point's gates in order and
records each in the ledger; `record_action` records the action after it
runs. With a framework adapter, `spec.compile_gate(adapter, "refund-cap",
ledger=..., decision_id=...)` compiles one gate that records its own
decision, so the rule functions stay pure (GUIDE, "From spec to running
code").

## Build it with AI tools, to the spec

AI app builders write plausible code, not necessarily the code the spec
means. Three things make the result checkable instead of a matter of trust:

1. **Acceptance examples.** For every rule, the business writes inputs that
   must be allowed and must be denied (`examples:`), on both sides of every
   limit. `check` warns when a gate has none, and refuses an approved spec
   without them.
2. **Generated gates and tests.** `python -m vsl_core.spec generate` writes
   the gates, `checkDecision` / `recordAction` and one test per example, in
   Python, TypeScript (`@supersemantics/vsl-core`) or Deno. The builder
   writes only the rule functions; the same spec always generates the same
   files.
3. **A contract and a pipeline.** Each builder gets the same instructions
   (never change the spec, never write gate logic, guard every decision point
   on the server, done means the examples pass), and CI checks that the spec
   is complete, the generated files match it, and the examples pass.

```
python -m vsl_core.spec generate vsl-governance.yaml --target typescript --out governance
python -m vsl_core.spec pack replit        # or lovable, base44, agents
python -m vsl_core.spec pack github --target typescript --out governance
```

Python generation safely quotes rule prose, including multiline descriptions,
backslashes and triple quotes. TypeScript/Deno generation keeps every prose
line commented and gives same-named functions from different modules distinct,
deterministic aliases in `rules.ts`; each stub names its original spec reference.
Repeated references to the same function share one stub. After upgrading,
regenerate owned files and implement any newly reported aliases in existing
rule files, which the generator never overwrites.

| Tool | Role | Pack | Generated code runs in |
|---|---|---|---|
| Jira Rovo | drafts the spec from Jira/Confluence requirements | `rovo` | - |
| Microsoft 365 Copilot | drafts the spec from Word/SharePoint requirements | `copilot` | - |
| ChatGPT | drafts the spec from uploaded requirements | `chatgpt` | - |
| Replit | builds the app; can run check, generate and the tests itself | `replit` (`replit.md`) | Node (TypeScript) or Python |
| Lovable | builds the app; files generated outside it, synced through GitHub | `lovable` (Project Knowledge) | Supabase Edge Function (Deno) |
| Base44 | builds the app; files generated outside it | `base44` (AI instructions) | backend function (Deno) |
| Claude Code, Cursor, Codex, ... | builds the app | `agents` (`AGENTS.md`) | any target |
| GitHub Actions | checks every change | `github` | - |

The authoring packs include the template and a reference generated from the
package (every construct, drift class and operator), because those tools
cannot run `explain`. Tools change their settings screens often: if a pack's
setup notes no longer match, the instruction text itself still applies.

## The one decision you make most often

A drift prevention rule becomes an **Invariant** when it is a yes/no that
must always stop the action (a cap, a permission boundary, an irreversible
step), and a **Pre-Node** when it is a degree you can score with a margin
and a retry (within the usual range, on topic, under the rate). See
[GUIDE.md](GUIDE.md#invariant-or-pre-node-the-decision-you-make-most-often).

## Files

- [GUIDE.md](GUIDE.md): every construct, how it maps to vsl_core, the full
  drift class and stabilisation operator tables.
- [vsl-governance.schema.json](vsl-governance.schema.json): the schema, for
  editors that load it by URL. Generated by `python -m vsl_core.spec schema`.
- [`src/vsl_core/spec/template.yaml`](../../src/vsl_core/spec/template.yaml):
  the template `new` writes.
- [`src/vsl_core/spec/SKILL.md`](../../src/vsl_core/spec/SKILL.md): the
  skill `skill` writes.
- [`examples/governance-spec/`](../../examples/governance-spec/): a filled
  spec for a refund agent, its rules, and the code that runs it.

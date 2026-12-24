# Changelog

What changed in each release, and why. Newest first.

## 0.6.0 (2026-12-24, tag `v0.6.0`): cluster governance and stricter gates

### Upgrading from 0.5

- An Invariant rule must return a boolean. `"false"`, `0` and `None` raise `TypeError`
  instead of being read as pass or fail. NumPy's `True` and `False` are accepted.
- A Gamma threshold must be finite and greater than 1, and a Gamma score can't be NaN
  or negative infinity. These raise `ValueError`.
- A Cluster needs at least two different constituents, and its key must match exactly those.
- `enforcement()` no longer lets one agent's gate cover another agent's action.
- Ledger entries are written as schema `1.1`. Older entries still load and verify.
- Cluster keys stay the same, unless an identity in the Cluster contains `|`.

### Fixed: gates and actions belong to one agent

`enforcement()` matches a gate to an action by `identity_key`, so a sender's approval
doesn't cover the receiver's action after a handover. An agent that restarts between the
check and the action keeps its identity, so its earlier check still counts. If the acting
instance recorded the gate itself, that record decides.

### Fixed: two Clusters could share a key

Identities `a|b` and `c` gave the same key as `a` and `b|c`. A Cluster with an identity
that contains `|` now gets a key starting `cluster-v2-`. Every other key is unchanged, and
still equal to the one from the JavaScript and .NET packages.

### Added: `require_bool`

The check behind Invariant rules, for adapters to share. NumPy numbers are accepted in
`GammaEstimate` too, and kept as plain Python numbers.

### Fixed: unbounded Gamma compatibility

Restore positive-infinite `GammaEstimate.gamma_hat` for genuinely unbounded
headroom, including ROS2 zero-speed monitors. NaN, negative infinity, and
non-finite or negative estimation-error bounds remain invalid; thresholds
remain finite and greater than 1. No other gate is bypassed.

New gate-decision payloads encode positive-infinite `gamma_hat` and
`robust_gamma` as the JSON string `"Infinity"` under ledger schema `1.1`.
Finite values remain numbers. Historical entries retain their original
schema, payload and hashes; no ledger migration or rewriting is performed.
Consumers of the two score fields must recognize the string marker.
The finite-score Gamma rule is unchanged.

### Added: Python cluster specification generation

Python generation now includes cluster bindings, executable rule stubs and
acceptance tests for cluster monitors, inadmissible states, complete cluster
evaluations and bound decisions. Generated decision examples exercise
individual and cluster gates together. TypeScript and Deno still reject
cluster generation until their runtime supports it.

### Added: cluster reservation audit and traceability

SQLite reservation creation and finalization now write transactional audit
events linked to the successful cluster gate and optional handover in
VerbaLedger. Applications can record action outcomes and inspect a
reservation's event history without copying its payload into the audit
events. Ledger, SQLite and external actions remain separate transactions;
callers must reconcile gaps and authenticate the linked identities.

### Added: cluster intervention and escalation

Cluster-bound reservations durably halt on cluster invariant violations and
queue escalations to the responsible authority. Re-enablement requires the
recorded authority, a named human, evidence, and reconciliation of outstanding
reservations. Optional, bounded Pre-Node intervention retries recheck fresh
state. Escalations are queued for application delivery; authentication and
external side-effect control remain application responsibilities. Standalone
checks do not enforce the shared halt.

### Added: durable cluster reservations

`SQLiteClusterReservationStore` coordinates participating processes on one
host. `reserve_decision()` checks a decision and atomically reserves all its
bound clusters against concurrent changes. Reservations persist through
uncertain outcomes until explicitly committed or released; membership
revisions must be advanced explicitly after outstanding reservations are
reconciled. The application supplies correct
aggregate projections, authenticates callers, and reconciles external
actions. Snapshot checks alone still do not reserve capacity.

### Added: cluster-bound decisions

Decision points can name `cluster_gates`. `check_decision()` requires a state
snapshot per bound cluster and denies missing state or failed checks.
`compile()` appends cluster gates and requires an async state provider;
`compile_decision()` combines all the gates into a single framework hook.
These checks do not authenticate the agent or reserve shared resources, and
code generation for cluster-bound decisions is supported for Python only.

### Added: explicit cluster rule evaluation

Cluster Pre-Nodes can now carry an async Gamma monitor and threshold, and
cluster inadmissible states can carry an async boolean detector. An explicit
`Cluster.evaluate(aggregate_state)` returns a report for all monitors,
invariants and detectors. Description-only declarations remain valid but
cannot be evaluated without their callables. Evaluation does not obtain
shared state or block actions. Specs can name these callables, but generation
for specs using them is supported for Python only.

### Changed: cluster membership snapshots

Clusters now require at least two unique, non-empty member identities and a
valid key derived from exactly those members. Existing Clusters whose keys
include extra members, or whose keys were constructed with an arbitrary value,
must be corrected. Adding or removing a member returns an immutable snapshot
with a new membership revision and predecessor key. `require_constituent()`
checks a supplied identity but does not authenticate it or run automatically;
the application must enforce the check and maintain revision history.

## 0.5.1 (2026-12-23, tag `v0.5.1`): Apache License 2.0

**Before:** the MIT License.

**After:** the Apache License 2.0, which also gives users a licence to any patents contributors hold on their work. Nothing else changes: the code behaves as in 0.5.0. `NOTICE` keeps the MIT notice for earlier contributions.

Versions up to 0.5.0 stay under the MIT License.

## 0.5.0 (2026-12-13, tag `v0.5.0`): governance specs

### Added: a template for the people who own the rules

The people who decide what an agent may do (product managers, business analysts) are often not
the people who code its gates. Until now the rules lived only in code, and nothing helped either
side check the other. `vsl_core.spec` adds one file both can work in, `vsl-governance.yaml`:

- **The template** (`python -m vsl_core.spec new`): the agent, its authorities, its decision points
  (the risky actions), drift prevention rules named against the drift catalog, Invariants and
  Pre-Nodes with their rules in plain language, Gamma thresholds and how each score is built,
  Fallbacks, Terminal States, Allowed and Inadmissible States, business thresholds, handovers,
  clusters, the ledger plan and re-enablement. Every section is explained in comments, including
  when a drift prevention rule should be an Invariant and when a Pre-Node.
- **A JSON Schema**, written next to the template, so an IDE shows each field's explanation on hover
  and offers the allowed values; drift class and stabilisation operator codes come with their names
  and definitions. Built from the package itself and the catalog (`python -m vsl_core.spec schema`).
- **`check_spec()`** (`python -m vsl_core.spec check`): every problem with its path, as `error`,
  `todo` or `warning`. It refuses a Gamma threshold at or below 1.0, an action with no gate, a gate
  or authority that does not exist, a rule enforced by the wrong kind of gate, and a stabilisation
  operator the catalog marks as contraindicated on its drift class. It warns about high-stakes gates
  under 1.2, pass/fail scores, Invariants with no Terminal State and Tier D drift classes. Exit code
  1 while errors or TODOs remain, so it can run in CI.
- **`build_spec()`**: imports the `package.module:function` rules and monitors the spec names and
  returns real `Invariant`, `PreNode`, `TerminalState`, `GovernanceAuthority`, `Cluster` and
  `Specification` objects. `check_decision()` runs a decision point's gates in order and records each
  with `write_gate_decision()`; on a denial it records the block (PRE_NODE) and the Terminal State
  the spec names (TERMINAL), then raises `InvariantViolation` or `AutomationDeniedException`.
  `record_action()` records the action. `compile()` hands the gates to any adapter instead.
- **`explain()`** (`python -m vsl_core.spec explain invariant`, `DC-E1`, `SO-2`): plain-language
  explanations of every construct and catalog code.
- **`SKILL.md`** (`python -m vsl_core.spec skill`): instructions for Claude or another assistant to
  interview a person and fill the spec, never inventing a rule, a number or a contact.
- **Docs and example:** `docs/governance-spec/` (README, GUIDE with every construct and the full
  catalog tables, published schema); `examples/governance-spec/`, a filled spec for a refund agent,
  its rules, and the code that runs three requests through it.

### Added: building to the spec with AI tools

AI app builders produce plausible code, not necessarily the code a spec means. 0.5.0 makes the
result checkable:

- **Acceptance examples** (`examples:` on every Invariant and Pre-Node): inputs the business says
  must be allowed or denied. `check` warns about gates without them or with one side only, and
  refuses an approved spec without them. **`references:`** carries requirement ids and issue keys.
- **`generate`** (`python -m vsl_core.spec generate --target python|typescript|deno`): the gates,
  `check_decision`/`checkDecision`, `record_action`/`recordAction` and one test per example, from the
  spec alone. The builder writes only the rule functions (a stub is written once, never
  overwritten). `--check` fails when a generated file was edited or is stale, or a rule function is
  missing. TypeScript targets `@supersemantics/vsl-core` 0.3; `deno` suits Supabase Edge Functions.
  Verified with the refund example: Python (pytest), TypeScript (vitest, `tsc --strict`) and Deno
  (`deno test`), all examples passing, and a rule one dollar too loose failing its example.
- **`pack`**: instructions for each tool. Authoring packs for Jira Rovo, Microsoft 365 Copilot and
  ChatGPT (interview instructions, the template, and a reference generated from the package); build
  packs for Replit (`replit.md`), Lovable (Project Knowledge, Deno Edge Functions), Base44 and
  `AGENTS.md`, all carrying one build contract (never change the spec, never write gate logic, guard
  every decision point on the server, done means the examples pass); and a GitHub Actions workflow
  that checks the spec, the generated files and the examples.
- **`check` reports unknown keys** as errors, so a misspelt field (`exmaples:`) is not dropped
  silently.

### Added: fitting real projects

Found by generating into the LangGraph starters (Python and Node) and running their own tests:

- **Gates that record themselves.** `BuiltSpec.compile_gate(adapter, name, ledger=, decision_id=,
  instance_id=)` compiles one gate by name (a LangGraph gate node shared by several actions);
  `compile()` takes the same arguments. With `ledger` (a `VerbaLedger` or a function returning the
  current one), each decision is written with `write_gate_decision()` as the adapter runs it, so
  rule functions stay pure. `decision_id` and `instance_id` may be functions of the candidate. The
  generated TypeScript module has `compileGate()` and `compileGates()` to match.
- **Typed inputs.** If the rule module defines `candidate_from_example(gate, given)` (TypeScript:
  `candidateFromExample`), the generated tests build each example's input with it, so rules that
  take dataclasses or interfaces are tested on what they really receive.
- **Package layouts.** A dotted rule module (`my_agent.rules`) gets its stub at that import path,
  not inside the output folder; the generated Python tests also import inside a package.
- **`--import-ext none|.js|.ts`** for TypeScript's relative imports (bundlers, `tsc` with NodeNext,
  Node's own TypeScript support) and **`--test-runner vitest|node`**.
- Proved on both starters with these changes: the generated examples pass, and so do the starters'
  own tests (15 and 15) with their hand-written gates replaced by generated ones.

### Fixed: no certificate for a broken hash chain

`issue_certificate()` ran the five audit checks but not `verify_integrity()`. Deleting or editing
a failing entry in the middle of a ledger broke the chain and still produced a certificate. It now
returns `None` when the chain does not verify. Removing entries from the end leaves a valid chain,
so that still needs an external checkpoint (`current_checkpoint()`). Fixed by
shaik1234567 in #14.

### Dependencies

The runtime package still has none. YAML specs need PyYAML: `pip install
"super-semantics-vsl[spec]"`. JSON specs need nothing. `[dev]` now includes PyYAML so the spec
tests run; without it they are skipped.

## 0.4.0 (2026-11-26, tag `v0.4.0`): enforcement is computed, not declared

### Changed: constructs no longer take an assurance claim

**Before:** `PreNode`, `Invariant` and `AllowedState` required
`assurance_basis=AssuranceBasis(f1_pre_commitment=..., f2_modification=...)`, and derived a
HIGH/MEDIUM/LOW `assurance_level` from it. Developers had to pick an F2 value, and nothing could check
the value they picked.

**After:** constructs need only their name, description and rule or monitor. `assurance_basis` is
optional and ignored: passing one raises a `FutureWarning` and changes nothing. `assurance_level`
still exists, warns, and returns `None` unless a basis was passed. `AssuranceBasis`,
`F2Modification` and `AssuranceLevel` still import. All of these are removed in 1.0. Positional
arguments are unchanged for `PreNode` and `Invariant`. On `AllowedState`, `assurance_basis` became
keyword-only, so the order is now `(name, description, measurement, validity_conditions)`; a call
in the 0.3.x positional order raises `TypeError` instead of silently putting the basis into
`measurement`.

**Compatibility:** adapters released before 0.4.0 read `construct.assurance_basis.f2_modification`.
A construct built without a basis holds a placeholder, so those reads keep working and never look
like a FULL claim. The placeholder has its own private type, so it is still recognised after
`copy.deepcopy()` or pickling. The conformance suite no longer passes a basis.

### Added: action records and `enforcement()`

`VerbaLedger.write_action(identity_key=..., action_name=..., decision_id=...)` records that a guarded
action ran: a MONITOR entry (`drift_detected` False) with an `ACTION_KEY` (`"action"`) payload of
`{name}`. `VerbaLedger.enforcement(decision_id)` compares the decision's gate records with its action
records and returns an `Enforcement`: `BEFORE_ACTION`, `AFTER_ACTION` or `NOT_OBSERVED`.
`enforcement_by_decision()` does it for every decision. No new entry type: every ledger store
accepts the records as is. `audit()` keeps its five checks.

### Fixed: action and handover records no longer count as monitoring

`audit(max_monitor_gap_seconds=...)` used to count every MONITOR entry when looking for gaps,
including handover records (0.3.0) and now action records. Frequent actions could hide a real gap
in monitoring. The gap check now skips both; gate decisions and plain monitor entries still count.
A ledger with handovers can therefore fail `no_monitoring_gaps` where 0.3.x passed it, when the
only records in a gap were handovers.

**Why:** a declared level said what the developer believed, not what happened. Whether a gate ran
before its action is a fact the ledger can show, so vsl-core now computes it from the records.
vsl-core does not calculate F2: it can't be declared, only measured from how the model behaves at
the guarded call. The README, guide, troubleshooting, governance-frameworks doc and
`vsl-core-primitives.json` no longer ask anyone to declare it.

The assurance rules version stays `2026.10`: the Gamma rule it covers is unchanged.

## 0.3.2 (2026-11-14, tag `v0.3.2`): quickstart, gate a tool call in 5 lines

The code is unchanged from 0.3.1.

**Before:** the README opened with what vsl-core is and isn't, then sent new readers to a long guide.
There was no short, runnable path from `pip install` to a blocked tool call.

**After:** a "Quickstart: gate a tool call in 5 lines" section near the top of the README: a rule, an
`Invariant`, the gate, and the call before the tool, with each line explained in plain language. It
also shows how to record each decision in the ledger, and points to the framework adapters and the
starter templates. The same code is in `examples/quickstart.py`, and a test runs it, so the README
can't drift from the package.

**Why:** the README is the PyPI page. Someone arriving there should be able to gate a real tool call
in a minute, and see what the gate does and does not claim (it blocks; it doesn't steer a model).

## 0.3.1 — published on PyPI (2026-11-13, tag `v0.3.1`)

The first version on PyPI: `pip install super-semantics-vsl` (imported as `vsl_core`). The code is
unchanged from 0.3.0.

**Before:** vsl-core was installed from GitHub (`pip install git+https://github.com/supersemantics/VSL-Core.git`),
and its README said it was not yet on PyPI. Its links to `docs/` were relative, so they would break on
the PyPI page, which shows the README.

**After:** the README gives `pip install super-semantics-vsl`, its links point to GitHub, and the
package lists its repository, changelog and issue tracker. A pushed release tag publishes to PyPI from
GitHub Actions through Trusted Publishing (`.github/workflows/publish.yml`): the tests run, the tag is
checked against the version, and no token is stored anywhere.

**Why:** an install from a registry, with a version, is what most people expect; and adapters on PyPI
can't depend on a GitHub URL (PyPI rejects direct-URL dependencies).

## 0.3.0 — handover records

### Added: `write_handover()` and `HANDOVER_KEY`

One agent handing part of a decision to another is now recorded. `VerbaLedger.write_handover(identity_key=..., to_identity_key=..., decision_id=..., reason=..., cluster_key=...)` writes a MONITOR entry (`drift_detected` False: a handover is not drift) whose payload carries `handover` = `{from_identity, to_identity, reason}` under the shared `decision_id` and, for a declared Cluster, its `cluster_key`. The receiving agent passes that entry's `entry_id` as `caused_by` on its first `write_gate_decision()`, so the decision trace reads as one causal chain across both agents.

**Why.** Multi-agent failures are interactions: each agent's own gate can pass while the hand-off between them goes unchecked. Before this, a decision shared by two agents showed both agents' records but nothing marked where one handed over to the other, so no one could check that the receiver gated what it was handed. No new entry type and no ledger schema change: every ledger store accepts it as is. The assurance rules version stays `2026.10`.

### Documentation

- The README's "The ledger doesn't write itself" section now shows `write_handover()` with the receiver's `caused_by`, since the README is the practical guide adapters point to.
- The README no longer links a separate hosted ledger package as a storage option; it says any store implementing `LedgerStore` plugs in the same way.

## Unreleased — documentation only

No code behaviour changes, and the assurance rules version stays `2026.10`: `derived_level` and `sufficient()` are untouched.

### Corrected: how F2 is explained

F2 is judged at the call the gate guards — what the application does to the model there — and is never earned by the gate itself. A gate that only allows or blocks, with nothing shaped at the guarded call, is `NONE`; the application's own system prompt, RAG context or input redaction makes it `PARTIAL`; `FULL` needs a model whose internals the application controls.

**Why.** Several examples labelled gates `F2Modification.FULL` (and so `HIGH`) because they "directly determine whether the call happens" — the worked example and retrofit case study in `docs/building-with-vsl-core.md`, examples A and B in `docs/governance-frameworks.md`, and canonical patterns A and B in `docs/vsl-core-primitives.json`. Deciding whether an action happens is F1, not F2, so those gates are `NONE` (`LOW`). Because the primitives file and the building guide are meant to be handed to AI coding assistants, the overclaim would have been copied into new agents. The README and docstrings also said a gate before a hosted model API is `PARTIAL` because the gate "can only rewrite the prompt"; the `PARTIAL` comes from the prompt the application sends, not from the gate.

### Added: level versus enforcement

The README, `AssuranceLevel` and `AssuranceBasis` now state that the level measures influence on the model only. A gate with F1=True and F2=`NONE` derives `LOW` and still blocks every action it denies; report enforcement (F1) separately rather than raising F2.

### Added: what a Gamma value means today

README and the `GammaEstimate` docstring: monitors return a gate score in Gamma units; build it as a ratio where 1.0 means break-even, fail closed with 0.0, never use a raw 0–1 confidence, label fixed 2.0/0.0 returns as pass/fail encodings, use an `Invariant` for absolute rules, and record decisions with `write_gate_decision()`. Two matching common mistakes added to `vsl-core-primitives.json`.

## 0.2.0 — assurance rules version 2026.10

### Changed: how a Gamma threshold is applied (behaviour change only when `delta_estimation_error` > 0)

`GammaEstimate.sufficient(threshold)` now passes when `gamma_hat` is strictly greater than `max(threshold, 1 + delta_estimation_error)`.

**Why.** A threshold already includes an estimation-error allowance: 1.1 is the 10% allowance (`ROBUST_GAMMA_DEFAULT_THRESHOLD`'s own comment says so), 1.2 is 20%. The old check divided `gamma_hat` by `(1 + delta)` and then compared the result with the threshold, so a declared delta was counted on top of the allowance the threshold already held. With `delta_estimation_error=0.1` and the default threshold, the gate required `gamma_hat > 1.21` instead of `1.1`. The new rule is the source spec's robust condition (robust Gamma above 1) with the threshold as the minimum allowance: a declared delta only raises the bar when it is larger than that allowance.

| `gamma_hat` | delta | threshold | Before | Now |
|---|---|---|---|---|
| any | 0 | any | unchanged | unchanged |
| 1.15 | 0.1 | 1.1 | denied (needed > 1.21) | allowed (needs > 1.1) |
| 1.15 | 0.2 | 1.1 | denied (needed > 1.32) | denied (needs > 1.2) |
| 1.25 | 0.2 | 1.1 | denied (needed > 1.32) | allowed (needs > 1.2) |

**Who is affected.** Only monitors that set `delta_estimation_error` above 0. Their gates now allow some estimates they previously denied. Monitors that leave delta at its default of 0 behave exactly as before, and exactly on the bar still does not pass.

New: `GammaEstimate.required_gamma_hat(threshold)` returns the bar `gamma_hat` must exceed. `robust_gamma()` is unchanged.

### Added: `VerbaLedger.write_gate_decision()`

One standard record of a gate's decision, so every agent records gates the same way: a `MONITOR` entry with `primitive_name` (the gate's declared name), `allowed`, `rules_version` and `drift_detected` (`not allowed`). For a PreNode, pass the monitor's `GammaEstimate` and the PreNode's `gamma_threshold`: `allowed` is computed with the gate's own `sufficient()` check, and the record also carries `gamma_hat`, `delta_estimation_error`, `robust_gamma`, `gamma_threshold` and `required_gamma_hat`. For an Invariant, pass `allowed`. A record that contradicts the gate's own check, or that is missing the gate name or threshold, is refused with `ValueError`. The payload keys are exported as `PRIMITIVE_NAME_KEY`, `GATE_ALLOWED_KEY` and `RULES_VERSION_KEY`.

As before, nothing is written automatically: recording a gate's decision is still a call your own code makes.

### Added: `ASSURANCE_RULES_VERSION`

`"2026.10"`, exported from `vsl_core` and written into every gate-decision record. It identifies the rules vsl-core applied: how `sufficient()` judges Gamma, and how `AssuranceBasis.derived_level` turns F1/F2 into a level. It will be bumped, with an entry here, whenever either rule changes meaning, so older records can always be read under the rules that produced them.

The Ledger module still imports nothing from the rest of the package except `exceptions.py` and the import-free `rules_version.py`, so it stays vendorable on its own.

## 0.1.0

Initial release: VSL constructs, F1/F2 `AssuranceBasis`, Gamma and the other metrics, the hash-chained `VerbaLedger` with in-memory, JSONL and optional immudb stores, the Drift Class catalog, and the adapter conformance suite.

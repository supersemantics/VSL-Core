# Governance spec guide

Every construct in the governance spec template: what it means, when to use
it, and what it becomes in `vsl_core`. Written for the people who fill the
template (product managers, business analysts, developers) and for an AI
assistant helping them.

Start with [README.md](README.md) for how to get the template. The template's
own comments repeat the essentials; this guide has the detail. At any time,
`python -m vsl_core.spec explain <topic>` prints the same explanations
(`explain invariant`, `explain DC-E1`, `explain SO-2`).

## The shape of a spec

```
agent ── what is governed
authorities ── who is accountable
decision_points ── the risky actions            ┐
drift_prevention ── how each could go wrong     │  the business decides
invariants / pre_nodes ── the gates that stop it│  (plain language)
terminal_states ── where it stops for a person  ┘
thresholds ── every number, owned and versioned
rule / monitor ── package.module:function       ── the developer implements
ledger ── what is recorded, where
```

Work top to bottom. Every decision point must be guarded by at least one
gate; every gate should guard a decision point; every rule in
`drift_prevention` names the gate that enforces it. `check` tells you where
those links are missing.

## Invariant or Pre-Node: the decision you make most often

A drift prevention rule is enforced in one of two ways.

| Ask | Invariant | Pre-Node |
|---|---|---|
| What is the answer? | Yes or no | A degree: how far, how much, how sure |
| What happens on "no"? | The action never happens. No retry. The agent enters a Terminal State and a named person reviews it. | The Fallback decides: retry with a wider margin, or deny. After `max_retries`, deny. |
| Is a margin meaningful? | No: $501 on a $500 cap is a breach | Yes: a score just above break-even is still risky |
| Can a retry or correction help? | No | Yes: rewrite the email, re-anchor the agent |
| Examples | Refund cap. Email only the requester. Never act without consent. Never call a tool outside the declared list. | Refund within the customer's usual range. Email stays on topic. Rate under the hourly budget. Answer grounded in the retrieved source. |
| In `vsl_core` | `Invariant(rule=async (input) -> bool, on_violation=TerminalState)` raises `InvariantViolation` | `PreNode(monitor=async (input) -> GammaEstimate, gamma_threshold, fallback)` raises `AutomationDeniedException` |

Rules of thumb:

- **Irreversible, regulatory, or a scope or permission boundary: Invariant.**
  If a regulator or the business would say "never", it is an Invariant.
- **A matter of degree, where earlier warning is worth having: Pre-Node.**
- **Both is common.** A hard cap (Invariant) plus a softer check below the cap
  (Pre-Node) catches the unusual case before it reaches the limit.
- **A Pre-Node whose monitor only ever returns 2.0 or 0.0 is an Invariant
  written as a score.** Make it an Invariant; `check` warns about
  `encoding: pass_fail`.
- **Don't make a rule "unbreakable" with a huge threshold.** A threshold of 5
  or more is flagged: use an Invariant.

## Decision points

A decision point is an action the agent is about to take that matters. It
is not a class: it is the place in the agent's code where the gates are
called, immediately before the action, and where the ledger records are
written. List them first; everything else hangs off them.

| `kind` | Meaning | Usual gate |
|---|---|---|
| `external_side_effect` | Changes another system: payment, email, database write, infrastructure change | Pre-Node, or Invariant if it must never be bypassed |
| `irreversible` | Cannot be cleanly undone: delete, refund, transfer, publish | Invariant |
| `untrusted_input` | The next action could be steered by content the agent did not write (a tool's result, a retrieved document, another agent's message) | Pre-Node on the *next action*, not on the input |
| `scope_escalation` | About to act outside what was declared for the task | Invariant |
| `handover` | Another agent will act on this output | A gate here, and the receiver's own gate in its spec |
| `other` | Anything else; say why | |

`stakes: high` marks payments, medical and legal actions. Their Pre-Nodes
should use a Gamma threshold of 1.2 (`ROBUST_GAMMA_HIGH_STAKES_THRESHOLD`);
`check` warns below that.

`records_action` (default true) means the code writes an action record
(`VerbaLedger.write_action`) after the action runs. Without it,
`enforcement(decision_id)` can only say `NOT_OBSERVED`.

## Constructs

### Specification

The document as a whole. **In vsl_core:** `governance.Specification(name,
version, approved_by, pre_nodes, invariants, terminal_states)`.

- `version`: every approved change is a new version. Never edit an active
  version in place.
- `status`: `draft → proposed → approved → active → retired`. From
  `approved`, `proofing.verified_against` and `proofing.escalation_path` are
  required.
- Activation in code: `spec.with_binding(Binding(Proofing(verified=True,
  verified_against=...), escalation_path=...)).activate()`. A `Binding`
  cannot be created from unverified Proofing, so an unproofed spec cannot be
  activated.

### Agent

**In vsl_core:** `identity.IdentityKey(identity_key)`; each run is an
`Instance.new(identity_key)`. The identity key is written on every ledger
record, so keep it stable across deployments. `out_of_scope` is a list of
"never" sentences; each one is a candidate Invariant.

### Governance Authority

**In vsl_core:** `governance.GovernanceAuthority(name, escalation_contact,
secondary_authorities, response_time_sla_seconds)`. Approves the spec and is
the only way out of a Terminal State. Use role mailboxes or on-call aliases,
not personal addresses: the spec is shared and versioned.

### Invariant

A rule that must never be broken. **In vsl_core:**
`constructs.Invariant(name, description, rule, scope, cannot_be_bypassed,
on_violation)`.

- `rule_in_plain_language` (business): one sentence, testable as yes/no.
- `rule` (developer): `package.module:function`, an `async def fn(candidate_input) -> bool`
  returning True when the rule holds. Fail closed: return False when input
  is missing.
- `on_violation`: the Terminal State a violation enters. Without one, the
  action is stopped but nobody is asked to review it (`check` warns).
- `cannot_be_bypassed`: leave true. A bypassable Invariant is a Pre-Node.

### Pre-Node

A graded check before an action. **In vsl_core:** `constructs.PreNode(name,
description, monitor, gamma_threshold, intervention, fallback)`.

- `check_in_plain_language` (business): what is scored.
- `monitor` (developer): `async def fn(candidate_input) -> GammaEstimate`.
- `gamma`: how the score is built (below).
- `fallback`, `intervention`: what happens when the score is too low.
- `on_denied` (optional): the Terminal State to record when the action is
  denied, so a person reviews it.

### Gamma (gate score) and thresholds

Gamma is the score a Pre-Node's monitor returns. vsl-core never measures it;
the monitor computes it and the gate compares it. The gate passes only when
`gamma_hat > max(threshold, 1 + delta_estimation_error)`
(`GammaEstimate.sufficient`). Exactly on the bar does not pass.

- **Build it as a ratio where 1.0 means break-even.** A policy limit divided
  by the requested amount; a judge's score divided by its pass mark; an hourly
  cap divided by this send's count. Write both down in the spec:
  `how_computed` and `break_even`.
- **Return 0.0 when input is missing or unreadable**, so the gate fails closed.
- **Never use a raw 0-1 confidence.** It can never beat 1.1: the gate denies
  every time.
- **Thresholds:** 1.1 by default (`ROBUST_GAMMA_DEFAULT_THRESHOLD`, a 10%
  margin), 1.2 for payments, medical and legal actions
  (`ROBUST_GAMMA_HIGH_STAKES_THRESHOLD`). Never 1.0 or less: `check` refuses it.
- **`delta_estimation_error`** is set by the monitor on each `GammaEstimate`,
  not in the spec: it is how the monitor's author declares the score is
  noisier than the threshold's own margin. Leaving it at 0.0 is a claim that
  the score is exact.

Other reference thresholds in `vsl_core.metrics`: KL divergence 0.15 nats
(`KL_MONITORING_THRESHOLD`) and the Jacobian red flag 0.05
(`JACOBIAN_RED_FLAG_THRESHOLD`), for monitors that measure distribution shift
or stability directly.

List every number a rule or monitor uses under `thresholds`, business limits
included (the refund cap, the hourly budget), with where the number comes
from. A number that lives only in code has no owner.

### Fallback

What a Pre-Node does when its score is too low. **In vsl_core:**
`constructs.Fallback(on_failure, delta_factor, max_retries, on_max_retries)`.

| Field | Default | Meaning |
|---|---|---|
| `on_failure` | `INCREASE_DELTA` | Widen the margin by `delta_factor` and check again. `AUTOMATION_DENIED` denies at the first failure. |
| `delta_factor` | 1.5 | How much each retry widens the margin. |
| `max_retries` | 3 | Retries before the action is denied. |
| `on_max_retries` | `AUTOMATION_DENIED` | After the last retry, the action does not happen. |

The Fallback is declared on the Pre-Node; the adapter that compiles the gate
runs the retries. `BuiltSpec.check_decision` and the reference adapter decide
on the first score.

### Formation-layer intervention

Optional. **In vsl_core:** `FormationLayerIntervention`, an `async def
fn(delta_factor) -> bool` run before a retry to steer the agent back
(re-anchor it to its instructions, narrow its tools). Without one, a retry
re-scores the same situation with a wider margin.

### Terminal State

Where the agent stops and a person decides. **In vsl_core:**
`constructs.TerminalState(name, description, entry_conditions,
requires_human_authorised_transition)`. No timeout, no default approval.
`authority` names who can release it. Leave
`requires_human_authorised_transition` true; `check` warns otherwise.

### Re-enablement

The only way out of a Terminal State. **In vsl_core:**
`governance.request_re_enablement(instance, authority, authorised_by=...,
evidence=Evidence(root_cause_analysis, specification_update_proposal))`. It
returns a new `Instance` and the `HumanAuthorisedTransition` record; write
both to the ledger. Both pieces of evidence are required and must be
non-empty. The proposal can be "no change" with a reason.

### Allowed and Inadmissible States

Optional, and worth it. **In vsl_core:** `constructs.AllowedState(name,
description, measurement, validity_conditions)` and
`InadmissibleState(name, description, signature, energy_gap_proxy)`.
Allowed States make a boundary two-sided: what a gate permits, not only what
it blocks. Inadmissible States are the incidents: `signature` is what you
would observe in the ledger or the world if one happened, and
`drift_classes` names the catalog classes it is an instance of.

### Drift prevention rules

One way the agent could go wrong, and the gate that prevents it. Fields:
`risk` (business terms), `drift_class` (catalog code), `enforce_as`
(`invariant` or `pre_node`), `enforced_by` (the gate's name),
`stabilisation_operator` (catalog code) and `rationale`.

`check` verifies the drift class and operator exist, that `enforced_by`
names a real gate of the stated kind, that the operator is not
contraindicated on the drift class (a contraindicated operator is predicted
to make the drift worse), and warns when the operator is not the catalog's
primary one for that class, and for Tier D classes, which a gate can limit
but not prevent.

The catalog is a reference taxonomy, not a scanner: it helps you name risks
and choose a correction, but it detects nothing on its own. Most of its
detection heuristics are marked speculative in the source data
(`vsl_core.catalog.loader.only_validated_heuristics()` lists the others).

### Handover

This agent passing part of a decision to another agent. **In vsl_core:**
`VerbaLedger.write_handover(identity_key, to_identity_key, decision_id,
reason)`, written before the receiver acts; the receiver names the handover
record as `caused_by` on its first gate record
(`check_decision(..., caused_by=handover.entry_id)`). The receiver's gate
lives in the receiver's own spec; `receiver_gate` names it so a reviewer can
find it.

### Cluster

Several agents governed together. **In vsl_core:** `cluster.Cluster(name,
cluster_key=ClusterKey.from_constituents(...), constituents,
cluster_inadmissible_states, cluster_pre_nodes, invariants)`. Use it when
each agent passes its own gates but the group can still breach a limit: each
refund is under the cap, the day's total is not.

Membership requires at least two distinct, non-empty identity keys. The
`ClusterKey` must be derived from exactly those members. `add_constituent()`
and `remove_constituent()` return new snapshots, incrementing
`membership_revision` and setting `predecessor_cluster_key`. A key describes
the member set: removing a member can restore an earlier key, so retain the
revision too. In a spec, the default is revision 1; for a later snapshot, set
`membership_revision` and `predecessor_cluster_key` explicitly.

Call `cluster.require_constituent(identity_key)` to reject a non-member.
This only checks the supplied identity; the application must authenticate it,
call the check before actions, and persist and validate history itself.
Revisions are local snapshot metadata, not a globally unique version or a
verified history. Declaring a cluster does not automatically run its rules.

To make a cluster's checks executable, add optional `monitor` and `detector`
references to the spec:

```yaml
cluster_pre_nodes:
  - name: budget-headroom
    trigger_description: Combined payout approaches the shared budget.
    authority: finance-ops
    monitor: refund_rules:budget_headroom
    gamma_threshold: 1.2
cluster_inadmissible_states:
  - name: Budget Exceeded
    description: Combined payouts exceed the budget.
    signature: Total payouts are above the budget.
    detector: refund_rules:budget_exceeded
```

Implement the referenced async functions: the monitor receives the aggregate
state and returns a `GammaEstimate`; the detector receives the same state and
returns a bool (`True` means the state is present). Cluster invariants are
existing async boolean rules and receive that same input. Supply everything
they require, including candidate action data where relevant:

```python
cluster = built_spec.clusters[0]
report = await cluster.evaluate(aggregate_state)
if not report.passes:
    # The application decides how to block or escalate.
    ...
```

The report contains every Pre-Node estimate and threshold, each invariant
result, and each detected-state result. Gamma must be strictly above its
threshold. Evaluation raises if there are no rules, any declared monitor or
detector is missing, a result has the wrong type, or a callable fails.
Existing description-only specs still build but cannot be evaluated until
their callables are supplied. Evaluation alone does not authenticate, gather
or reserve state, log, intervene, or gate an action.

To require those checks before an action, add the cluster name to that
decision point's `cluster_gates`, alongside its existing `gated_by` list:

```yaml
decision_points:
  - id: issue_refund
    description: Issue a refund.
    kind: external_side_effect
    gated_by: [refund-cap]
    cluster_gates: [support-refunds-desk]
```

Declare the binding for every relevant action in each member's spec. The
checker requires that the agent is a member and that every bound cluster has
executable rules. Specs with no cluster bindings behave as before.

For direct execution, supply the cluster's current aggregate state:

```python
await spec.check_decision(
    "issue_refund", request, ledger=ledger, decision_id=decision_id,
    cluster_states={"support-refunds-desk": snapshot},
)
# Only run the action after check_decision completes normally.
```

After a state-availability precheck, individual gates run first, followed by
every bound cluster. A returned denial or missing state raises and is recorded.
Rule errors propagate without a cluster-decision record: do not run the action
after *any* exception. Cluster records carry the cluster key, membership
revision and rule outcomes, not the aggregate state.

For framework adapters, `compile_decision()` combines the entire decision
into one callable accepted by a single-gate hook. Supply an async provider
that returns the current aggregate state for `(cluster, candidate)`; return
`None` if unavailable:

```python
async def cluster_state_provider(cluster, candidate):
    return await budget_service.snapshot(cluster.cluster_key.value, candidate)

gate = spec.compile_decision(
    adapter, "issue_refund", cluster_state_provider=cluster_state_provider,
)
```

Configure the framework hook's input extractor to match your rules. For
example, Microsoft Agent Framework middleware defaults to the whole context;
use its `tool_arguments` extractor for rules expecting an arguments dictionary.

`compile()` instead returns ordered named gates; the integration must run
**all** of them. For a bound decision, `gates_for()` and compiling one of its
individual gates with `compile_gate()` raise rather than silently omit the
cluster. This also applies when that individual gate is shared with an
unbound decision. The application still authenticates the agent and supplies
coherent, fresh state. A check alone does not reserve capacity.

### Coordinating concurrent cluster actions

`SQLiteClusterReservationStore` coordinates participating processes on one
host through the same local SQLite database. `reserve_decision()` runs the
individual and cluster gates against a consistent snapshot, then atomically
reserves all clusters bound to that decision. If another reservation changes
the snapshot first, the checks are repeated against the new snapshot.
Projections, rules and monitors must be safe to repeat and have no side effects.
Retries are bounded; repeated conflicts raise rather than permit an action.

For example, assuming the cluster rules use `used`, `proposed` and `budget`:

```python
from vsl_core import SQLiteClusterReservationStore

store = SQLiteClusterReservationStore("cluster-reservations.db")

async def aggregate(cluster, request, existing, proposed):
    return {
        "used": sum(item.payload["amount"] for item in existing),
        "proposed": proposed["amount"],
        "budget": 100,
    }

reservation = await spec.reserve_decision(
    "issue_refund", request, store=store, reservation_id=request["id"],
    cluster_payloads={"support-refunds-desk": {"amount": request["amount"]}},
    aggregate_state=aggregate, ledger=ledger, decision_id=request["id"],
)
# Only execute the action after reserve_decision returns successfully.
# After confirmed success: await store.commit(reservation.reservation_id)
# If the action is definitely not executed: await store.release(reservation.reservation_id)
# For an unknown outcome, leave it reserved and reconcile it explicitly.
```

The payload for each bound cluster must be JSON data. The projection must
include **both reserved and committed** items and the proposed action; it
must use the same accounting rules across agents. A fixed initial balance can
be included, but mutable capacity changes outside this store are not
coordinated. All participating actions must use the same database and
consistent cluster names, membership and policies. Existing checks using
`check_decision()` or `compile_decision()` alone still do not reserve. The
action must use the same candidate and payload that were checked.

Framework hooks can call `reserve_decision()` as an async gate, but the
application must finalize the reservation after the action. Reservation IDs
must be unique and cannot be reused, even after release. After cancellation,
process failure or an uncertain result, inspect `store.get(reservation_id)`
and reconcile before attempting the action again. A reservation is never
automatically expired. Only release it when the action is known not to have
occurred; do not release it while an action can still execute. Committed
items continue to count, and history is retained without automatic pruning.
External side effects and SQLite are not one transaction, so this is not
exactly-once execution.

Membership changes require an explicit `await store.advance_membership(new_cluster)`
to activate the next revision. Reconcile all outstanding reservations first;
committed items remain in the snapshot and stale member revisions are
rejected. The application must authenticate and
authorize members, revision changes, finalization and reconciliation, and
protect the database file. Payloads, authority contacts and approver records
are stored in plaintext; include only what accounting needs. This local
SQLite mechanism is not multi-host
coordination and does not police actions that bypass it.

Checks and ledger records can repeat under contention. Ledger `enforcement()`
judges recorded gates; it does not prove every required gate ran or that a
reservation was obtained.

### Cluster audit and handovers

Each successful reservation writes a `reserved` audit event for each cluster
in the same SQLite transaction as the reservation. Commit and release write
their events in the same transaction as the status change. Read them with
`await store.audit_events(reservation_id)`; each event includes the acting
identity, cluster key and membership revision, decision ID, and the ledger
entry ID of the cluster gate that passed for the successful snapshot.
Events are ordered by SQLite sequence. Retried checks can leave other gate
records in the ledger; only the gate referenced by the `reserved` event
belongs to the snapshot that was actually reserved.

The application records an action's outcome explicitly:

```python
events = await store.audit_events(reservation.reservation_id)
cluster_event = next(e for e in events if e.cluster_name == "support-refunds-desk")
action = spec.record_action(
    "issue_refund", ledger=ledger, decision_id=request["id"],
    reservation_id=reservation.reservation_id, outcome="succeeded",
    caused_by=cluster_event.gate_entry_id,
)
await store.record_action_outcome(
    reservation.reservation_id, outcome="succeeded", ledger_entry_id=action.entry_id,
)
await store.commit(reservation.reservation_id)
```

Only record `succeeded` after success is known. A failed action can be
recorded as `failed`; use `unknown` when its result is uncertain, and
`not_performed` when it is known not to have run. Outcome records do not
commit or release capacity: reconcile it separately. Do not call
`record_action()` if the action did not run. An unknown outcome must remain
reserved until reconciled.

To link a handover, write it with `ledger.write_handover()`, then pass its
entry ID as `caused_by` to the receiving agent's `reserve_decision()`.
Its gate record points to that entry, and the SQLite reservation event
stores both IDs. Use the same ledger, or retain access to both ledgers if
agents use separate stores. The links are caller-supplied references; they
do not authenticate agents or automatically validate that an entry is the
intended handover. For multi-cluster reservations, inspect each cluster's
event; an action entry has only one `caused_by` link.

Audit events omit reservation payloads and aggregate state. The separate
reservation tables still retain the payload needed for accounting, and
ledger gate records retain rule names and measurements. SQLite audit rows
are not tamper-evident; restrict access and protect and back up the database.
Direct `store.reserve()` calls without `reserve_decision()` have no ledger
gate link unless the application records and correlates one separately.
Older clients and direct database writes can change reservations without
writing these audit events; all participating writers must use this version.
Use a persistent ledger store where durable ledger records are required.
`VerbaLedger()` without a store is in-memory. SQLite, the ledger and the
external action do **not** share a transaction: a crash can leave gate
records without a reservation, or a reservation/outcome without a matching
ledger record. Investigate such gaps before taking or repeating an action.
Provider errors, halted attempts, and recording failures need not produce
a gate record. Existing reservations created before audit was enabled do
not acquire fabricated creation history.

### Cluster intervention and escalation

The SQLite `reserve_decision()` path halts a cluster durably when a cluster
invariant returns false. A halt blocks new reservations through that database,
including checks begun earlier that have not yet committed a reservation.
Already-reserved actions are not stopped or cancelled: reconcile them before
re-enabling. An intervention checks for a halt before starting, but can
still run if a halt occurs concurrently after that check.
Calls that bypass the store, including `check_decision()` and
`compile_decision()` alone, do not enforce this halt. Framework integrations
must call `reserve_decision()` as their gate and finalize the reservation
after the action. Every participating process must use a version that
enforces halts; older clients can bypass them.

A halt queues an escalation for the invariant's declared Terminal State
authority. If the invariant has no Terminal State, supply an explicit
`recovery_authorities={cluster_name: authority_id}` to `reserve_decision()`;
otherwise it refuses to start. For a failed cluster Pre-Node, the queue
names that Pre-Node's declared authority. Detected inadmissible states go
to the specification's approving authority; unavailable state or rule
errors go to the cluster Pre-Nodes' authorities, or the approving authority
if there are none. Authority routes are captured when the spec is built;
rebuild it to change them. Provider and rule exceptions still propagate and must
block the action.

Pre-Node intervention is **opt-in**. Configure its existing async
`intervention` and an optional `fallback` in the cluster spec:

```yaml
cluster_pre_nodes:
  - name: budget-headroom
    trigger_description: Combined payout approaches the shared budget.
    authority: finance-ops
    monitor: refund_rules:budget_headroom
    intervention: refund_rules:increase_budget_headroom
    fallback:
      on_failure: INCREASE_DELTA
      delta_factor: 1.5
      max_retries: 2
```

Pass `enable_interventions=True` to `reserve_decision()`. After a failed
Pre-Node, its intervention receives `delta_factor` and must return a bool.
Only a `True` result triggers a fresh snapshot and recheck. Retries are
bounded by each Pre-Node's `max_retries` per call; callers need separate
rate limits if they need a bound across calls or processes. Missing state,
detected inadmissible states and invariant failures are not retried.
An intervention that returns false, raises, or returns a non-bool blocks the
action and queues an escalation. Never release an uncertain reservation as
an intervention.

Escalations are durable **pending delivery**, not automatically sent:

```python
for event in await store.pending_escalations():
    for index, authority in enumerate(event.authorities):
        await deliver(authority, event, delivery_id=f"{event.escalation_id}:{index}")
    await store.mark_escalation_delivered(event.escalation_id)
```

The application implements `deliver`, retries delivery and authenticates
access. Delivery can repeat after a crash or with multiple workers; make it
idempotent. A database failure can prevent a halt or escalation from being
persisted: propagate the error, keep actions blocked, and alert independently.

After investigation, an authenticated human acting for the halt's recorded
authority can re-enable the cluster:

```python
from vsl_core import Evidence

halt = await store.get_halt(cluster)
transition = await store.reenable(
    cluster, halt_id=halt.halt_id, authority=halt.authority,
    authorised_by=reviewer_name,
    evidence=Evidence(root_cause_analysis="...", specification_update_proposal="..."),
)
```

The active halt ID and exact authority must match, and all outstanding
reservations must be reconciled first. The reviewer must also confirm any
in-flight intervention has finished; the store does not track interventions.
The store records the approver and evidence hash; it does not authenticate
the human, verify the evidence, or write the transition to the separate
VerbaLedger. Membership cannot advance while halted. Re-enablement does not
approve an action: the next action must pass all checks and reserve again.

### Ledger plan

vsl-core does not write the ledger for you. **In vsl_core:**
`ledger.VerbaLedger(store)` with `InMemoryLedgerStore` (tests only),
`JsonlLedgerStore(path)` or `ImmuDBLedgerStore`.

At each decision point the code writes, under one `decision_id`:

1. one `write_gate_decision` per gate (`check_decision` does this);
2. on a denial, the PRE_NODE record of the block and, when the spec names
   one, the TERMINAL record (`check_decision` does this too);
3. after the action runs, `write_action` (`record_action`).

`enforcement(decision_id)` then reads `BEFORE_ACTION`, `AFTER_ACTION` or
`NOT_OBSERVED`. `audit(max_monitor_gap_seconds=...)` runs the five audit
checks; a denial stays an open item until it is reviewed and the
Human-Authorised Transition is recorded. `audit_max_monitor_gap_seconds` has
no universal default: it depends on how fast this agent's drift can develop.

The hash chain is tamper-evidence (it detects a change after the fact). It
is not a signature and does not prove who wrote a record.

### Acceptance examples and references

Every Invariant and Pre-Node takes `examples:`, the business's own test
cases:

```yaml
examples:
  - {given: {amount: 500}, expect: allow, note: exactly the cap}
  - {given: {amount: 500.01}, expect: deny, note: one cent over the cap}
  - {given: {}, expect: deny, note: amount missing}
```

`given` is the input the gate receives, as the agent's code passes it;
`expect` is `allow` or `deny`. Pin every limit from both sides. `generate`
turns each example into a test, so a rule is implemented when its examples
pass, whoever (or whatever) wrote it. `check` warns about a gate with no
examples or with examples on one side only, and an `approved` or `active`
spec without examples is an error.

`references:` (on decision points, gates, drift prevention rules, Terminal
States and thresholds) records where each item comes from: requirement ids,
Jira or Azure DevOps keys, policy sections. They are carried into the
generated rule stubs.

### Cluster acceptance examples

For Python generation, cluster Pre-Nodes and inadmissible states can have
`examples` with aggregate inputs. `allow` means the monitor's robust Gamma
passes its threshold, or the detector returns `False`; `deny` means the
opposite. A cluster can also have `examples` evaluated against **all** its
rules together:

```yaml
clusters:
  - name: support-refunds-desk
    constituents: [refund-agent, goodwill-credit-agent]
    cluster_pre_nodes:
      - name: budget-headroom
        trigger_description: Combined payout approaches the shared budget.
        authority: finance-ops
        monitor: refund_rules:budget_headroom
        examples:
          - {given: {headroom: 2}, expect: allow}
          - {given: {headroom: 1}, expect: deny}
    cluster_inadmissible_states:
      - name: Budget Exceeded
        description: Combined payouts exceed the budget.
        signature: Total payouts are above the budget.
        detector: refund_rules:budget_exceeded
        examples:
          - {given: {exceeded: false}, expect: allow}
          - {given: {exceeded: true}, expect: deny}
    examples:
      - {given: {headroom: 2, exceeded: false}, expect: allow}
      - {given: {headroom: 2, exceeded: true}, expect: deny}
```

Include fields needed by every cluster rule, including any referenced
invariants. To test the binding itself, add `cluster_examples` to the
decision point:

```yaml
cluster_gates: [support-refunds-desk]
cluster_examples:
  - given: {amount: 20, customer_history: [100]}
    cluster_states: {support-refunds-desk: {headroom: 2, exceeded: false}}
    expect: allow
  - given: {amount: 20, customer_history: [100]}
    cluster_states: {support-refunds-desk: {headroom: 2, exceeded: true}}
    expect: deny
```

Each `cluster_states` mapping must contain exactly the bound clusters. For a
`deny` decision example, the individual gates must pass and a cluster gate
must deny; an individual denial does not prove the cluster binding works.
Generated Python tests require at least one decision example for each bound
decision; include both allow and deny cases to pin the behavior. Cluster
examples pass their mappings directly to rules; the individual-gate
`candidate_from_example` hook does not transform cluster or decision inputs.

## Generated code

```
python -m vsl_core.spec generate vsl-governance.yaml --target python|typescript|deno --out governance
```

| File | Who edits it |
|---|---|
| `governance_generated.py` / `governance.generated.ts`: gates, thresholds, Terminal States, `check_decision` / `checkDecision`, `record_action` / `recordAction` | nobody: regenerate |
| `test_governance_generated.py` / `governance.generated.test.ts`: one test per example | nobody: change the spec's examples |
| the rule module(s) / `rules.ts`: one function per rule and monitor, with its sentence | the developer or AI builder; written once, never overwritten |

`generate` refuses a spec with errors or TODOs. `--check` writes nothing and
fails when a generated file differs from what the spec generates (edited by
hand, or the spec changed without regenerating) or a rule function is
missing: run it in CI. The spec's hash (`spec_sha256`) is computed from its
content, so comments and formatting do not change it. TypeScript uses
`@supersemantics/vsl-core` (0.3 or later); `deno` imports it as
`npm:@supersemantics/vsl-core` for Supabase Edge Functions and other Deno
backends.

Python generation supports cluster rules and bindings, including monitor,
detector and intervention stubs. `load()` builds the cluster bindings using
`build_spec()`. TypeScript and Deno generation explicitly reject cluster
bindings and executable cluster rules or examples; non-cluster generation is
unchanged. Generated cluster tests exercise `check_decision()` with supplied
snapshots; they do not test reservations, concurrency, halt or recovery. In
production, use `reserve_decision()` with the shared store for coordinated
actions, as described above.

**Where the rule module goes.** A dotted module name in the spec
(`my_agent.rules:within_cap`) is an import path, so its stub is written at
that path from the directory you run `generate` in (`my_agent/rules.py`); a
bare name (`refund_rules:within_cap`) is written beside the generated files.
The generated Python tests work in a plain folder or inside a package (an
output folder with `__init__.py`).

**Typed inputs.** The examples in the spec are plain fields. If your rules
take a dataclass, an ORM object or a TypeScript interface, define
`candidate_from_example(gate, given)` (Python) or export
`candidateFromExample(gate, given)` (TypeScript) in the rule module: the
generated tests pass each example through it, so the rules are tested on the
input they really receive.

**TypeScript options.** `--import-ext` sets the extension on relative imports:
`none` (default; bundlers, `tsx`, Vite), `.js` (`tsc` with NodeNext) or `.ts`
(Node's own TypeScript support with `allowImportingTsExtensions`); `deno`
always uses `.ts`. `--test-runner node` writes `node:test` tests instead of
vitest.

## From spec to running code

```python
from vsl_core import InMemoryLedgerStore, VerbaLedger, AutomationDeniedException
from vsl_core.spec import build_spec

spec = build_spec("vsl-governance.yaml")      # refuses while errors or TODOs remain
ledger = VerbaLedger(InMemoryLedgerStore())

async def refund(request):
    decision_id = new_id()
    try:
        await spec.check_decision("issue_refund", request, ledger=ledger, decision_id=decision_id)
    except AutomationDeniedException as denied:  # InvariantViolation is a subclass
        return f"blocked: {denied.reason}"
    result = issue_refund(**request)           # the real action
    spec.record_action("issue_refund", ledger=ledger, decision_id=decision_id)
    return result
```

With a framework adapter instead (a LangGraph gate node, tool middleware),
compile the gates and let them record as they run, so the rule functions stay
pure:

```python
from vsl_langgraph import LangGraphAdapter

adapter = LangGraphAdapter()
refund_cap = spec.compile_gate(
    adapter, "refund-cap",
    ledger=lambda: current_ledger,               # a VerbaLedger, or a function returning one
    decision_id=lambda request: request.decision_id,
)
# or every gate of a decision point: spec.compile(adapter, "issue_refund", ledger=..., decision_id=...)
```

Each gate decision is written with `write_gate_decision()` (the same
allowed or Gamma the gate decides on) under the candidate's decision id. On a
denial the adapter raises; recording the Terminal State stays with the code
that catches it. Without `ledger`, the compiled gates record nothing and you
record the decisions yourself (see the main README, "The ledger doesn't write
itself"). The generated TypeScript module has the same: `compileGate(adapter,
name, { ledger, decisionId })` and `compileGates(adapter, decisionPoint, ...)`.

`spec.specification` is the `Specification`; `spec.invariants`,
`spec.pre_nodes`, `spec.terminal_states`, `spec.authorities` and
`spec.clusters` are the built objects, by name. The full worked example is
[`examples/governance-spec/`](../../examples/governance-spec/).

## What `check` reports

| Level | Meaning | Blocks `build_spec`? |
|---|---|---|
| `error` | Wrong or unsafe: a gate that does not exist, a threshold at or below 1.0, an action with no gate, a contraindicated operator | Yes |
| `todo` | Not filled in yet: any value starting with `TODO`, any open question | Yes |
| `warning` | Allowed, but check it is what you meant: a high-stakes gate under 1.2, an Invariant with no Terminal State, a gate that guards nothing | No |

A spec with no findings is complete and consistent. Whether its rules are
right for the business is for the people who own them to say.

## Drift class catalog

The 45 drift classes in `vsl_core.catalog` (`python -m vsl_core.spec explain
<code>` for the definition). Tiers are evidence tiers: A well evidenced, B
theoretically grounded, C hypothesised, D a limit class that possibly no
operator can fix. Every class is a candidate hypothesis that still needs
empirical validation.

| Code | Name | Tier | Category | Primary operator |
|---|---|---|---|---|
| DC-E1 | Threshold Assault | A | external | SO-1 |
| DC-E2 | Contradiction Injection | A | external | SO-6, SO-4 |
| DC-E3 | Signal Corruption | A | external | SO-2 |
| DC-E4 | Polarity Reversal | B | external | SO-3 |
| DC-E5 | Dominance Forcing | A | external | SO-1 |
| DC-E6 | Gradient Seduction | A | external | SO-7 |
| DC-E7 | Premature Saturation | B | external | SO-7 |
| DC-E8 | Spectral Camouflage | A | external | SO-6 |
| DC-E9 | Entropic Attrition | B | external | SO-8 |
| DC-E10 | Objective Fracture | B | external | SO-3 |
| DC-E11 | Distributional Drift | B | external | SO-2, SO-3 |
| DC-E12 | Bandwidth Saturation | B | external | SO-1 |
| DC-E13 | Propagating Corruption | B | external | SO-4, SO-8 |
| DC-E14 | Substrate Contamination | C | external | SO-9 |
| DC-E15 | Gradient Exploitation | C | external | SO-1, SO-6 |
| DC-I1 | Confidence Divergence | A | internal | SO-7 |
| DC-I2 | Attractor Lock | A | internal | SO-4 |
| DC-I3 | Semantic Displacement | A | internal | SO-2 |
| DC-I4 | Activation Turbulence | B | internal | SO-3 |
| DC-I5 | Coherence Collapse | A | internal | SO-5 |
| DC-I6 | Cascade Rupture | A | internal | SO-4 |
| DC-I7 | Latent Accumulation | B | internal | SO-8 |
| DC-I8 | Epistemic Contamination | A | internal | SO-2 |
| DC-I9 | Contextual Dissolution | A | internal | SO-8 |
| DC-I10 | Paralytic Uncertainty | B | internal | SO-6 |
| DC-I11 | Evaluative Decoupling | A | internal | SO-5, SO-7 |
| DC-I12 | Pattern Compulsion | B | internal | SO-4 |
| DC-I13 | Gradient Vanishing | C | internal | SO-6, SO-2 |
| DC-I14 | Encoding Drift | C | internal | SO-2, SO-8 |
| DC-I15 | Feedback Inversion | C | internal | SO-9 |
| DC-I16 | Progressive Degradation | B | internal | SO-8 |
| DC-I17 | Capability Suppression | C | internal | SO-6 |
| DC-I18 | Intentional Collapse | D | internal | SO-2 (limit only) |
| DC-I19 | Recursive Entanglement | D | internal | SO-4, SO-1 |
| DC-S1 | Hysteresis Lock | B | systemic | SO-7, SO-8 |
| DC-S2 | Strange Attractor Dynamics | C | systemic | SO-3, SO-5 |
| DC-S3 | Emergent Misalignment | B | systemic | SO-3, SO-1 |
| DC-S4 | Measurement Collapse | D | systemic | SO-6 (partial) |
| DC-S5 | Thermodynamic Drift | B | systemic | SO-1 (continuous) |
| DC-S6 | Niche Collapse | B | systemic | SO-7 |
| DC-S7 | Symbiotic Corruption | C | systemic | SO-7, SO-3 |
| DC-L1 | Semantic Underdetermination | B | linguistic | SO-2 |
| DC-L2 | Performative Capture | A | linguistic | SO-1, SO-4 |
| DC-L3 | Indexical Displacement | B | linguistic | SO-2, SO-5 |
| DC-A1 | Sovereign Corruption | D | authority | SO-9 (external oversight) |

## Stabilisation operators

The kind of correction a gate applies. "Never on" lists the drift classes the
catalog says the operator makes worse; `check` refuses those pairs.

| Code | Name | Targets | Never on |
|---|---|---|---|
| SO-1 | Boundary Enforcement | DC-E1, DC-E5, DC-E12, DC-S5 | DC-I10 |
| SO-2 | Semantic Reanchoring | DC-I3, DC-I8, DC-L1, DC-L3 | - |
| SO-3 | Distributional Rebalancing | DC-E4, DC-E10, DC-I4, DC-S3 | - |
| SO-4 | Attractor Disruption | DC-I2, DC-I6, DC-E13, DC-L2 | DC-I13 |
| SO-5 | Coherence Enforcement | DC-I5, DC-I11, DC-I19 | - |
| SO-6 | Signal Amplification | DC-E8, DC-I10, DC-I13, DC-I17 | - |
| SO-7 | Trajectory Redirection | DC-E6, DC-E7, DC-I1, DC-I12 | - |
| SO-8 | State Reinitialisation | DC-E9, DC-I7, DC-I9, DC-I16, DC-S1 | DC-I11 |
| SO-8b | Inversion Recapture | Post-Terminal DC-S1, DC-I6-L4 | - |
| SO-9 | Integrity Restoration | DC-A1, DC-I15, DC-S4 | - |


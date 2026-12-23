import asyncio
import sqlite3
import subprocess
import sys
import threading

import pytest

from vsl_core import (
    Cluster,
    ClusterKey,
    IdentityKey,
    SQLiteClusterReservationStore,
)


def cluster(name="desk"):
    members = (IdentityKey("refund"), IdentityKey("credit"))
    return Cluster(name=name, cluster_key=ClusterKey.from_constituents(members), constituents=members)


async def budget_check(snapshots, payloads):
    for name, items in snapshots.items():
        if sum(item.payload for item in items) + payloads[name] > 100:
            raise ValueError("budget exceeded")


def test_persistent_reservation_lifecycle_counts_uncertain_and_committed(tmp_path):
    async def run():
        path = tmp_path / "reservations.db"
        store = SQLiteClusterReservationStore(path)
        desk = cluster()
        identity = IdentityKey("refund")
        reservation = await store.reserve([desk], identity, "r1", {"desk": 60}, budget_check)
        assert reservation.status == "reserved"
        reopened = SQLiteClusterReservationStore(path)
        assert (await reopened.get("r1")).items[0].payload == 60
        with pytest.raises(ValueError, match="budget exceeded"):
            await reopened.reserve([desk], identity, "r2", {"desk": 50}, budget_check)
        assert (await reopened.commit("r1")).status == "committed"
        assert (await reopened.commit("r1")).status == "committed"
        with pytest.raises(ValueError, match="budget exceeded"):
            await reopened.reserve([desk], identity, "r2", {"desk": 50}, budget_check)
        with pytest.raises(ValueError, match="already committed"):
            await reopened.release("r1")
        with pytest.raises(ValueError, match="already exists"):
            await reopened.reserve([desk], identity, "r1", {"desk": 1}, budget_check)
        assert await reopened.get("r2") is None

    asyncio.run(run())


def test_audit_lifecycle_is_durable_and_excludes_reservation_payload(tmp_path):
    async def run():
        path = tmp_path / "reservations.db"
        store = SQLiteClusterReservationStore(path)
        await store.reserve([cluster()], IdentityKey("refund"), "r1", {"desk": {"private": "secret"}},
                            lambda _snapshots, _payloads: asyncio.sleep(0), decision_id="decision")
        await store.record_action_outcome("r1", outcome="unknown", ledger_entry_id="action-entry")
        await store.record_action_outcome("r1", outcome="succeeded", ledger_entry_id="confirmed-entry")
        await store.commit("r1")
        await store.commit("r1")
        events = await SQLiteClusterReservationStore(path).audit_events("r1")
        assert [event.event_type for event in events] == ["reserved", "action_outcome", "action_outcome", "committed"]
        assert [event.outcome for event in events] == [None, "unknown", "succeeded", None]
        assert [event.ledger_entry_id for event in events] == [None, "action-entry", "confirmed-entry", None]
        assert all(event.decision_id == "decision" and event.identity_key == "refund" for event in events)
        assert all(event.cluster_key == cluster().cluster_key.value and event.membership_revision == 1
                   for event in events)
        assert "secret" not in repr(events) and "private" not in repr(events)
        with pytest.raises(KeyError):
            await store.audit_events("missing")
        with pytest.raises(ValueError, match="outcome"):
            await store.record_action_outcome("r1", outcome="maybe")

    asyncio.run(run())


def test_audit_failure_rolls_back_reservation_and_status_change(tmp_path):
    async def run():
        path = tmp_path / "reservations.db"
        store = SQLiteClusterReservationStore(path)
        with sqlite3.connect(path) as db:
            db.execute("CREATE TRIGGER fail_audit BEFORE INSERT ON vsl_cluster_audit_event "
                       "BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END")
        with pytest.raises(sqlite3.IntegrityError, match="audit unavailable"):
            await store.reserve([cluster()], IdentityKey("refund"), "r1", {"desk": 1}, budget_check)
        assert await store.get("r1") is None
        with sqlite3.connect(path) as db:
            db.execute("DROP TRIGGER fail_audit")
        await store.reserve([cluster()], IdentityKey("refund"), "r1", {"desk": 1}, budget_check)
        with sqlite3.connect(path) as db:
            db.execute("CREATE TRIGGER fail_audit BEFORE INSERT ON vsl_cluster_audit_event "
                       "BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END")
        with pytest.raises(sqlite3.IntegrityError, match="audit unavailable"):
            await store.commit("r1")
        assert (await store.get("r1")).status == "reserved"
        assert [event.event_type for event in await store.audit_events("r1")] == ["reserved"]
        with pytest.raises(sqlite3.IntegrityError, match="audit unavailable"):
            await store.record_action_outcome("r1", outcome="unknown")
        with pytest.raises(sqlite3.IntegrityError, match="audit unavailable"):
            await store.release("r1")
        assert (await store.get("r1")).status == "reserved"

    asyncio.run(run())


def test_existing_reservations_are_not_given_fabricated_audit_history(tmp_path):
    async def run():
        path = tmp_path / "reservations.db"
        store = SQLiteClusterReservationStore(path)
        await store.reserve([cluster()], IdentityKey("refund"), "legacy", {"desk": 1}, budget_check)
        with sqlite3.connect(path) as db:
            db.execute("DROP TABLE vsl_cluster_audit_event")
        reopened = SQLiteClusterReservationStore(path)
        assert await reopened.audit_events("legacy") == ()
        await reopened.release("legacy")
        events = await reopened.audit_events("legacy")
        assert [event.event_type for event in events] == ["released"]
        assert events[0].decision_id is None and events[0].gate_entry_id is None

    asyncio.run(run())


def test_release_is_explicit_idempotent_and_frees_capacity(tmp_path):
    async def run():
        store = SQLiteClusterReservationStore(tmp_path / "reservations.db")
        desk, identity = cluster(), IdentityKey("refund")
        await store.reserve([desk], identity, "first", {"desk": 80}, budget_check)
        assert (await store.release("first")).status == "released"
        assert (await store.release("first")).status == "released"
        with pytest.raises(ValueError, match="already released"):
            await store.commit("first")
        with pytest.raises(ValueError, match="already exists"):
            await store.reserve([desk], identity, "first", {"desk": 1}, budget_check)
        assert (await store.reserve([desk], identity, "second", {"desk": 80}, budget_check)).status == "reserved"
        with pytest.raises(KeyError):
            await store.release("missing")

    asyncio.run(run())


def test_membership_advance_retains_reservations_and_rejects_stale_membership(tmp_path):
    async def run():
        store = SQLiteClusterReservationStore(tmp_path / "reservations.db")
        original = cluster()
        identity = IdentityKey("refund")
        await store.reserve([original], identity, "first", {"desk": 80}, budget_check)
        revised = original.add_constituent(IdentityKey("new"))
        with pytest.raises(ValueError, match="different registered membership"):
            await store.reserve([revised], identity, "second", {"desk": 10}, budget_check)
        with pytest.raises(ValueError, match="outstanding reservations"):
            await store.advance_membership(revised)
        await store.commit("first")
        await store.advance_membership(revised)
        with pytest.raises(ValueError, match="different registered membership"):
            await store.reserve([original], identity, "second", {"desk": 10}, budget_check)
        with pytest.raises(ValueError, match="budget exceeded"):
            await store.reserve([revised], identity, "second", {"desk": 30}, budget_check)
        result = await store.reserve([revised], identity, "second", {"desk": 20}, budget_check)
        assert result.items[0].membership_revision == 2
        with pytest.raises(ValueError, match="advance exactly one revision"):
            await store.advance_membership(original)

    asyncio.run(run())


def test_multi_cluster_reservation_is_all_or_nothing(tmp_path):
    async def run():
        store = SQLiteClusterReservationStore(tmp_path / "reservations.db")
        first, second = cluster("first"), cluster("second")
        identity = IdentityKey("refund")
        await store.reserve([second], identity, "existing", {"second": 80}, budget_check)
        with pytest.raises(ValueError, match="budget exceeded"):
            await store.reserve([first, second], identity, "failed", {"first": 10, "second": 30}, budget_check)
        assert await store.get("failed") is None
        result = await store.reserve([first, second], identity, "ok", {"first": 90, "second": 20}, budget_check)
        assert {item.cluster_name for item in result.items} == {"first", "second"}
        await store.release("ok")
        assert all(item.status == "released" for item in (await store.get("ok")).items)
        events = await store.audit_events("ok")
        assert [(event.event_type, event.cluster_name) for event in events] == [
            ("reserved", "first"), ("reserved", "second"), ("released", "first"), ("released", "second")
        ]

    asyncio.run(run())


def test_concurrent_multi_cluster_reservations_do_not_partially_succeed(tmp_path):
    async def run():
        store = SQLiteClusterReservationStore(tmp_path / "reservations.db")
        first, second = cluster("first"), cluster("second")
        ready = asyncio.Event()
        calls = 0

        async def synchronized_check(snapshots, payloads):
            nonlocal calls
            calls += 1
            if calls <= 2:
                if calls == 2:
                    ready.set()
                await ready.wait()
            await budget_check(snapshots, payloads)

        async def reserve(name):
            return await store.reserve([first, second], IdentityKey("refund"), name,
                                       {"first": 60, "second": 60}, synchronized_check)

        results = await asyncio.gather(reserve("one"), reserve("two"), return_exceptions=True)
        successes = [result for result in results if not isinstance(result, BaseException)]
        failures = [result for result in results if isinstance(result, BaseException)]
        assert len(successes) == 1 and len(successes[0].items) == 2
        assert len(failures) == 1 and str(failures[0]) == "budget exceeded"
        assert calls >= 3

    asyncio.run(run())


def test_invalid_reservations_fail_before_checking(tmp_path):
    async def run():
        store = SQLiteClusterReservationStore(tmp_path / "reservations.db")
        desk = cluster()
        with pytest.raises(ValueError, match="not a constituent"):
            await store.reserve([desk], IdentityKey("outsider"), "x", {"desk": 1}, budget_check)
        with pytest.raises(ValueError, match="exactly one"):
            await store.reserve([desk], IdentityKey("refund"), "x", {}, budget_check)
        with pytest.raises(ValueError):
            await store.reserve([desk], IdentityKey("refund"), "x", {"desk": float("nan")}, budget_check)
        with pytest.raises(TypeError, match="keys must be strings"):
            await store.reserve([desk], IdentityKey("refund"), "x", {"desk": {1: "value"}}, budget_check)
        async def false_check(_snapshots, _payloads):
            return False
        with pytest.raises(TypeError, match="return None"):
            await store.reserve([desk], IdentityKey("refund"), "x", {"desk": 1}, false_check)
        assert await store.get("x") is None

    asyncio.run(run())
    with pytest.raises(ValueError, match="persistent"):
        SQLiteClusterReservationStore(":memory:")
    with pytest.raises(ValueError, match="not a URI"):
        SQLiteClusterReservationStore("file::memory:?cache=shared")


def test_cancellation_waits_for_inflight_reservation_transaction(tmp_path):
    async def run():
        store = SQLiteClusterReservationStore(tmp_path / "reservations.db")
        started = threading.Event()
        proceed = threading.Event()
        insert = store._insert_if_current

        def delayed_insert(*args):
            started.set()
            if not proceed.wait(10):
                raise TimeoutError("test transaction did not proceed")
            return insert(*args)

        store._insert_if_current = delayed_insert
        task = asyncio.create_task(store.reserve([cluster()], IdentityKey("refund"), "uncertain",
                                                  {"desk": 50}, budget_check))
        assert await asyncio.to_thread(started.wait, 10)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        proceed.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert (await store.get("uncertain")).status == "reserved"

    asyncio.run(run())


def test_core_remains_importable_without_sqlite(tmp_path):
    script = """
import builtins, sys
original = builtins.__import__
def guarded(name, *args, **kwargs):
    if name == 'sqlite3':
        raise ModuleNotFoundError('sqlite3 unavailable')
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
from vsl_core import SQLiteClusterReservationStore
try:
    SQLiteClusterReservationStore(sys.argv[1])
except ModuleNotFoundError as exc:
    assert str(exc) == 'sqlite3 unavailable'
else:
    raise AssertionError('missing sqlite3 must be reported')
"""
    subprocess.run([sys.executable, "-c", script, str(tmp_path / "reservations.db")],
                   check=True, capture_output=True, text=True, timeout=30)


def test_halt_blocks_other_processes_and_multi_cluster_reservations(tmp_path):
    from vsl_core import ClusterHalted, GovernanceAuthority

    path = tmp_path / "reservations.db"
    store = SQLiteClusterReservationStore(path)
    desk, other = cluster(), cluster("other")
    identity = IdentityKey("refund")

    async def setup():
        await store.halt(desk, identity, decision_id="denied", invariant_name="limit",
                         terminal_state_name="blocked", authority=GovernanceAuthority("Ops", "ops@example.invalid"),
                         reason="invariant violated")
        with pytest.raises(ClusterHalted):
            await store.reserve([other, desk], identity, "multi", {"other": 1, "desk": 1}, budget_check)
        assert await store.get("multi") is None

    asyncio.run(setup())
    script = """
import asyncio, sys
from vsl_core import Cluster, ClusterHalted, ClusterKey, IdentityKey, SQLiteClusterReservationStore
async def main():
    members = (IdentityKey('refund'), IdentityKey('credit'))
    desk = Cluster('desk', ClusterKey.from_constituents(members), members)
    async def check(snapshots, payloads): pass
    try:
        await SQLiteClusterReservationStore(sys.argv[1]).reserve([desk], members[0], 'other-process', {'desk': 1}, check)
    except ClusterHalted:
        print('halted')
        return
    raise AssertionError('halt was bypassed')
asyncio.run(main())
"""
    result = subprocess.run([sys.executable, "-c", script, str(path)], check=True,
                            capture_output=True, text=True, timeout=30)
    assert result.stdout.strip() == "halted"


def test_halt_and_escalation_are_atomic_on_storage_failure(tmp_path):
    from vsl_core import GovernanceAuthority

    path = tmp_path / "reservations.db"
    store = SQLiteClusterReservationStore(path)
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TRIGGER fail_escalation BEFORE INSERT ON vsl_cluster_escalation "
            "BEGIN SELECT RAISE(FAIL, 'escalation unavailable'); END"
        )

    async def run():
        desk = cluster()
        with pytest.raises(sqlite3.IntegrityError, match="escalation unavailable"):
            await store.halt(desk, IdentityKey("refund"), decision_id="denied", invariant_name="limit",
                             terminal_state_name="blocked",
                             authority=GovernanceAuthority("Ops", "ops@example.invalid"), reason="invariant violated")
        assert await store.get_halt(desk) is None
        assert await store.pending_escalations() == ()

    asyncio.run(run())


def test_halt_rejects_an_authority_that_cannot_round_trip(tmp_path):
    from vsl_core import GovernanceAuthority

    store = SQLiteClusterReservationStore(tmp_path / "reservations.db")

    async def run():
        desk = cluster()
        authority = GovernanceAuthority("Ops", "ops@example.invalid", response_time_sla_seconds=float("nan"))
        with pytest.raises(ValueError, match="finite and positive"):
            await store.halt(desk, IdentityKey("refund"), decision_id="denied", invariant_name="limit",
                             terminal_state_name="blocked", authority=authority, reason="invariant violated")
        assert await store.get_halt(desk) is None

    asyncio.run(run())


def test_concurrent_processes_cannot_reserve_same_capacity(tmp_path):
    path = tmp_path / "reservations.db"
    SQLiteClusterReservationStore(path)
    script = """
import asyncio, sys
from vsl_core import Cluster, ClusterKey, IdentityKey, SQLiteClusterReservationStore
async def main():
    members = (IdentityKey('refund'), IdentityKey('credit'))
    desk = Cluster('desk', ClusterKey.from_constituents(members), members)
    store = SQLiteClusterReservationStore(sys.argv[1])
    async def check(snapshots, payloads):
        await asyncio.sleep(0.15)
        if sum(item.payload for item in snapshots['desk']) + payloads['desk'] > 100:
            raise ValueError('budget exceeded')
    try:
        await store.reserve([desk], members[0], sys.argv[2], {'desk': 60}, check)
        print('reserved')
    except ValueError as exc:
        if str(exc) != 'budget exceeded':
            raise
        print('denied')
asyncio.run(main())
"""
    processes = [
        subprocess.Popen([sys.executable, "-c", script, str(path), name],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for name in ("first", "second")
    ]
    outputs = [process.communicate(timeout=30) for process in processes]
    assert all(process.returncode == 0 for process in processes), outputs
    assert sorted(stdout.strip() for stdout, _ in outputs) == ["denied", "reserved"]

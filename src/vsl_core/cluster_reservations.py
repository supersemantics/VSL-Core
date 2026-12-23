"""Durable, same-host coordination of cluster reservations using SQLite."""

from __future__ import annotations

import asyncio
import json
import math
import time
import uuid
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Mapping, Sequence

from .cluster import Cluster
from .exceptions import ClusterHalted
from .governance import GovernanceAuthority, HumanAuthorisedTransition
from .identity import Evidence, IdentityKey

if TYPE_CHECKING:
    import sqlite3


@dataclass(frozen=True)
class ClusterReservationItem:
    reservation_id: str
    identity_key: str
    cluster_name: str
    cluster_key: str
    membership_revision: int
    status: str
    payload: Any


@dataclass(frozen=True)
class ClusterReservation:
    reservation_id: str
    identity_key: str
    status: str
    items: tuple[ClusterReservationItem, ...]


@dataclass(frozen=True)
class ClusterAuditEvent:
    sequence: int
    timestamp: float
    event_type: str
    reservation_id: str
    identity_key: str
    cluster_name: str
    cluster_key: str
    membership_revision: int
    decision_id: str | None
    gate_entry_id: str | None
    caused_by_entry_id: str | None
    outcome: str | None
    ledger_entry_id: str | None


@dataclass(frozen=True)
class ClusterHalt:
    halt_id: str
    cluster_name: str
    cluster_key: str
    membership_revision: int
    invariant_name: str
    terminal_state_name: str | None
    authority: GovernanceAuthority
    identity_key: str
    decision_id: str


@dataclass(frozen=True)
class ClusterEscalation:
    escalation_id: str
    cluster_name: str
    cluster_key: str
    membership_revision: int
    identity_key: str
    decision_id: str
    authorities: tuple[GovernanceAuthority, ...]
    reason: str


ClusterSnapshot = Mapping[str, tuple[ClusterReservationItem, ...]]
ReservationCheck = Callable[[ClusterSnapshot, Mapping[str, Any]], Awaitable[None]]


def _validate_payload(value: Any) -> None:
    if value is None or type(value) in (str, bool, int):
        return
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError("Reservation payload numbers must be finite.")
        return
    if type(value) is list:
        for item in value:
            _validate_payload(item)
        return
    if type(value) is dict:
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError("Reservation payload object keys must be strings.")
            _validate_payload(item)
        return
    raise TypeError("Reservation payloads must contain only JSON values.")


async def _run_transaction(function: Callable[..., Any], *args: Any) -> Any:
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError as cancelled:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        try:
            task.result()
        except Exception as error:
            raise error from cancelled
        raise


class SQLiteClusterReservationStore:
    """Coordinate reservations across processes sharing one local SQLite file.

    All participating actions must use the same database and account for both
    reserved and committed items in their checks. No action is performed by
    this store. An uncertain outcome must remain reserved until reconciled.
    Active cluster halts prevent new reservations, not already-started actions.
    """

    def __init__(self, path: str | Path, *, timeout: float = 5.0) -> None:
        self.path = str(path)
        if not self.path or self.path == ":memory:" or self.path.startswith("file:"):
            raise ValueError("A persistent SQLite database filesystem path is required, not a URI.")
        if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                or not math.isfinite(timeout) or timeout <= 0):
            raise ValueError("timeout must be a positive number.")
        self.timeout = float(timeout)
        with closing(self._connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS vsl_cluster_state (
                    name TEXT PRIMARY KEY,
                    cluster_key TEXT NOT NULL,
                    membership_revision INTEGER NOT NULL,
                    version INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS vsl_cluster_reservation (
                    reservation_id TEXT PRIMARY KEY,
                    identity_key TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('reserved', 'committed', 'released'))
                );
                CREATE TABLE IF NOT EXISTS vsl_cluster_reservation_item (
                    reservation_id TEXT NOT NULL REFERENCES vsl_cluster_reservation(reservation_id),
                    cluster_name TEXT NOT NULL REFERENCES vsl_cluster_state(name),
                    cluster_key TEXT NOT NULL,
                    membership_revision INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY (reservation_id, cluster_name)
                );
                CREATE INDEX IF NOT EXISTS vsl_cluster_item_cluster
                    ON vsl_cluster_reservation_item(cluster_name);
                CREATE TABLE IF NOT EXISTS vsl_cluster_audit_event (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL NOT NULL,
                    event_type TEXT NOT NULL,
                    reservation_id TEXT NOT NULL REFERENCES vsl_cluster_reservation(reservation_id),
                    identity_key TEXT NOT NULL,
                    cluster_name TEXT NOT NULL,
                    cluster_key TEXT NOT NULL,
                    membership_revision INTEGER NOT NULL,
                    decision_id TEXT,
                    gate_entry_id TEXT,
                    caused_by_entry_id TEXT,
                    outcome TEXT,
                    ledger_entry_id TEXT
                );
                CREATE INDEX IF NOT EXISTS vsl_cluster_audit_reservation
                    ON vsl_cluster_audit_event(reservation_id, sequence);
                CREATE UNIQUE INDEX IF NOT EXISTS vsl_cluster_audit_creation
                    ON vsl_cluster_audit_event(reservation_id, cluster_name) WHERE event_type = 'reserved';
                CREATE TABLE IF NOT EXISTS vsl_cluster_halt (
                    halt_id TEXT PRIMARY KEY,
                    cluster_name TEXT NOT NULL REFERENCES vsl_cluster_state(name),
                    cluster_key TEXT NOT NULL,
                    membership_revision INTEGER NOT NULL,
                    invariant_name TEXT NOT NULL,
                    terminal_state_name TEXT,
                    authority TEXT NOT NULL,
                    identity_key TEXT NOT NULL,
                    decision_id TEXT NOT NULL,
                    cleared_at REAL,
                    authorised_by TEXT,
                    evidence_hash TEXT
                );
                CREATE UNIQUE INDEX IF NOT EXISTS vsl_cluster_one_active_halt
                    ON vsl_cluster_halt(cluster_name) WHERE cleared_at IS NULL;
                CREATE TABLE IF NOT EXISTS vsl_cluster_escalation (
                    escalation_id TEXT PRIMARY KEY,
                    cluster_name TEXT NOT NULL REFERENCES vsl_cluster_state(name),
                    cluster_key TEXT NOT NULL,
                    membership_revision INTEGER NOT NULL,
                    identity_key TEXT NOT NULL,
                    decision_id TEXT NOT NULL,
                    authorities TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    delivered INTEGER NOT NULL DEFAULT 0 CHECK (delivered IN (0, 1))
                );
            """)

    def _connect(self) -> sqlite3.Connection:
        import sqlite3

        db = sqlite3.connect(self.path, timeout=self.timeout)
        db.execute("PRAGMA foreign_keys = ON")
        return db

    @staticmethod
    def _check_cluster(cluster: Cluster) -> None:
        if not isinstance(cluster, Cluster):
            raise TypeError("Each cluster must be a Cluster.")
        if not isinstance(cluster.name, str) or not cluster.name.strip():
            raise ValueError("A reserved cluster must have a non-empty name.")

    @staticmethod
    def _ensure_revision(db: sqlite3.Connection, cluster: Cluster) -> int:
        row = db.execute(
            "SELECT cluster_key, membership_revision, version FROM vsl_cluster_state WHERE name = ?",
            (cluster.name,),
        ).fetchone()
        if row is None:
            db.execute("INSERT INTO vsl_cluster_state VALUES (?, ?, ?, 0)",
                       (cluster.name, cluster.cluster_key.value, cluster.membership_revision))
            return 0
        if row[0] != cluster.cluster_key.value or row[1] != cluster.membership_revision:
            raise ValueError(f"Cluster {cluster.name!r} has a different registered membership revision.")
        return row[2]

    @staticmethod
    def _active_halt(db: sqlite3.Connection, cluster_name: str) -> ClusterHalt | None:
        row = db.execute(
            "SELECT halt_id, cluster_name, cluster_key, membership_revision, invariant_name, "
            "terminal_state_name, authority, identity_key, decision_id FROM vsl_cluster_halt "
            "WHERE cluster_name = ? AND cleared_at IS NULL", (cluster_name,)
        ).fetchone()
        if row is None:
            return None
        authority = json.loads(row[6])
        authority["secondary_authorities"] = tuple(authority["secondary_authorities"])
        return ClusterHalt(*row[:6], GovernanceAuthority(**authority), *row[7:])

    @classmethod
    def _require_running(cls, db: sqlite3.Connection, cluster: Cluster, identity_key: IdentityKey) -> None:
        halt = cls._active_halt(db, cluster.name)
        if halt is not None:
            raise ClusterHalted(reason=f"Cluster {cluster.name!r} is halted pending human re-enablement",
                                identity_key=identity_key.value, cluster_name=cluster.name, halt_id=halt.halt_id)

    @staticmethod
    def _insert_escalation(db: sqlite3.Connection, cluster: Cluster, identity_key: IdentityKey,
                           decision_id: str, authorities: tuple[GovernanceAuthority, ...], reason: str) -> ClusterEscalation:
        escalation = ClusterEscalation(str(uuid.uuid4()), cluster.name, cluster.cluster_key.value,
                                      cluster.membership_revision, identity_key.value, decision_id,
                                      authorities, reason)
        db.execute(
            "INSERT INTO vsl_cluster_escalation "
            "(escalation_id, cluster_name, cluster_key, membership_revision, identity_key, decision_id, authorities, reason) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (escalation.escalation_id, cluster.name, cluster.cluster_key.value, cluster.membership_revision,
             identity_key.value, decision_id, json.dumps([asdict(authority) for authority in authorities]), reason),
        )
        return escalation

    @staticmethod
    def _items(db: sqlite3.Connection, *, cluster_name: str | None = None,
               reservation_id: str | None = None) -> tuple[ClusterReservationItem, ...]:
        if cluster_name is not None:
            where = "i.cluster_name = ? AND r.status IN ('reserved', 'committed')"
            value = cluster_name
        else:
            where = "i.reservation_id = ?"
            value = reservation_id
        rows = db.execute(
            "SELECT i.reservation_id, r.identity_key, i.cluster_name, i.cluster_key, "
            "i.membership_revision, r.status, i.payload "
            "FROM vsl_cluster_reservation_item i JOIN vsl_cluster_reservation r "
            "ON r.reservation_id = i.reservation_id WHERE " + where + " ORDER BY i.rowid",
            (value,),
        ).fetchall()
        return tuple(ClusterReservationItem(*row[:-1], json.loads(row[-1])) for row in rows)

    def _snapshot(self, clusters: Sequence[Cluster], reservation_id: str,
                  identity_key: IdentityKey) -> tuple[dict[str, int], dict[str, tuple[ClusterReservationItem, ...]]]:
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM vsl_cluster_reservation WHERE reservation_id = ?", (reservation_id,)).fetchone():
                raise ValueError(f"Reservation {reservation_id!r} already exists; inspect it before acting.")
            versions = {cluster.name: self._ensure_revision(db, cluster) for cluster in clusters}
            for cluster in clusters:
                self._require_running(db, cluster, identity_key)
            snapshots = {cluster.name: self._items(db, cluster_name=cluster.name) for cluster in clusters}
            db.commit()
        return versions, snapshots

    def _insert_if_current(self, clusters: Sequence[Cluster], versions: Mapping[str, int],
                           reservation_id: str, identity_key: IdentityKey, payloads: Mapping[str, str],
                           decision_id: str | None, gate_entries: Mapping[str, str] | None,
                           caused_by_entry_id: str | None) -> bool:
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM vsl_cluster_reservation WHERE reservation_id = ?", (reservation_id,)).fetchone():
                raise ValueError(f"Reservation {reservation_id!r} already exists; inspect it before acting.")
            for cluster in clusters:
                self._require_running(db, cluster, identity_key)
            if any(self._ensure_revision(db, cluster) != versions[cluster.name] for cluster in clusters):
                return False
            db.execute("INSERT INTO vsl_cluster_reservation VALUES (?, ?, 'reserved')",
                       (reservation_id, identity_key.value))
            for cluster in clusters:
                db.execute("INSERT INTO vsl_cluster_reservation_item VALUES (?, ?, ?, ?, ?)",
                           (reservation_id, cluster.name, cluster.cluster_key.value,
                            cluster.membership_revision, payloads[cluster.name]))
                db.execute(
                    "INSERT INTO vsl_cluster_audit_event "
                    "(timestamp, event_type, reservation_id, identity_key, cluster_name, cluster_key, "
                    "membership_revision, decision_id, gate_entry_id, caused_by_entry_id) "
                    "VALUES (?, 'reserved', ?, ?, ?, ?, ?, ?, ?, ?)",
                    (time.time(), reservation_id, identity_key.value, cluster.name, cluster.cluster_key.value,
                     cluster.membership_revision, decision_id,
                     gate_entries[cluster.name] if gate_entries is not None else None, caused_by_entry_id),
                )
                db.execute("UPDATE vsl_cluster_state SET version = version + 1 WHERE name = ?", (cluster.name,))
            db.commit()
            return True

    async def reserve(self, clusters: Sequence[Cluster], identity_key: IdentityKey, reservation_id: str,
                      payloads: Mapping[str, Any], check: ReservationCheck, *,
                      decision_id: str | None = None,
                      _audit_gate_entries: Mapping[str, str] | None = None,
                      _audit_caused_by: str | None = None) -> ClusterReservation:
        """Check a consistent snapshot and atomically reserve all clusters.

        ``check`` must raise on denial; it can be called more than once after
        contention. Payloads must be JSON values. A returned reservation is not
        a substitute for authenticating the caller or checking its action.
        """
        clusters = tuple(clusters)
        if not clusters:
            raise ValueError("At least one cluster is required.")
        for cluster in clusters:
            self._check_cluster(cluster)
            cluster.require_constituent(identity_key)
        names = [cluster.name for cluster in clusters]
        if len(set(names)) != len(names):
            raise ValueError("Cluster names in a reservation must be unique.")
        if not isinstance(reservation_id, str) or not reservation_id.strip():
            raise ValueError("reservation_id must be a non-empty string.")
        if not isinstance(payloads, Mapping) or set(payloads) != set(names):
            raise ValueError("payloads must contain exactly one entry per cluster.")
        if not callable(check):
            raise TypeError("check must be callable.")
        if decision_id is not None and (not isinstance(decision_id, str) or not decision_id.strip()):
            raise ValueError("decision_id must be a non-empty string.")
        if (_audit_caused_by is not None
                and (not isinstance(_audit_caused_by, str) or not _audit_caused_by.strip())):
            raise ValueError("The causal entry ID must be a non-empty string.")
        for name in names:
            _validate_payload(payloads[name])
        encoded = {name: json.dumps(payloads[name], allow_nan=False, sort_keys=True) for name in names}
        for _ in range(32):
            versions, snapshots = await _run_transaction(self._snapshot, clusters, reservation_id, identity_key)
            checked = await check(snapshots, {name: json.loads(encoded[name]) for name in names})
            if checked is not None:
                raise TypeError("The reservation check must return None on success and raise on denial.")
            gate_entries = None if _audit_gate_entries is None else dict(_audit_gate_entries)
            if gate_entries is not None and (set(gate_entries) != set(names)
                                             or any(not isinstance(value, str) or not value.strip()
                                                    for value in gate_entries.values())):
                raise ValueError("A successful cluster check must provide one ledger gate entry per cluster.")
            if await _run_transaction(self._insert_if_current, clusters, versions, reservation_id,
                                      identity_key, encoded, decision_id, gate_entries, _audit_caused_by):
                items = tuple(
                    ClusterReservationItem(reservation_id, identity_key.value, cluster.name,
                                           cluster.cluster_key.value, cluster.membership_revision,
                                           "reserved", json.loads(encoded[cluster.name]))
                    for cluster in clusters
                )
                return ClusterReservation(reservation_id, identity_key.value, "reserved", items)
        raise RuntimeError("Cluster reservation could not be made after repeated concurrent changes.")

    def _get(self, reservation_id: str) -> ClusterReservation | None:
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            row = db.execute("SELECT identity_key, status FROM vsl_cluster_reservation WHERE reservation_id = ?",
                             (reservation_id,)).fetchone()
            if row is None:
                return None
            return ClusterReservation(reservation_id, row[0], row[1], self._items(db, reservation_id=reservation_id))

    async def get(self, reservation_id: str) -> ClusterReservation | None:
        """Read a reservation, including one whose outcome needs reconciliation."""
        return await asyncio.to_thread(self._get, reservation_id)

    @staticmethod
    def _append_reservation_events(db: sqlite3.Connection, reservation_id: str, event_type: str,
                                   outcome: str | None = None, ledger_entry_id: str | None = None) -> None:
        db.execute(
            "INSERT INTO vsl_cluster_audit_event "
            "(timestamp, event_type, reservation_id, identity_key, cluster_name, cluster_key, membership_revision, "
            "decision_id, gate_entry_id, caused_by_entry_id, outcome, ledger_entry_id) "
            "SELECT ?, ?, i.reservation_id, r.identity_key, i.cluster_name, i.cluster_key, i.membership_revision, "
            "a.decision_id, a.gate_entry_id, a.caused_by_entry_id, ?, ? "
            "FROM vsl_cluster_reservation_item i JOIN vsl_cluster_reservation r "
            "ON r.reservation_id = i.reservation_id LEFT JOIN vsl_cluster_audit_event a "
            "ON a.reservation_id = i.reservation_id AND a.cluster_name = i.cluster_name AND a.event_type = 'reserved' "
            "WHERE i.reservation_id = ?",
            (time.time(), event_type, outcome, ledger_entry_id, reservation_id),
        )

    def _audit_events(self, reservation_id: str) -> tuple[ClusterAuditEvent, ...]:
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            if db.execute("SELECT 1 FROM vsl_cluster_reservation WHERE reservation_id = ?",
                          (reservation_id,)).fetchone() is None:
                raise KeyError(f"No reservation {reservation_id!r}.")
            rows = db.execute(
                "SELECT sequence, timestamp, event_type, reservation_id, identity_key, cluster_name, cluster_key, "
                "membership_revision, decision_id, gate_entry_id, caused_by_entry_id, outcome, ledger_entry_id "
                "FROM vsl_cluster_audit_event WHERE reservation_id = ? ORDER BY sequence", (reservation_id,)
            ).fetchall()
            return tuple(ClusterAuditEvent(*row) for row in rows)

    async def audit_events(self, reservation_id: str) -> tuple[ClusterAuditEvent, ...]:
        """Return persisted lifecycle records; older reservations may have no creation record."""
        return await asyncio.to_thread(self._audit_events, reservation_id)

    def _record_action_outcome(self, reservation_id: str, outcome: str, ledger_entry_id: str | None) -> None:
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM vsl_cluster_reservation WHERE reservation_id = ?",
                          (reservation_id,)).fetchone() is None:
                raise KeyError(f"No reservation {reservation_id!r}.")
            self._append_reservation_events(db, reservation_id, "action_outcome", outcome, ledger_entry_id)
            db.commit()

    async def record_action_outcome(self, reservation_id: str, *, outcome: str,
                                    ledger_entry_id: str | None = None) -> None:
        """Record a reported outcome without committing or releasing reserved capacity."""
        if outcome not in ("succeeded", "failed", "unknown", "not_performed"):
            raise ValueError("outcome must be succeeded, failed, unknown, or not_performed.")
        if ledger_entry_id is not None and (not isinstance(ledger_entry_id, str) or not ledger_entry_id.strip()):
            raise ValueError("ledger_entry_id must be a non-empty string.")
        await _run_transaction(self._record_action_outcome, reservation_id, outcome, ledger_entry_id)

    def _finish(self, reservation_id: str, status: str) -> ClusterReservation:
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM vsl_cluster_reservation WHERE reservation_id = ?",
                             (reservation_id,)).fetchone()
            if row is None:
                raise KeyError(f"No reservation {reservation_id!r}.")
            if row[0] != status:
                if row[0] != "reserved":
                    raise ValueError(f"Reservation {reservation_id!r} is already {row[0]}.")
                db.execute("UPDATE vsl_cluster_reservation SET status = ? WHERE reservation_id = ?",
                           (status, reservation_id))
                self._append_reservation_events(db, reservation_id, status)
                db.execute(
                    "UPDATE vsl_cluster_state SET version = version + 1 WHERE name IN "
                    "(SELECT cluster_name FROM vsl_cluster_reservation_item WHERE reservation_id = ?)",
                    (reservation_id,),
                )
            result = db.execute("SELECT identity_key FROM vsl_cluster_reservation WHERE reservation_id = ?",
                                (reservation_id,)).fetchone()
            items = self._items(db, reservation_id=reservation_id)
            db.commit()
            return ClusterReservation(reservation_id, result[0], status, items)

    async def commit(self, reservation_id: str) -> ClusterReservation:
        """Mark a known successful action committed; its capacity remains accounted for."""
        return await _run_transaction(self._finish, reservation_id, "committed")

    async def release(self, reservation_id: str) -> ClusterReservation:
        """Release only when the action is known not to have happened."""
        return await _run_transaction(self._finish, reservation_id, "released")

    def _halt(self, cluster: Cluster, identity_key: IdentityKey, decision_id: str, invariant_name: str,
              terminal_state_name: str | None, authority: GovernanceAuthority, reason: str) -> ClusterHalt:
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            self._ensure_revision(db, cluster)
            existing = self._active_halt(db, cluster.name)
            if existing is not None:
                return existing
            halt = ClusterHalt(str(uuid.uuid4()), cluster.name, cluster.cluster_key.value,
                               cluster.membership_revision, invariant_name, terminal_state_name,
                               authority, identity_key.value, decision_id)
            db.execute(
                "INSERT INTO vsl_cluster_halt "
                "(halt_id, cluster_name, cluster_key, membership_revision, invariant_name, terminal_state_name, "
                "authority, identity_key, decision_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (halt.halt_id, halt.cluster_name, halt.cluster_key, halt.membership_revision, halt.invariant_name,
                 halt.terminal_state_name, json.dumps(asdict(authority)), halt.identity_key, halt.decision_id),
            )
            self._insert_escalation(db, cluster, identity_key, decision_id, (authority,), reason)
            db.execute("UPDATE vsl_cluster_state SET version = version + 1 WHERE name = ?", (cluster.name,))
            db.commit()
            return halt

    async def halt(self, cluster: Cluster, identity_key: IdentityKey, *, decision_id: str,
                   invariant_name: str, terminal_state_name: str | None, authority: GovernanceAuthority,
                   reason: str) -> ClusterHalt:
        """Record an invariant halt and pending escalation atomically."""
        self._check_cluster(cluster)
        cluster.require_constituent(identity_key)
        self._check_authorities((authority,))
        if not all(isinstance(value, str) and value.strip() for value in (decision_id, invariant_name, reason)):
            raise ValueError("decision_id, invariant_name and reason must be non-empty strings.")
        return await _run_transaction(self._halt, cluster, identity_key, decision_id, invariant_name,
                                      terminal_state_name, authority, reason)

    def _get_halt(self, cluster: Cluster) -> ClusterHalt | None:
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            row = db.execute("SELECT cluster_key, membership_revision FROM vsl_cluster_state WHERE name = ?",
                             (cluster.name,)).fetchone()
            if row is not None and (row[0], row[1]) != (cluster.cluster_key.value, cluster.membership_revision):
                raise ValueError(f"Cluster {cluster.name!r} has a different registered membership revision.")
            return self._active_halt(db, cluster.name)

    async def get_halt(self, cluster: Cluster) -> ClusterHalt | None:
        self._check_cluster(cluster)
        return await asyncio.to_thread(self._get_halt, cluster)

    @staticmethod
    def _check_authorities(authorities: tuple[GovernanceAuthority, ...]) -> None:
        if not authorities:
            raise ValueError("At least one escalation authority is required.")
        for authority in authorities:
            if not isinstance(authority, GovernanceAuthority):
                raise TypeError("Escalation authorities must be GovernanceAuthority objects.")
            if (not isinstance(authority.name, str) or not authority.name.strip()
                    or not isinstance(authority.escalation_contact, str) or not authority.escalation_contact.strip()):
                raise ValueError("Escalation authority name and contact must be non-empty.")
            if (not isinstance(authority.secondary_authorities, tuple)
                    or any(not isinstance(name, str) or not name.strip()
                           for name in authority.secondary_authorities)):
                raise ValueError("Secondary authorities must be a tuple of non-empty names.")
            sla = authority.response_time_sla_seconds
            if (sla is not None and (isinstance(sla, bool) or not isinstance(sla, (int, float))
                                     or not math.isfinite(sla) or sla <= 0)):
                raise ValueError("Escalation authority response time must be finite and positive.")

    def _escalate(self, cluster: Cluster, identity_key: IdentityKey, decision_id: str,
                  authorities: tuple[GovernanceAuthority, ...], reason: str) -> ClusterEscalation:
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            self._ensure_revision(db, cluster)
            result = self._insert_escalation(db, cluster, identity_key, decision_id, authorities, reason)
            db.commit()
            return result

    async def escalate(self, cluster: Cluster, identity_key: IdentityKey, *, decision_id: str,
                       authorities: Sequence[GovernanceAuthority], reason: str) -> ClusterEscalation:
        """Queue an escalation for the application to deliver."""
        self._check_cluster(cluster)
        cluster.require_constituent(identity_key)
        authorities = tuple(authorities)
        self._check_authorities(authorities)
        if not all(isinstance(value, str) and value.strip() for value in (decision_id, reason)):
            raise ValueError("decision_id and reason must be non-empty strings.")
        return await _run_transaction(self._escalate, cluster, identity_key, decision_id, authorities, reason)

    def _pending_escalations(self) -> tuple[ClusterEscalation, ...]:
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT escalation_id, cluster_name, cluster_key, membership_revision, identity_key, decision_id, "
                "authorities, reason FROM vsl_cluster_escalation WHERE delivered = 0 ORDER BY rowid"
            ).fetchall()
            results = []
            for row in rows:
                authorities = json.loads(row[6])
                for authority in authorities:
                    authority["secondary_authorities"] = tuple(authority["secondary_authorities"])
                results.append(ClusterEscalation(*row[:6], tuple(GovernanceAuthority(**a) for a in authorities), row[7]))
            return tuple(results)

    async def pending_escalations(self) -> tuple[ClusterEscalation, ...]:
        """Return queued incidents; delivery is the application's responsibility."""
        return await asyncio.to_thread(self._pending_escalations)

    def _mark_escalation_delivered(self, escalation_id: str) -> None:
        with closing(self._connect()) as db:
            cursor = db.execute("UPDATE vsl_cluster_escalation SET delivered = 1 WHERE escalation_id = ?",
                                (escalation_id,))
            if cursor.rowcount != 1:
                raise KeyError(f"No escalation {escalation_id!r}.")
            db.commit()

    async def mark_escalation_delivered(self, escalation_id: str) -> None:
        """Mark an escalation delivered only after the application confirms delivery."""
        await _run_transaction(self._mark_escalation_delivered, escalation_id)

    def _reenable(self, cluster: Cluster, halt_id: str, transition: HumanAuthorisedTransition) -> None:
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            self._ensure_revision(db, cluster)
            halt = self._active_halt(db, cluster.name)
            if halt is None or halt.halt_id != halt_id:
                raise ValueError("The specified halt is not the active cluster halt.")
            if transition.authority != halt.authority:
                raise ValueError("The transition authority does not match the halt's declared authority.")
            if db.execute(
                "SELECT 1 FROM vsl_cluster_reservation_item i JOIN vsl_cluster_reservation r "
                "ON r.reservation_id = i.reservation_id WHERE i.cluster_name = ? AND r.status = 'reserved' LIMIT 1",
                (cluster.name,),
            ).fetchone():
                raise ValueError("Reconcile all outstanding reservations before re-enabling the cluster.")
            db.execute("UPDATE vsl_cluster_halt SET cleared_at = ?, authorised_by = ?, evidence_hash = ? "
                       "WHERE halt_id = ?", (time.time(), transition.authorised_by,
                                             transition.authorisation_evidence_hash, halt_id))
            db.execute("UPDATE vsl_cluster_state SET version = version + 1 WHERE name = ?", (cluster.name,))
            db.commit()

    async def reenable(self, cluster: Cluster, *, halt_id: str, authority: GovernanceAuthority,
                       authorised_by: str, evidence: Evidence) -> HumanAuthorisedTransition:
        """Clear an active halt with its declared authority and validated human evidence."""
        self._check_cluster(cluster)
        self._check_authorities((authority,))
        if not isinstance(evidence, Evidence):
            raise TypeError("evidence must be an Evidence object.")
        if not isinstance(halt_id, str) or not halt_id.strip():
            raise ValueError("halt_id must be a non-empty string.")
        if not isinstance(authorised_by, str) or not authorised_by.strip():
            raise ValueError("authorised_by must name a human approver.")
        transition = HumanAuthorisedTransition.authorise(authority, authorised_by=authorised_by, evidence=evidence)
        await _run_transaction(self._reenable, cluster, halt_id, transition)
        return transition

    def _advance_membership(self, cluster: Cluster) -> None:
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT cluster_key, membership_revision FROM vsl_cluster_state WHERE name = ?",
                             (cluster.name,)).fetchone()
            if row is None:
                raise ValueError(f"Cluster {cluster.name!r} has not been registered.")
            if row[0] == cluster.cluster_key.value and row[1] == cluster.membership_revision:
                return
            if row[0] != cluster.predecessor_cluster_key or row[1] + 1 != cluster.membership_revision:
                raise ValueError("Membership must advance exactly one revision from the registered predecessor.")
            if self._active_halt(db, cluster.name) is not None:
                raise ValueError("Re-enable the cluster before advancing membership.")
            if db.execute(
                "SELECT 1 FROM vsl_cluster_reservation_item i JOIN vsl_cluster_reservation r "
                "ON r.reservation_id = i.reservation_id "
                "WHERE i.cluster_name = ? AND r.status = 'reserved' LIMIT 1", (cluster.name,)
            ).fetchone():
                raise ValueError("Reconcile all outstanding reservations before advancing membership.")
            db.execute("UPDATE vsl_cluster_state SET cluster_key = ?, membership_revision = ?, version = version + 1 "
                       "WHERE name = ?", (cluster.cluster_key.value, cluster.membership_revision, cluster.name))
            db.commit()

    async def advance_membership(self, cluster: Cluster) -> None:
        """Activate the next revision after all outstanding reservations are reconciled."""
        self._check_cluster(cluster)
        await _run_transaction(self._advance_membership, cluster)

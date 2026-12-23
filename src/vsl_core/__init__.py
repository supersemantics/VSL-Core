"""vsl-core: the framework-agnostic and model-agnostic foundation of VSL
(VERBA Specification Language) -- a governance vocabulary for deciding
whether an automated system's next action is allowed to happen, and
proving that decision was made.

Zero third-party runtime dependencies. Never imports any agent-framework
package (agents, langgraph, langchain, ...) or model-provider SDK (openai,
anthropic, ...) anywhere under this package. Framework adapters that wire
this vocabulary into a specific agent framework are separate packages
(vsl-<framework>), out of scope here -- see vsl_core.conformance for the
contract those adapters must satisfy.
"""

from ._checks import require_bool
from .cluster import (
    Cluster,
    ClusterEvaluation,
    ClusterInadmissibleState,
    ClusterInvariantResult,
    ClusterPreNode,
    ClusterPreNodeResult,
    ClusterStateResult,
)
from .cluster_reservations import (
    ClusterAuditEvent,
    ClusterEscalation,
    ClusterHalt,
    ClusterReservation,
    ClusterReservationItem,
    SQLiteClusterReservationStore,
)
from .constructs import (
    AllowedState,
    DriftMonitor,
    Fallback,
    FormationLayerIntervention,
    InadmissibleState,
    Invariant,
    PreNode,
    TerminalState,
    register_invariant,
    registered_invariants,
)
from .exceptions import (
    AutomationDeniedException,
    CatalogValidationError,
    ClusterGateDenied,
    ClusterHalted,
    ClusterInvariantViolation,
    ConformanceError,
    InvariantViolation,
    LedgerIntegrityError,
    VSLError,
)
from .governance import (
    Binding,
    GovernanceAuthority,
    HumanAuthorisedTransition,
    Proofing,
    Specification,
    request_re_enablement,
)
from .identity import ClusterKey, Evidence, IdentityKey, Instance
from .immudb_store import ImmuDBConfig, ImmuDBLedgerStore, ImmuDBSyncError
from .ledger import (
    ACTION_KEY,
    DRIFT_DETECTED_KEY,
    GATE_ALLOWED_KEY,
    HANDOVER_KEY,
    GENESIS_HASH,
    HUMAN_AUTHORISED_TRANSITION,
    LEDGER_SCHEMA_VERSION,
    PRIMITIVE_NAME_KEY,
    RE_ENABLEMENT,
    RULES_VERSION_KEY,
    VERIFICATION_RESULT_KEY,
    InMemoryLedgerStore,
    JsonlLedgerStore,
    Enforcement,
    LedgerAuditReport,
    LedgerCheckpoint,
    LedgerEntry,
    LedgerEntryType,
    LedgerStore,
    VerbaCertificate,
    VerbaLedger,
    VerificationResult,
)
from .metrics import (
    EEF,
    GAMMA_MONITORING_THRESHOLD,
    GES,
    JACOBIAN_RED_FLAG_THRESHOLD,
    KL_MONITORING_THRESHOLD,
    ROBUST_GAMMA_DEFAULT_THRESHOLD,
    ROBUST_GAMMA_HIGH_STAKES_THRESHOLD,
    AssuranceBasis,
    AssuranceLevel,
    Beta,
    Delta,
    EEFZone,
    F2Modification,
    GammaEstimate,
    Threshold,
)
from .rules_version import ASSURANCE_RULES_VERSION

__version__ = "0.6.0"

__all__ = [
    "__version__",
    # constructs
    "AllowedState",
    "InadmissibleState",
    "Fallback",
    "Invariant",
    "PreNode",
    "TerminalState",
    "DriftMonitor",
    "FormationLayerIntervention",
    "register_invariant",
    "registered_invariants",
    "require_bool",
    # cluster
    "Cluster",
    "ClusterEvaluation",
    "ClusterInadmissibleState",
    "ClusterInvariantResult",
    "ClusterPreNode",
    "ClusterPreNodeResult",
    "ClusterStateResult",
    "ClusterReservation",
    "ClusterReservationItem",
    "ClusterAuditEvent",
    "ClusterEscalation",
    "ClusterHalt",
    "SQLiteClusterReservationStore",
    # identity
    "IdentityKey",
    "ClusterKey",
    "Instance",
    "Evidence",
    # governance
    "GovernanceAuthority",
    "HumanAuthorisedTransition",
    "Proofing",
    "Binding",
    "Specification",
    "request_re_enablement",
    # ledger
    "GENESIS_HASH",
    "LedgerEntryType",
    "LedgerEntry",
    "LedgerStore",
    "InMemoryLedgerStore",
    "JsonlLedgerStore",
    "ImmuDBConfig",
    "ImmuDBLedgerStore",
    "ImmuDBSyncError",
    "LedgerAuditReport",
    "LedgerCheckpoint",
    "VerbaCertificate",
    "VerbaLedger",
    "HUMAN_AUTHORISED_TRANSITION",
    "RE_ENABLEMENT",
    "DRIFT_DETECTED_KEY",
    "VERIFICATION_RESULT_KEY",
    "PRIMITIVE_NAME_KEY",
    "GATE_ALLOWED_KEY",
    "HANDOVER_KEY",
    "ACTION_KEY",
    "Enforcement",
    "RULES_VERSION_KEY",
    "VerificationResult",
    "LEDGER_SCHEMA_VERSION",
    # assurance rules
    "ASSURANCE_RULES_VERSION",
    # metrics
    "AssuranceLevel",
    "AssuranceBasis",
    "F2Modification",
    "GammaEstimate",
    "Delta",
    "GES",
    "EEF",
    "EEFZone",
    "Beta",
    "Threshold",
    "ROBUST_GAMMA_DEFAULT_THRESHOLD",
    "ROBUST_GAMMA_HIGH_STAKES_THRESHOLD",
    "GAMMA_MONITORING_THRESHOLD",
    "JACOBIAN_RED_FLAG_THRESHOLD",
    "KL_MONITORING_THRESHOLD",
    # exceptions
    "VSLError",
    "AutomationDeniedException",
    "ClusterGateDenied",
    "ClusterHalted",
    "ClusterInvariantViolation",
    "InvariantViolation",
    "LedgerIntegrityError",
    "CatalogValidationError",
    "ConformanceError",
]

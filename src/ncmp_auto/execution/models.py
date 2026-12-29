"""Unified task exit codes, outcome constants, progress/summary models, and runtime state."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..api import AccountInfo

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_AUTH_EXPIRED = 2
EXIT_RISK_CONTROL = 3
EXIT_NEEDS_VERIFY = 4
EXIT_LOCKED = 5

OUTCOME_SUCCESS = "success"
OUTCOME_PARTIAL_SUCCESS = "partial_success"
OUTCOME_FAILED = "failed"
OUTCOME_CANCELLED = "cancelled"
OUTCOME_SKIPPED = "skipped"
OUTCOME_PROTECTED_STOP = "protected_stop"
OUTCOME_NEEDS_VERIFY = "needs_verify"


@dataclass
class RunnerProgress:
    phase: str  # "wait" | "submit" | "account_switch" | "done"
    current: int = 0
    total: int = 0
    label: str = ""
    remaining_sec: float = 0.0
    account_name: str = ""
    task_kind: str = ""
    song_name: str = ""


@dataclass
class RunSummary:
    exit_code: int = EXIT_OK
    outcome: str = OUTCOME_SUCCESS
    account: AccountInfo | None = None
    base_submitted: int = 0
    extra_submitted: int = 0
    multi_dim_submitted: int = 0
    failed_count: int = 0
    dry_run: bool = False
    base_completed: bool = False
    weekly_score: float | None = None
    period_score: float | None = None
    cancelled: bool = False
    cooldown_blocked: bool = False
    circuit_broken: bool = False
    skipped_by_plan: bool = False
    needs_manual_verify: bool = False
    lock_blocked: bool = False
    message: str = ""


@dataclass
class BatchRunSummary:
    exit_code: int = EXIT_OK
    outcome: str = OUTCOME_SUCCESS
    summaries: list[RunSummary] = field(default_factory=list)
    total_base: int = 0
    total_extra: int = 0
    total_multi_dim: int = 0
    total_failed: int = 0
    skipped_accounts: int = 0
    error_accounts: int = 0
    cancelled: bool = False
    needs_manual_verify: bool = False
    lock_blocked: bool = False
    message: str = ""


@dataclass
class RunExecutionState:
    """Mutable per-run tracking state kept strictly isolated from RunSummary output."""

    seen_work_ids: set[str] = field(default_factory=set)
    submitted_any: bool = False
    consecutive_failures: int = 0
    last_server_extra_count: int | None = None
    last_receipt_score: int | None = None
    multi_dim_count: int = 0

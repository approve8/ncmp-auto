"""Modular task execution package separating models, guards, reporting, and engine."""

from __future__ import annotations

from .engine import TaskRunner, run_all_accounts
from .guards import evaluate_preflight_guards, handle_run_exception
from .models import (
    EXIT_AUTH_EXPIRED,
    EXIT_ERROR,
    EXIT_LOCKED,
    EXIT_NEEDS_VERIFY,
    EXIT_OK,
    EXIT_RISK_CONTROL,
    OUTCOME_CANCELLED,
    OUTCOME_FAILED,
    OUTCOME_NEEDS_VERIFY,
    OUTCOME_PARTIAL_SUCCESS,
    OUTCOME_PROTECTED_STOP,
    OUTCOME_SKIPPED,
    OUTCOME_SUCCESS,
    BatchRunSummary,
    RunExecutionState,
    RunnerProgress,
    RunSummary,
)
from .reporting import finalize_batch_summary, finalize_single_run_summary

__all__ = [
    "EXIT_AUTH_EXPIRED",
    "EXIT_ERROR",
    "EXIT_LOCKED",
    "EXIT_NEEDS_VERIFY",
    "EXIT_OK",
    "EXIT_RISK_CONTROL",
    "OUTCOME_CANCELLED",
    "OUTCOME_FAILED",
    "OUTCOME_NEEDS_VERIFY",
    "OUTCOME_PARTIAL_SUCCESS",
    "OUTCOME_PROTECTED_STOP",
    "OUTCOME_SKIPPED",
    "OUTCOME_SUCCESS",
    "BatchRunSummary",
    "RunExecutionState",
    "RunSummary",
    "RunnerProgress",
    "TaskRunner",
    "evaluate_preflight_guards",
    "finalize_batch_summary",
    "finalize_single_run_summary",
    "handle_run_exception",
    "run_all_accounts",
]

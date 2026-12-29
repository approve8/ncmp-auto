"""Summary classification and human-readable message formatting for single & batch runs."""

from __future__ import annotations

import logging

from .models import (
    EXIT_ERROR,
    EXIT_NEEDS_VERIFY,
    EXIT_OK,
    OUTCOME_CANCELLED,
    OUTCOME_FAILED,
    OUTCOME_NEEDS_VERIFY,
    OUTCOME_PARTIAL_SUCCESS,
    OUTCOME_PROTECTED_STOP,
    OUTCOME_SKIPPED,
    OUTCOME_SUCCESS,
    BatchRunSummary,
    RunSummary,
)

logger = logging.getLogger("ncmp_auto.runner")


def finalize_single_run_summary(
    summary: RunSummary,
    *,
    effective_dry_run: bool,
    multi_dim_count: int,
) -> RunSummary:
    """Classify final single-account outcome and compose its summary message."""
    summary.multi_dim_submitted = multi_dim_count
    submitted_total = summary.base_submitted + summary.extra_submitted
    if summary.circuit_broken:
        summary.outcome = OUTCOME_PROTECTED_STOP
        status_head = "保护性中止（触发连续失败熔断）"
        summary.exit_code = EXIT_OK
    elif summary.failed_count > 0 and submitted_total > 0:
        summary.outcome = OUTCOME_PARTIAL_SUCCESS
        status_head = "部分成功"
        summary.exit_code = EXIT_OK
    elif summary.failed_count > 0 and submitted_total == 0:
        summary.outcome = OUTCOME_FAILED
        status_head = "执行失败"
        summary.exit_code = EXIT_ERROR
    else:
        summary.outcome = OUTCOME_SUCCESS
        status_head = "执行完成"
        summary.exit_code = EXIT_OK

    mode_label = "[演练] " if effective_dry_run else ""
    multi_note = f", 三维度 {summary.multi_dim_submitted} 次" if summary.multi_dim_submitted else ""
    period_note = f", 本期累计={summary.period_score:g}" if summary.period_score is not None else ""
    summary.message = (
        f"{mode_label}{status_head}: 基础提交 {summary.base_submitted} 次, "
        f"额外提交 {summary.extra_submitted} 次{multi_note}, 失败 {summary.failed_count} 次, "
        f"基础任务完成状态={summary.base_completed}, "
        f"本周积分={summary.weekly_score if summary.weekly_score is not None else '未知'}{period_note}"
    )
    if summary.outcome == OUTCOME_SUCCESS:
        logger.info(summary.message)
    else:
        logger.warning(summary.message)
    return summary


def finalize_batch_summary(
    batch: BatchRunSummary,
    total_accounts: int,
    *,
    effective_dry_run: bool,
    any_ok: bool,
    any_partial_or_cb: bool,
    last_error_code: int,
) -> BatchRunSummary:
    """Classify final multi-account batch outcome and compose its summary message."""
    if batch.needs_manual_verify:
        batch.outcome = OUTCOME_NEEDS_VERIFY
        batch.exit_code = EXIT_NEEDS_VERIFY
        status_head = "结果待核对（已立即停止后续账号）"
    elif batch.cancelled:
        batch.outcome = OUTCOME_CANCELLED
        batch.exit_code = EXIT_OK
        status_head = "已主动取消"
    elif batch.error_accounts > 0 and not any_ok and batch.skipped_accounts == 0 and not any_partial_or_cb:
        batch.outcome = OUTCOME_FAILED
        batch.exit_code = last_error_code or EXIT_ERROR
        status_head = "多账号执行失败"
    elif batch.error_accounts > 0 or any_partial_or_cb:
        batch.outcome = OUTCOME_PARTIAL_SUCCESS
        batch.exit_code = EXIT_OK
        status_head = "多账号部分成功"
    elif batch.skipped_accounts == total_accounts and not any_ok:
        batch.outcome = OUTCOME_SKIPPED
        batch.exit_code = EXIT_OK
        status_head = "全部账号按计划跳过"
    else:
        batch.outcome = OUTCOME_SUCCESS
        batch.exit_code = EXIT_OK
        status_head = "多账号执行完成"

    mode_label = "[演练] " if effective_dry_run else ""
    batch.message = (
        f"{mode_label}{status_head}: 共 {len(batch.summaries)}/{total_accounts} 个账号, "
        f"基础 {batch.total_base} / 额外 {batch.total_extra} / 三维度 {batch.total_multi_dim} / "
        f"失败 {batch.total_failed} / 休息跳过 {batch.skipped_accounts} / 异常 {batch.error_accounts}"
    )
    if batch.outcome in {OUTCOME_SUCCESS, OUTCOME_SKIPPED}:
        logger.info(batch.message)
    else:
        logger.warning(batch.message)
    return batch

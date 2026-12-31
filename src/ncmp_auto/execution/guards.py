"""Preflight protection guards (rest-day, safety line, risk cooldown) and exception mapping."""

from __future__ import annotations

import logging

from ..api import (
    ApiRequestError,
    AuthExpiredError,
    RiskControlError,
    WriteOutcomeUncertainError,
)
from ..config import AppConfig, resolve_effective_target_score
from ..privacy import redact_sensitive_text
from ..storage import ProgressStore, StorageError, now_cst
from ..strategy import RatingStrategy
from .models import (
    EXIT_AUTH_EXPIRED,
    EXIT_ERROR,
    EXIT_NEEDS_VERIFY,
    EXIT_RISK_CONTROL,
    OUTCOME_FAILED,
    OUTCOME_NEEDS_VERIFY,
    OUTCOME_PROTECTED_STOP,
    OUTCOME_SKIPPED,
    RunSummary,
)

logger = logging.getLogger("ncmp_auto.runner")


def evaluate_preflight_guards(
    *,
    config: AppConfig,
    store: ProgressStore,
    strategy: RatingStrategy,
    summary: RunSummary,
    effective_dry_run: bool,
    ignore_cooldown: bool,
    force_run: bool,
    active_uid: str | None,
    eff_scope: str | None,
    legacy_scopes: tuple[str, ...],
    strict_empty: bool,
) -> RunSummary | None:
    """Return a terminal `RunSummary` if a preflight guard halts the run, else None."""
    try:
        if not effective_dry_run and not force_run:
            today_cst = now_cst().strftime("%Y-%m-%d")
            completed_dates = store.get_completed_dates(user_id=active_uid, strict_empty=strict_empty)
            if today_cst not in completed_dates:
                day_plan = store.get_day_plan(today_cst, account_scope=eff_scope, legacy_scopes=legacy_scopes)
                est_daily_pts = 8 + (
                    min(15, max(0, config.strategy.extra_daily_limit))
                    if config.strategy.enable_extra
                    else 0
                )
                if day_plan == "manual_skip":
                    store.record_skipped_day(today_cst, day_plan, account_scope=eff_scope)
                    summary.skipped_by_plan = True
                    summary.outcome = OUTCOME_SKIPPED
                    summary.message = f"今日 ({today_cst}) 按日历手动设为休息日跳过打分，不发起评定请求。"
                    logger.info(summary.message)
                    return summary
                if day_plan == "auto_skip":
                    safety_line = resolve_effective_target_score(config)
                    at_risk, cur_pts, proj_pts = store.is_qualification_at_risk(
                        today_cst,
                        active_uid,
                        est_daily_pts,
                        safety_line=safety_line,
                        account_scope=eff_scope,
                        legacy_scopes=legacy_scopes,
                    )
                    if at_risk:
                        logger.warning(
                            "目标分数护栏生效：当前本期积分 %.0f，若今日随机休息预计期末仅 %.0f 分 (<%.0f 目标线)，自动转为正常评定！",
                            cur_pts,
                            proj_pts,
                            safety_line,
                        )
                        store.set_day_plan(today_cst, "auto_rate", account_scope=eff_scope)
                    else:
                        store.record_skipped_day(today_cst, day_plan, account_scope=eff_scope)
                        summary.skipped_by_plan = True
                        summary.outcome = OUTCOME_SKIPPED
                        summary.message = f"今日 ({today_cst}) 按日历随机休息计划跳过打分，不发起评定请求。"
                        logger.info(summary.message)
                        return summary
                if day_plan is None and config.strategy.random_skip_enabled:
                    week_skips = store.count_week_skips(
                        today_cst,
                        user_id=active_uid,
                        account_scope=eff_scope,
                        legacy_scopes=legacy_scopes,
                        strict_empty=strict_empty,
                    )
                    if strategy.should_skip_day(week_skips_so_far=week_skips):
                        safety_line = resolve_effective_target_score(config)
                        at_risk, cur_pts, proj_pts = store.is_qualification_at_risk(
                            today_cst,
                            active_uid,
                            est_daily_pts,
                            safety_line=safety_line,
                            account_scope=eff_scope,
                            legacy_scopes=legacy_scopes,
                        )
                        if at_risk:
                            logger.warning(
                                "目标分数护栏生效：当前本期积分 %.0f，若今日随机休息预计期末仅 %.0f 分 (<%.0f 目标线)，豁免本次休息转为正常评定！",
                                cur_pts,
                                proj_pts,
                                safety_line,
                            )
                            store.set_day_plan(today_cst, "auto_rate", account_scope=eff_scope)
                        else:
                            store.set_day_plan(today_cst, "auto_skip", account_scope=eff_scope)
                            store.record_skipped_day(today_cst, "auto_skip", account_scope=eff_scope)
                            summary.skipped_by_plan = True
                            summary.outcome = OUTCOME_SKIPPED
                            summary.message = (
                                f"今日 ({today_cst}) 命中随机休息策略"
                                f"（本周已休 {week_skips + 1}/{config.strategy.max_skip_days_per_week} 天），跳过自动评分。"
                            )
                            logger.info(summary.message)
                            return summary
                    else:
                        store.set_day_plan(today_cst, "auto_rate", account_scope=eff_scope)

        if not effective_dry_run and not ignore_cooldown:
            active_cooldown = store.get_active_risk_cooldown(user_id=active_uid, strict_empty=strict_empty)
            if active_cooldown is not None:
                _uid, until_cst, reason = active_cooldown
                summary.exit_code = EXIT_RISK_CONTROL
                summary.outcome = OUTCOME_PROTECTED_STOP
                summary.cooldown_blocked = True
                summary.message = (
                    f"账号处于风控冷却保护期（至 {until_cst} UTC+8），已跳过本次请求以保护合伙人资格。"
                    f"原因: {redact_sensitive_text(reason) or '近期触发风控'}"
                )
                logger.error(summary.message)
                return summary
    except StorageError as exc:
        summary.exit_code = EXIT_ERROR
        summary.outcome = OUTCOME_PROTECTED_STOP
        summary.message = f"状态文件异常，已中止执行以防覆盖损坏数据: {exc}"
        logger.error(summary.message)
        return summary

    return None


def handle_run_exception(
    exc: Exception,
    summary: RunSummary,
    config: AppConfig,
    store: ProgressStore,
    multi_dim_count: int,
) -> RunSummary:
    """Map runtime exceptions consistently into terminal `RunSummary` outcomes."""
    summary.multi_dim_submitted = multi_dim_count
    safe_msg = redact_sensitive_text(str(exc))
    if isinstance(exc, WriteOutcomeUncertainError):
        summary.exit_code = EXIT_NEEDS_VERIFY
        summary.outcome = OUTCOME_NEEDS_VERIFY
        summary.needs_manual_verify = True
        summary.message = (
            f"结果待核对，已立即停止后续提交且不会自动重试: {safe_msg}。"
            f"请人工前往网易云核对作品 workId={exc.work_id or '-'} 是否已成功评定。"
        )
        logger.error(summary.message)
        return summary
    if isinstance(exc, AuthExpiredError):
        summary.exit_code = EXIT_AUTH_EXPIRED
        summary.outcome = OUTCOME_FAILED
        summary.message = f"登录态失效，已中止执行: {safe_msg}。请重新提取 Cookie 或更新配置。"
        logger.error(summary.message)
        return summary
    if isinstance(exc, RiskControlError):
        summary.exit_code = EXIT_RISK_CONTROL
        summary.outcome = OUTCOME_PROTECTED_STOP
        uid = summary.account.user_id if summary.account else "default"
        nick = summary.account.nickname if summary.account else ""
        until = store.set_risk_cooldown(
            uid,
            nick,
            config.strategy.risk_cooldown_hours,
            safe_msg,
        )
        cooldown_hint = f"已自动开启风控冷却保护至 {until} (UTC+8)。" if until else ""
        summary.message = (
            f"触发风控拦截，已立即中止以保护账号: {safe_msg}。{cooldown_hint}"
            "请勿高频重试，建议在浏览器完成验证后重新提取 Cookie。"
        )
        logger.error(summary.message)
        return summary
    if isinstance(exc, StorageError):
        summary.exit_code = EXIT_ERROR
        summary.outcome = OUTCOME_PROTECTED_STOP
        summary.message = f"状态文件异常，已中止执行以防覆盖损坏数据: {safe_msg}"
        logger.error(summary.message)
        return summary
    if isinstance(exc, ApiRequestError):
        summary.exit_code = EXIT_ERROR
        summary.outcome = OUTCOME_FAILED
        summary.message = f"接口请求失败: {safe_msg}"
        logger.error(summary.message)
        return summary
    raise exc

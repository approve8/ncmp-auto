"""Core task execution engine (`TaskRunner` & `run_all_accounts`) using isolated config snapshots."""

from __future__ import annotations

import logging
import random
import threading
import time
from typing import Callable

from ..api import (
    AccountInfo,
    ApiRequestError,
    AuthExpiredError,
    DailyTaskInfo,
    NeteasePartnerClient,
    PartnerHomeInfo,
    PartnerWork,
    RiskControlError,
    WriteOutcomeUncertainError,
)
from ..config import (
    AppConfig,
    CookieAccount,
    get_active_account,
    mask_secret,
    resolve_account_scope,
    resolve_effective_target_score,
    save_cookies,
    snapshot_config,
)
from ..notifier import notify_batch_summary, notify_run_summary
from ..locks import TaskAlreadyRunningError, TaskRunLock
from ..privacy import redact_sensitive_text
from ..storage import EvaluationRecord, ProgressStore, StorageError, get_week_id, now_cst
from ..strategy import RatingStrategy
from .guards import evaluate_preflight_guards, handle_run_exception
from .models import (
    EXIT_AUTH_EXPIRED,
    EXIT_ERROR,
    EXIT_LOCKED,
    EXIT_NEEDS_VERIFY,
    EXIT_OK,
    OUTCOME_CANCELLED,
    OUTCOME_FAILED,
    OUTCOME_NEEDS_VERIFY,
    OUTCOME_PARTIAL_SUCCESS,
    OUTCOME_PROTECTED_STOP,
    OUTCOME_SKIPPED,
    BatchRunSummary,
    RunExecutionState,
    RunnerProgress,
    RunSummary,
)
from .reporting import finalize_batch_summary, finalize_single_run_summary

logger = logging.getLogger("ncmp_auto.runner")


class TaskRunner:
    """Orchestrates credential check, token refresh, base tasks, extra tasks, and receipt tracking."""

    def __init__(
        self,
        config: AppConfig,
        client: NeteasePartnerClient,
        strategy: RatingStrategy,
        store: ProgressStore,
        sleep_fn: Callable[[float], None] = time.sleep,
        stop_event: threading.Event | None = None,
        progress_callback: Callable[[RunnerProgress], None] | None = None,
        account_scope: str | None = None,
        acquire_lock: bool = True,
        entry_name: str = "runner",
    ) -> None:
        # Hold an isolated snapshot so external UI edits cannot mutate an in-flight run.
        self.config = snapshot_config(config)
        self.client = client
        self.strategy = strategy
        self.store = store
        self.sleep_fn = sleep_fn
        self.stop_event = stop_event
        self.progress_callback = progress_callback
        self.account_scope = account_scope
        self.acquire_lock = acquire_lock
        self.entry_name = entry_name
        self._state = RunExecutionState()

    def _emit_progress(self, progress: RunnerProgress) -> None:
        if self.progress_callback is None:
            return
        try:
            self.progress_callback(progress)
        except Exception:
            pass

    def _is_cancelled(self) -> bool:
        return bool(self.stop_event is not None and self.stop_event.is_set())

    def _wait_with_cancel(self, seconds: float, *, progress: RunnerProgress | None = None) -> bool:
        if seconds <= 0:
            return self._is_cancelled()
        if self.progress_callback is None or progress is None:
            if self.stop_event is not None:
                return self.stop_event.wait(seconds)
            self.sleep_fn(seconds)
            return False

        remaining = seconds
        while remaining > 0:
            if self._is_cancelled():
                return True
            self._emit_progress(
                RunnerProgress(
                    phase=progress.phase,
                    current=progress.current,
                    total=progress.total,
                    label=progress.label,
                    remaining_sec=remaining,
                    account_name=progress.account_name,
                    task_kind=progress.task_kind,
                    song_name=progress.song_name,
                )
            )
            step = min(1.0, remaining)
            if self.stop_event is not None:
                if self.stop_event.wait(step):
                    return True
            else:
                self.sleep_fn(step)
            remaining -= step
        return False

    def _record_and_submit(
        self,
        account: AccountInfo,
        work: PartnerWork,
        task_kind: str,
        dry_run: bool,
        is_first: bool,
        *,
        current_index: int = 0,
        total_target: int = 0,
    ) -> str | None:
        if self._is_cancelled():
            return None

        decision = self.strategy.build_payload(work)
        song_label = work.song_name or f"work_{work.work_id}"
        artist_suffix = f" - {work.artist_name}" if work.artist_name else ""
        if decision.dimension_scores:
            dim_desc = " / ".join(f"{k}{v}" for k, v in decision.dimension_scores.items())
            score_log = f"综合 {decision.score} 分 [三维度: {dim_desc}]"
        else:
            score_log = f"{decision.score} 分"

        delay, is_long = self.strategy.pick_song_delay(
            is_first=is_first,
            is_multi_dim=decision.is_multi_dimension,
        )
        if delay > 0:
            if is_long:
                logger.info("模拟完整试听/长停顿等待 %.1f 秒...", delay)
            elif decision.is_multi_dimension:
                logger.info("模拟三维度试听思考等待 %.1f 秒后提交评定...", delay)
            else:
                logger.info("模拟听歌等待 %.1f 秒后提交评定...", delay)
            kind_cn = "额外" if task_kind == "extra" else "基础"
            wait_prog = RunnerProgress(
                phase="wait",
                current=current_index,
                total=total_target,
                label=f"正在试听 [{kind_cn} · {current_index}/{max(total_target, current_index)}] 《{song_label}》",
                remaining_sec=delay,
                account_name=account.nickname,
                task_kind=task_kind,
                song_name=song_label,
            )
            if self._wait_with_cancel(delay, progress=wait_prog):
                return None

        if self._is_cancelled():
            return None

        self._emit_progress(
            RunnerProgress(
                phase="submit",
                current=current_index,
                total=total_target,
                label=f"正在提交 [{current_index}/{max(total_target, current_index)}] 《{song_label}》",
                account_name=account.nickname,
                task_kind=task_kind,
                song_name=song_label,
            )
        )

        wait_sec_val = round(delay, 1)
        current = now_cst()
        date_cst = current.strftime("%Y-%m-%d")
        ts_cst = current.strftime("%Y-%m-%d %H:%M:%S")
        week_id = get_week_id(current)

        if dry_run:
            logger.info(
                "[演练][%s] 将评定 《%s%s》 (taskId=%s, workId=%s) -> %s (间隔 %.1fs)",
                task_kind, song_label, artist_suffix, work.task_id, work.work_id, score_log, wait_sec_val,
            )
            self.store.append_record(
                EvaluationRecord(
                    timestamp_cst=ts_cst, date_cst=date_cst, week_id=week_id,
                    user_id=account.user_id, nickname=account.nickname,
                    task_id=work.task_id, work_id=work.work_id, song_name=song_label,
                    task_kind=task_kind, score=decision.score, success=True,
                    receipt_code=200, receipt_message="dry-run", dry_run=True,
                    wait_sec=wait_sec_val, is_long_pause=is_long,
                    dimension_scores=decision.dimension_scores,
                )
            )
            if decision.is_multi_dimension:
                self._state.multi_dim_count += 1
            return "ok"

        if task_kind == "extra" and work.resource_id and hasattr(self.client, "report_play_end"):
            reported = self.client.report_play_end(work.work_id, work.resource_id)
            if reported is False:
                logger.warning(
                    "[extra] 上报 PLAY_END 返回非 200 《%s》 (workId=%s, resourceId=%s)",
                    song_label, work.work_id, work.resource_id,
                )
            if self.strategy.delay_max_sec > 0 and self._wait_with_cancel(0.8):
                return None

        eval_kwargs: dict[str, object] = {
            "task_id": work.task_id,
            "work_id": work.work_id,
            "score": decision.score,
            "tags": decision.tags,
            "custom_tags": decision.custom_tags,
            "comment": decision.comment,
            "sync_yun_circle": decision.sync_yun_circle,
            "is_extra": (task_kind == "extra"),
        }
        if decision.dimension_payload and any(
            d.get("from_server") == "true" and d.get("id") for d in decision.dimension_payload
        ):
            eval_kwargs["dimension_scores"] = decision.dimension_payload

        try:
            receipt = self.client.evaluate_work(**eval_kwargs)  # type: ignore[arg-type]
        except WriteOutcomeUncertainError as exc:
            self.store.append_record(
                EvaluationRecord(
                    timestamp_cst=ts_cst, date_cst=date_cst, week_id=week_id,
                    user_id=account.user_id, nickname=account.nickname,
                    task_id=work.task_id, work_id=work.work_id, song_name=song_label,
                    task_kind=task_kind, score=decision.score, success=False,
                    receipt_code=-2, receipt_message=f"[结果待核对] {redact_sensitive_text(str(exc))}",
                    dry_run=False, wait_sec=wait_sec_val, is_long_pause=is_long,
                    dimension_scores=decision.dimension_scores,
                )
            )
            raise
        except RiskControlError as exc:
            self.store.append_record(
                EvaluationRecord(
                    timestamp_cst=ts_cst, date_cst=date_cst, week_id=week_id,
                    user_id=account.user_id, nickname=account.nickname,
                    task_id=work.task_id, work_id=work.work_id, song_name=song_label,
                    task_kind=task_kind, score=decision.score, success=False,
                    receipt_code=exc.code or 8821, receipt_message=str(exc),
                    dry_run=False, wait_sec=wait_sec_val, is_long_pause=is_long,
                    dimension_scores=decision.dimension_scores,
                )
            )
            raise

        skipped_abnormal = bool(getattr(receipt, "skipped_abnormal", False) is True)
        cur_score = getattr(receipt, "cur_score", None)
        if type(cur_score) is int and cur_score >= 0:
            self._state.last_receipt_score = cur_score
        today_ext = getattr(receipt, "today_extend_eva_num", None)
        if type(today_ext) is int and today_ext >= 0:
            self._state.last_server_extra_count = today_ext

        self.store.append_record(
            EvaluationRecord(
                timestamp_cst=ts_cst, date_cst=date_cst, week_id=week_id,
                user_id=account.user_id, nickname=account.nickname,
                task_id=work.task_id, work_id=work.work_id, song_name=song_label,
                task_kind=task_kind, score=decision.score, success=receipt.success,
                receipt_code=receipt.code, receipt_message=receipt.message,
                dry_run=False, wait_sec=wait_sec_val, is_long_pause=is_long,
                dimension_scores=decision.dimension_scores,
            )
        )

        if skipped_abnormal:
            logger.warning(
                "[%s] 作品资源状态异常 (code=%s)，已跳过 《%s%s》 (workId=%s)，不计入完成数也不触发熔断",
                task_kind, receipt.code, song_label, artist_suffix, work.work_id,
            )
            return "skipped"

        if receipt.success:
            if decision.is_multi_dimension:
                self._state.multi_dim_count += 1
            extra_note = f", 今日额外={today_ext}" if type(today_ext) is int else ""
            logger.info(
                "[%s] 评定成功 《%s%s》 (workId=%s) -> %s (code=%s, 间隔 %.1fs%s)",
                task_kind, song_label, artist_suffix, work.work_id, score_log,
                receipt.code, wait_sec_val, extra_note,
            )
            return "ok"

        logger.warning(
            "[%s] 评定未受理 《%s%s》 (workId=%s): code=%s, msg=%s",
            task_kind, song_label, artist_suffix, work.work_id, receipt.code, receipt.message,
        )
        return "failed"

    def _try_refresh_cookie(self, account: AccountInfo) -> None:
        if not self.config.auth.auto_refresh:
            return
        interval = float(self.config.auth.refresh_interval_hours)
        if not self.store.should_auto_refresh(account.user_id, interval):
            logger.debug("距离上次续期不足 %.0f 小时，跳过本次续期请求", interval)
            return
        old_u, old_csrf = self.client.music_u, self.client.csrf
        try:
            new_u, new_csrf = self.client.refresh_token()
        except (AuthExpiredError, RiskControlError):
            raise
        except ApiRequestError as exc:
            logger.warning("刷新登录态失败（将继续使用当前 Cookie 尝试执行）: %s", exc)
            return

        self.store.update_account_state(
            account.user_id,
            account.nickname,
            last_refresh_cst=now_cst().strftime("%Y-%m-%d %H:%M:%S"),
        )
        changed = (new_u and new_u != old_u) or (new_csrf and new_csrf != old_csrf)
        if changed:
            logger.info("登录态已刷新: MUSIC_U=%s, __csrf=%s", mask_secret(new_u), mask_secret(new_csrf))
            if self.config.loaded_from_file and self.config.config_path.is_file():
                save_cookies(
                    self.config.config_path, new_u, new_csrf,
                    user_id=account.user_id, nickname=account.nickname,
                )
                logger.info("已将刷新后的 Cookie 写回 %s", self.config.config_path)
            else:
                logger.info("当前通过环境变量运行，未覆盖本地配置文件；如 Cookie 变更请同步更新 Secrets")
        else:
            logger.info("登录态校验/续期完成，Cookie 无变化")

    def _run_base_phase(
        self,
        account: AccountInfo,
        task: DailyTaskInfo,
        summary: RunSummary,
        *,
        effective_dry_run: bool,
        done_base_today: int,
        base_limit: int,
        remaining_base: int,
        est_total: int,
        max_consecutive_failures: int,
    ) -> None:
        if task.completed:
            logger.info("今日基础评定任务已完成，跳过基础任务阶段")
            return
        if remaining_base <= 0:
            logger.info("今日基础任务本地记录已达上限 (%d/%d)，跳过基础任务阶段", done_base_today, base_limit)
            return

        pending_base = self.strategy.maybe_shuffle_works(
            [w for w in task.works if not w.completed and w.work_id not in self._state.seen_work_ids]
        )
        for work in pending_base:
            if self._is_cancelled():
                summary.cancelled = True
                break
            if summary.base_submitted >= remaining_base:
                break
            self._state.seen_work_ids.add(work.work_id)
            outcome = self._record_and_submit(
                account=account,
                work=work,
                task_kind="base",
                dry_run=effective_dry_run,
                is_first=not self._state.submitted_any,
                current_index=summary.base_submitted + summary.extra_submitted + 1,
                total_target=max(est_total, summary.base_submitted + 1),
            )
            if outcome is None:
                summary.cancelled = True
                break
            self._state.submitted_any = True
            if outcome == "ok":
                summary.base_submitted += 1
                self._state.consecutive_failures = 0
            elif outcome == "failed":
                summary.failed_count += 1
                self._state.consecutive_failures += 1
                if max_consecutive_failures > 0 and self._state.consecutive_failures >= max_consecutive_failures:
                    summary.circuit_broken = True
                    logger.error(
                        "连续 %d 次评定未受理，触发熔断保护立即停止后续提交",
                        self._state.consecutive_failures,
                    )
                    break

    def _run_extra_phase(
        self,
        account: AccountInfo,
        task: DailyTaskInfo,
        summary: RunSummary,
        *,
        effective_dry_run: bool,
        done_extra_today: int,
        extra_limit: int,
        effective_extra_limit: int,
        platform_cap: int | None,
        est_total: int,
        max_consecutive_failures: int,
    ) -> None:
        if summary.cancelled or summary.circuit_broken:
            return
        if not self.config.strategy.enable_extra:
            logger.info("策略已关闭额外评定任务 (enable_extra=false)")
            return

        remaining_extra = max(0, effective_extra_limit - done_extra_today)
        if remaining_extra == 0:
            logger.info(
                "今日额外评定已达上限 (本地=%d, 目标=%d, 平台上限=%s)，跳过额外任务阶段",
                done_extra_today, effective_extra_limit, platform_cap if platform_cap is not None else "未知",
            )
            return

        logger.info(
            "开始额外评定阶段: 目标最多 %d 首（配置上限=%d, 平台上限=%s, 今日本地已评=%d）",
            remaining_extra, extra_limit, platform_cap if platform_cap is not None else "未知", done_extra_today,
        )
        for loop_idx in range(4):
            if self._is_cancelled() or summary.circuit_broken:
                break
            if summary.extra_submitted >= remaining_extra:
                logger.info("已达到今日额外评定上限 (%d 首)，结束额外任务", effective_extra_limit)
                break
            if (
                self._state.last_server_extra_count is not None
                and self._state.last_server_extra_count >= effective_extra_limit
            ):
                logger.info(
                    "平台回执显示今日额外评定已达上限 (%d/%d)，结束额外任务",
                    self._state.last_server_extra_count, effective_extra_limit,
                )
                break

            if loop_idx > 0 or summary.base_submitted > 0:
                trans_delay = self.strategy.pick_batch_transition_delay()
                if trans_delay > 0 and self._wait_with_cancel(trans_delay):
                    summary.cancelled = True
                    break

            extra_list: list[PartnerWork] | None = None
            if hasattr(self.client, "get_extra_works"):
                try:
                    fetched = self.client.get_extra_works(default_task_id=task.task_id)
                    if isinstance(fetched, list):
                        extra_list = fetched
                except (AuthExpiredError, RiskControlError):
                    raise
                except ApiRequestError as exc:
                    logger.warning("拉取额外评定列表失败，将尝试回退任务接口: %s", exc)

            if extra_list is not None:
                raw_candidates = extra_list
            else:
                current_task = (
                    self.client.get_daily_task()
                    if (loop_idx > 0 or summary.base_submitted > 0 or not task.extra_works)
                    else task
                )
                raw_candidates = current_task.extra_works + current_task.works

            candidates = self.strategy.maybe_shuffle_works(
                [w for w in raw_candidates if not w.completed and w.work_id not in self._state.seen_work_ids]
            )
            if not candidates:
                logger.info("没有更多待评定的额外作品，结束额外任务阶段")
                break

            progressed = False
            for work in candidates:
                if self._is_cancelled():
                    summary.cancelled = True
                    break
                if summary.extra_submitted >= remaining_extra:
                    break
                if (
                    self._state.last_server_extra_count is not None
                    and self._state.last_server_extra_count >= effective_extra_limit
                ):
                    break
                self._state.seen_work_ids.add(work.work_id)
                outcome = self._record_and_submit(
                    account=account,
                    work=work,
                    task_kind="extra",
                    dry_run=effective_dry_run,
                    is_first=not self._state.submitted_any,
                    current_index=summary.base_submitted + summary.extra_submitted + 1,
                    total_target=max(est_total, summary.base_submitted + summary.extra_submitted + 1),
                )
                if outcome is None:
                    summary.cancelled = True
                    break
                self._state.submitted_any = True
                progressed = True
                if outcome == "ok":
                    summary.extra_submitted += 1
                    self._state.consecutive_failures = 0
                elif outcome == "failed":
                    summary.failed_count += 1
                    self._state.consecutive_failures += 1
                    if max_consecutive_failures > 0 and self._state.consecutive_failures >= max_consecutive_failures:
                        summary.circuit_broken = True
                        logger.error(
                            "连续 %d 次评定未受理，触发熔断保护立即停止后续提交",
                            self._state.consecutive_failures,
                        )
                        break

            if summary.cancelled or summary.circuit_broken or not progressed or effective_dry_run:
                break

    def _verify_and_persist_final_state(
        self,
        account: AccountInfo,
        summary: RunSummary,
        *,
        effective_dry_run: bool,
    ) -> None:
        final_task = self.client.get_daily_task()
        summary.base_completed = final_task.completed
        weekly_score = final_task.weekly_score
        period_score: float | None = None
        period_idx: int | None = None
        week_in_period: int | None = None
        home_info_resolved = False

        if hasattr(self.client, "get_partner_home_info"):
            home_info = self.client.get_partner_home_info()
            if isinstance(home_info, PartnerHomeInfo):
                home_info_resolved = True
                if home_info.weekly_score is not None:
                    weekly_score = home_info.weekly_score
                if home_info.period_score is not None:
                    period_score = home_info.period_score
                if home_info.period and home_info.week:
                    period_idx = home_info.period
                    week_in_period = home_info.week
                    if not effective_dry_run:
                        self.store.save_period_anchor(home_info.period, home_info.week)
        if not home_info_resolved and hasattr(self.client, "get_partner_weekly_score"):
            home_score = self.client.get_partner_weekly_score()
            if isinstance(home_score, (int, float)) and not isinstance(home_score, bool):
                weekly_score = float(home_score)

        summary.weekly_score = weekly_score
        summary.period_score = period_score

        if not effective_dry_run:
            now_dt = now_cst()
            self.store.update_account_state(
                account.user_id,
                account.nickname,
                last_run_cst=now_dt.strftime("%Y-%m-%d %H:%M:%S"),
                last_weekly_score=weekly_score,
                last_period_score=period_score,
                last_period_index=period_idx,
                last_week_in_period=week_in_period,
                score_week_id=get_week_id(now_dt),
                sample_date_cst=now_dt.strftime("%Y-%m-%d"),
            )

    def run(
        self,
        *,
        dry_run: bool | None = None,
        ignore_cooldown: bool = False,
        force_run: bool = False,
    ) -> RunSummary:
        if self.acquire_lock:
            active_acc = get_active_account(self.config)
            acc_label = active_acc.name if active_acc is not None else "默认账号"
            run_lock = TaskRunLock(self.store.data_dir, entry=self.entry_name, account_label=acc_label)
            try:
                run_lock.acquire()
            except TaskAlreadyRunningError as exc:
                msg = redact_sensitive_text(str(exc))
                logger.warning(msg)
                return RunSummary(
                    exit_code=EXIT_LOCKED,
                    outcome=OUTCOME_PROTECTED_STOP,
                    dry_run=(self.config.strategy.dry_run if dry_run is None else dry_run),
                    lock_blocked=True,
                    message=msg,
                )
            try:
                summary = self._run_locked(dry_run=dry_run, ignore_cooldown=ignore_cooldown, force_run=force_run)
                notify_run_summary(self.config, summary)
                return summary
            finally:
                run_lock.release()
        return self._run_locked(dry_run=dry_run, ignore_cooldown=ignore_cooldown, force_run=force_run)

    def _run_locked(
        self,
        *,
        dry_run: bool | None = None,
        ignore_cooldown: bool = False,
        force_run: bool = False,
    ) -> RunSummary:
        effective_dry_run = self.config.strategy.dry_run if dry_run is None else dry_run
        summary = RunSummary(dry_run=effective_dry_run)
        self._state = RunExecutionState()

        if not self.client.music_u:
            summary.exit_code = EXIT_AUTH_EXPIRED
            summary.outcome = OUTCOME_FAILED
            summary.message = "未配置 MUSIC_U，请先使用 GUI 一键提取 Cookie 或运行 `python main.py login`。"
            logger.error(summary.message)
            return summary

        scope = resolve_account_scope(self.config)
        eff_scope = self.account_scope if self.account_scope is not None else scope.plan_scope

        blocked = evaluate_preflight_guards(
            config=self.config,
            store=self.store,
            strategy=self.strategy,
            summary=summary,
            effective_dry_run=effective_dry_run,
            ignore_cooldown=ignore_cooldown,
            force_run=force_run,
            active_uid=scope.record_user_id,
            eff_scope=eff_scope,
            legacy_scopes=scope.legacy_plan_scopes,
            strict_empty=scope.strict_empty,
        )
        if blocked is not None:
            return blocked

        if not effective_dry_run:
            jitter = self.strategy.pick_startup_jitter()
            if jitter > 0:
                logger.info("启动随机抖动等待 %.1f 秒，避免固定时刻打卡特征...", jitter)
                if self._wait_with_cancel(jitter):
                    summary.cancelled = True
                    summary.outcome = OUTCOME_CANCELLED
                    summary.message = "已手动停止（启动等待期间取消）"
                    summary.exit_code = EXIT_OK
                    logger.info(summary.message)
                    return summary

        try:
            account = self.client.get_account_info()
            summary.account = account
            logger.info("登录账号: %s (userId=%s)", account.nickname, account.user_id)

            if not effective_dry_run:
                self._try_refresh_cookie(account)

            today_cst = now_cst().strftime("%Y-%m-%d")
            done_base_today, done_extra_today = self.store.get_today_counts(account.user_id, today_cst)
            base_limit = max(0, int(self.config.strategy.base_daily_limit))
            extra_limit = max(0, int(self.config.strategy.extra_daily_limit))
            max_consecutive_failures = max(0, int(self.config.strategy.max_consecutive_failures))

            task: DailyTaskInfo = self.client.get_daily_task()
            logger.info(
                "获取任务成功: taskId=%s, status=%s, completed=%s, 待评/基础作品=%d, 额外作品=%d, 本周积分=%s",
                task.task_id or "-", task.status or "-", task.completed,
                len(task.works), len(task.extra_works),
                task.weekly_score if task.weekly_score is not None else "未知",
            )

            remaining_base = max(0, base_limit - done_base_today)
            platform_cap = getattr(task, "platform_extra_limit", None)
            if not (isinstance(platform_cap, int) and not isinstance(platform_cap, bool)):
                platform_cap = None
            effective_extra_limit = min(extra_limit, platform_cap) if platform_cap is not None else extra_limit
            est_total = (0 if task.completed else remaining_base) + (
                max(0, effective_extra_limit - done_extra_today) if self.config.strategy.enable_extra else 0
            )

            self._run_base_phase(
                account, task, summary,
                effective_dry_run=effective_dry_run,
                done_base_today=done_base_today,
                base_limit=base_limit,
                remaining_base=remaining_base,
                est_total=est_total,
                max_consecutive_failures=max_consecutive_failures,
            )
            self._run_extra_phase(
                account, task, summary,
                effective_dry_run=effective_dry_run,
                done_extra_today=done_extra_today,
                extra_limit=extra_limit,
                effective_extra_limit=effective_extra_limit,
                platform_cap=platform_cap,
                est_total=est_total,
                max_consecutive_failures=max_consecutive_failures,
            )

            if summary.cancelled:
                summary.multi_dim_submitted = self._state.multi_dim_count
                summary.outcome = OUTCOME_CANCELLED
                logger.info("收到停止指令，已安全中止剩余任务")
                summary.message = (
                    f"已主动取消: 基础提交 {summary.base_submitted} 次, "
                    f"额外提交 {summary.extra_submitted} 次, 失败 {summary.failed_count} 次"
                )
                summary.exit_code = EXIT_OK
                return summary

            self._verify_and_persist_final_state(account, summary, effective_dry_run=effective_dry_run)
            finalize_single_run_summary(
                summary,
                effective_dry_run=effective_dry_run,
                multi_dim_count=self._state.multi_dim_count,
            )
            submitted_total = summary.base_submitted + summary.extra_submitted
            self._emit_progress(
                RunnerProgress(
                    phase="done",
                    current=submitted_total,
                    total=max(submitted_total, est_total),
                    label=summary.message,
                    account_name=account.nickname,
                )
            )
            return summary

        except (WriteOutcomeUncertainError, AuthExpiredError, RiskControlError, StorageError, ApiRequestError) as exc:
            return handle_run_exception(exc, summary, self.config, self.store, self._state.multi_dim_count)


def run_all_accounts(
    config: AppConfig,
    store: ProgressStore,
    *,
    dry_run: bool | None = None,
    ignore_cooldown: bool = False,
    force_run: bool = False,
    stop_event: threading.Event | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    progress_callback: Callable[[RunnerProgress], None] | None = None,
    client_factory: Callable[[AppConfig, CookieAccount], NeteasePartnerClient] | None = None,
    inter_account_delay_min_sec: float = 15.0,
    inter_account_delay_max_sec: float = 32.0,
    rng: random.Random | None = None,
    entry_name: str = "batch",
) -> BatchRunSummary:
    """Sequentially execute daily evaluation across all saved accounts using config snapshots."""
    base_cfg = snapshot_config(config)
    effective_dry_run = base_cfg.strategy.dry_run if dry_run is None else dry_run
    all_accounts: list[CookieAccount] = list(base_cfg.accounts)
    if not all_accounts:
        if base_cfg.auth.music_u:
            all_accounts = [CookieAccount(id="default", name="默认账号", music_u=base_cfg.auth.music_u, csrf=base_cfg.auth.csrf)]
        else:
            msg = "当前没有可执行的已保存账号，请先添加或提取 Cookie。"
            logger.error(msg)
            return BatchRunSummary(exit_code=EXIT_AUTH_EXPIRED, outcome=OUTCOME_FAILED, message=msg)

    accounts: list[CookieAccount] = []
    paused_names: list[str] = []
    for acc in all_accounts:
        if getattr(acc, "enabled", True):
            accounts.append(acc)
        else:
            paused_names.append(acc.name)
            logger.info("账号 [%s] 已设为暂停批量任务，本次跳过。", acc.name)
    if not accounts:
        msg = f"全部 {len(all_accounts)} 个账号均已暂停批量任务（{', '.join(paused_names)}），未执行任何请求。"
        logger.info(msg)
        return BatchRunSummary(
            exit_code=EXIT_OK,
            outcome=OUTCOME_SKIPPED,
            skipped_accounts=len(all_accounts),
            message=msg,
        )

    batch_lock = TaskRunLock(store.data_dir, entry=entry_name, account_label=f"{len(accounts)}个账号")
    try:
        batch_lock.acquire()
    except TaskAlreadyRunningError as exc:
        msg = redact_sensitive_text(str(exc))
        logger.warning(msg)
        return BatchRunSummary(
            exit_code=EXIT_LOCKED,
            outcome=OUTCOME_PROTECTED_STOP,
            lock_blocked=True,
            message=msg,
        )

    batch = BatchRunSummary()
    rand = rng or random.Random()
    last_error_code = EXIT_OK
    any_ok = False
    any_partial_or_cb = False
    prev_hit_network = False

    try:
        for idx, acc in enumerate(accounts):
            if stop_event is not None and stop_event.is_set():
                batch.cancelled = True
                break

            if idx > 0 and prev_hit_network and not effective_dry_run and inter_account_delay_max_sec > 0:
                lo = max(0.0, float(inter_account_delay_min_sec))
                hi = max(lo, float(inter_account_delay_max_sec))
                gap = rand.uniform(lo, hi)
                logger.info("多账号切换安全等待 %.1f 秒，准备执行下一账号 [%s]...", gap, acc.name)
                if progress_callback is None:
                    if stop_event is not None:
                        if stop_event.wait(gap):
                            batch.cancelled = True
                            break
                    else:
                        sleep_fn(gap)
                else:
                    rem = gap
                    while rem > 0:
                        if stop_event is not None and stop_event.is_set():
                            batch.cancelled = True
                            break
                        try:
                            progress_callback(
                                RunnerProgress(
                                    phase="account_switch",
                                    current=idx,
                                    total=len(accounts),
                                    label=f"多账号切换等待 -> {acc.name} ({idx + 1}/{len(accounts)})",
                                    remaining_sec=rem,
                                    account_name=acc.name,
                                )
                            )
                        except Exception:
                            pass
                        step = min(1.0, rem)
                        if stop_event is not None:
                            if stop_event.wait(step):
                                batch.cancelled = True
                                break
                        else:
                            sleep_fn(step)
                        rem -= step
                    if batch.cancelled:
                        break

            logger.info("===== 多账号任务 [%d/%d]: %s =====", idx + 1, len(accounts), acc.name)
            acc_cfg = snapshot_config(base_cfg)
            acc_cfg.active_account_id = acc.id
            acc_cfg.auth.music_u = acc.music_u
            acc_cfg.auth.csrf = acc.csrf
            acc_cfg.auth.raw_cookie = ""
            acc_cfg.strategy.target_period_score = resolve_effective_target_score(acc_cfg, acc)
            acc_scope = resolve_account_scope(acc_cfg, acc)

            owns_client = client_factory is None
            client = (
                client_factory(acc_cfg, acc)
                if client_factory is not None
                else NeteasePartnerClient(
                    api_config=acc_cfg.api,
                    music_u=acc.music_u,
                    csrf=acc.csrf,
                    stop_event=stop_event,
                )
            )
            runner = TaskRunner(
                config=acc_cfg,
                client=client,
                strategy=RatingStrategy(acc_cfg.strategy),
                store=store,
                sleep_fn=sleep_fn,
                stop_event=stop_event,
                progress_callback=progress_callback,
                account_scope=acc_scope.plan_scope,
                acquire_lock=False,
                entry_name=entry_name,
            )
            try:
                summary = runner.run(
                    dry_run=effective_dry_run,
                    ignore_cooldown=ignore_cooldown,
                    force_run=force_run,
                )
            finally:
                if owns_client:
                    client.close()
            batch.summaries.append(summary)
            batch.total_base += summary.base_submitted
            batch.total_extra += summary.extra_submitted
            batch.total_multi_dim += summary.multi_dim_submitted
            batch.total_failed += summary.failed_count

            prev_hit_network = not (summary.skipped_by_plan or summary.cooldown_blocked)
            if summary.needs_manual_verify or summary.outcome == OUTCOME_NEEDS_VERIFY:
                batch.needs_manual_verify = True
                batch.error_accounts += 1
                last_error_code = EXIT_NEEDS_VERIFY
                break
            if summary.cancelled or summary.outcome == OUTCOME_CANCELLED:
                batch.cancelled = True
                break
            if summary.skipped_by_plan or summary.outcome == OUTCOME_SKIPPED:
                batch.skipped_accounts += 1
            elif summary.outcome == OUTCOME_PROTECTED_STOP or summary.circuit_broken:
                any_partial_or_cb = True
                batch.error_accounts += 1
                if summary.exit_code != EXIT_OK:
                    last_error_code = summary.exit_code
            elif summary.outcome == OUTCOME_PARTIAL_SUCCESS:
                any_partial_or_cb = True
                any_ok = True
            elif summary.exit_code != EXIT_OK or summary.outcome == OUTCOME_FAILED:
                batch.error_accounts += 1
                last_error_code = summary.exit_code or EXIT_ERROR
            else:
                any_ok = True
    finally:
        batch_lock.release()

    result = finalize_batch_summary(
        batch,
        len(accounts),
        effective_dry_run=effective_dry_run,
        any_ok=any_ok,
        any_partial_or_cb=any_partial_or_cb,
        last_error_code=last_error_code,
    )
    if paused_names:
        result.skipped_accounts += len(paused_names)
        result.message += f"（另跳过暂停账号 {len(paused_names)} 个）"
    notify_batch_summary(base_cfg, result)
    return result

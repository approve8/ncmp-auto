"""Task execution orchestration for NetEase Cloud Music Partner daily & extra evaluations."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable

from .api import (
    AccountInfo,
    ApiRequestError,
    AuthExpiredError,
    DailyTaskInfo,
    NeteasePartnerClient,
    PartnerWork,
    RiskControlError,
)
from .config import AppConfig, mask_secret, save_cookies
from .storage import EvaluationRecord, ProgressStore, get_week_id, now_cst
from .strategy import RatingStrategy

logger = logging.getLogger("ncmp_auto.runner")

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_AUTH_EXPIRED = 2
EXIT_RISK_CONTROL = 3


@dataclass
class RunSummary:
    exit_code: int = EXIT_OK
    account: AccountInfo | None = None
    base_submitted: int = 0
    extra_submitted: int = 0
    failed_count: int = 0
    dry_run: bool = False
    base_completed: bool = False
    weekly_score: float | None = None
    cancelled: bool = False
    cooldown_blocked: bool = False
    circuit_broken: bool = False
    message: str = ""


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
    ) -> None:
        self.config = config
        self.client = client
        self.strategy = strategy
        self.store = store
        self.sleep_fn = sleep_fn
        self.stop_event = stop_event
        self._last_server_extra_count: int | None = None
        self._last_receipt_score: int | None = None

    def _is_cancelled(self) -> bool:
        return bool(self.stop_event is not None and self.stop_event.is_set())

    def _wait_with_cancel(self, seconds: float) -> bool:
        """Sleep for `seconds`, returning True immediately if stop_event is triggered."""
        if seconds <= 0:
            return self._is_cancelled()
        if self.stop_event is not None:
            return self.stop_event.wait(seconds)
        self.sleep_fn(seconds)
        return False

    def _record_and_submit(
        self,
        account: AccountInfo,
        work: PartnerWork,
        task_kind: str,
        dry_run: bool,
        is_first: bool,
    ) -> str | None:
        """Apply human-like delay, submit (or simulate) one evaluation, and log its receipt.

        Returns:
            "ok"      - accepted
            "skipped" - abnormal single track (405 资源状态异常), do not trip circuit breaker
            "failed"  - rejected / not accepted
            None      - cancelled before submission
        """
        if self._is_cancelled():
            return None

        decision = self.strategy.build_payload(work)
        song_label = work.song_name or f"work_{work.work_id}"
        artist_suffix = f" - {work.artist_name}" if work.artist_name else ""

        delay, is_long = self.strategy.pick_song_delay(is_first=is_first)
        if delay > 0:
            if is_long:
                logger.info("模拟完整试听/长停顿等待 %.1f 秒...", delay)
            else:
                logger.info("模拟听歌等待 %.1f 秒后提交评定...", delay)
            if self._wait_with_cancel(delay):
                return None

        if self._is_cancelled():
            return None

        wait_sec_val = round(delay, 1)
        current = now_cst()
        date_cst = current.strftime("%Y-%m-%d")
        ts_cst = current.strftime("%Y-%m-%d %H:%M:%S")
        week_id = get_week_id(current)

        if dry_run:
            logger.info(
                "[演练][%s] 将评定 《%s%s》 (taskId=%s, workId=%s) -> %d 分 (间隔 %.1fs)",
                task_kind,
                song_label,
                artist_suffix,
                work.task_id,
                work.work_id,
                decision.score,
                wait_sec_val,
            )
            self.store.append_record(
                EvaluationRecord(
                    timestamp_cst=ts_cst,
                    date_cst=date_cst,
                    week_id=week_id,
                    user_id=account.user_id,
                    nickname=account.nickname,
                    task_id=work.task_id,
                    work_id=work.work_id,
                    song_name=song_label,
                    task_kind=task_kind,
                    score=decision.score,
                    success=True,
                    receipt_code=200,
                    receipt_message="dry-run",
                    dry_run=True,
                    wait_sec=wait_sec_val,
                    is_long_pause=is_long,
                )
            )
            return "ok"

        if task_kind == "extra" and work.resource_id and hasattr(self.client, "report_play_end"):
            reported = self.client.report_play_end(work.work_id, work.resource_id)
            if reported is False:
                logger.warning(
                    "[extra] 上报 PLAY_END 返回非 200 《%s》 (workId=%s, resourceId=%s)",
                    song_label,
                    work.work_id,
                    work.resource_id,
                )
            if self.strategy.delay_max_sec > 0:
                if self._wait_with_cancel(0.8):
                    return None

        try:
            receipt = self.client.evaluate_work(
                task_id=work.task_id,
                work_id=work.work_id,
                score=decision.score,
                tags=decision.tags,
                custom_tags=decision.custom_tags,
                comment=decision.comment,
                sync_yun_circle=decision.sync_yun_circle,
                is_extra=(task_kind == "extra"),
            )
        except RiskControlError as exc:
            self.store.append_record(
                EvaluationRecord(
                    timestamp_cst=ts_cst,
                    date_cst=date_cst,
                    week_id=week_id,
                    user_id=account.user_id,
                    nickname=account.nickname,
                    task_id=work.task_id,
                    work_id=work.work_id,
                    song_name=song_label,
                    task_kind=task_kind,
                    score=decision.score,
                    success=False,
                    receipt_code=exc.code or 8821,
                    receipt_message=str(exc),
                    dry_run=False,
                    wait_sec=wait_sec_val,
                    is_long_pause=is_long,
                )
            )
            raise

        skipped_abnormal = bool(getattr(receipt, "skipped_abnormal", False) is True)
        cur_score = getattr(receipt, "cur_score", None)
        if type(cur_score) is int and cur_score >= 0:
            self._last_receipt_score = cur_score
        today_ext = getattr(receipt, "today_extend_eva_num", None)
        if type(today_ext) is int and today_ext >= 0:
            self._last_server_extra_count = today_ext

        self.store.append_record(
            EvaluationRecord(
                timestamp_cst=ts_cst,
                date_cst=date_cst,
                week_id=week_id,
                user_id=account.user_id,
                nickname=account.nickname,
                task_id=work.task_id,
                work_id=work.work_id,
                song_name=song_label,
                task_kind=task_kind,
                score=decision.score,
                success=receipt.success,
                receipt_code=receipt.code,
                receipt_message=receipt.message,
                dry_run=False,
                wait_sec=wait_sec_val,
                is_long_pause=is_long,
            )
        )

        if skipped_abnormal:
            logger.warning(
                "[%s] 作品资源状态异常 (code=%s)，已跳过 《%s%s》 (workId=%s)，不计入完成数也不触发熔断",
                task_kind,
                receipt.code,
                song_label,
                artist_suffix,
                work.work_id,
            )
            return "skipped"

        if receipt.success:
            extra_note = f", 今日额外={today_ext}" if type(today_ext) is int else ""
            logger.info(
                "[%s] 评定成功 《%s%s》 (workId=%s) -> %d 分 (code=%s, 间隔 %.1fs%s)",
                task_kind,
                song_label,
                artist_suffix,
                work.work_id,
                decision.score,
                receipt.code,
                wait_sec_val,
                extra_note,
            )
            return "ok"

        logger.warning(
            "[%s] 评定未受理 《%s%s》 (workId=%s): code=%s, msg=%s",
            task_kind,
            song_label,
            artist_suffix,
            work.work_id,
            receipt.code,
            receipt.message,
        )
        return "failed"

    def _try_refresh_cookie(self, account: AccountInfo) -> None:
        if not self.config.auth.auto_refresh:
            return
        interval = float(self.config.auth.refresh_interval_hours)
        if not self.store.should_auto_refresh(account.user_id, interval):
            logger.debug("距离上次续期不足 %.0f 小时，跳过本次续期请求", interval)
            return
        old_u = self.client.music_u
        old_csrf = self.client.csrf
        try:
            new_u, new_csrf = self.client.refresh_token()
        except (AuthExpiredError, RiskControlError):
            raise
        except ApiRequestError as exc:
            logger.warning("刷新登录态失败（将继续使用当前 Cookie 尝试执行）: %s", exc)
            return

        ts_cst = now_cst().strftime("%Y-%m-%d %H:%M:%S")
        self.store.update_account_state(account.user_id, account.nickname, last_refresh_cst=ts_cst)
        changed = (new_u and new_u != old_u) or (new_csrf and new_csrf != old_csrf)
        if changed:
            logger.info(
                "登录态已刷新: MUSIC_U=%s, __csrf=%s",
                mask_secret(new_u),
                mask_secret(new_csrf),
            )
            if self.config.loaded_from_file and self.config.config_path.is_file():
                save_cookies(self.config.config_path, new_u, new_csrf)
                logger.info("已将刷新后的 Cookie 写回 %s", self.config.config_path)
            else:
                logger.info("当前通过环境变量运行，未覆盖本地配置文件；如 Cookie 变更请同步更新 Secrets")
        else:
            logger.info("登录态校验/续期完成，Cookie 无变化")

    def run(self, *, dry_run: bool | None = None, ignore_cooldown: bool = False) -> RunSummary:
        """Execute full daily + extra music partner evaluation workflow."""
        effective_dry_run = self.config.strategy.dry_run if dry_run is None else dry_run
        summary = RunSummary(dry_run=effective_dry_run)

        if not self.client.music_u:
            summary.exit_code = EXIT_AUTH_EXPIRED
            summary.message = "未配置 MUSIC_U，请先使用 GUI 一键提取 Cookie 或运行 `python main.py login`。"
            logger.error(summary.message)
            return summary

        if not effective_dry_run and not ignore_cooldown:
            active_cooldown = self.store.get_any_active_risk_cooldown()
            if active_cooldown is not None:
                _uid, until_cst, reason = active_cooldown
                summary.exit_code = EXIT_RISK_CONTROL
                summary.cooldown_blocked = True
                summary.message = (
                    f"账号处于风控冷却保护期（至 {until_cst} UTC+8），已跳过本次请求以保护合伙人资格。"
                    f"原因: {reason or '近期触发风控'}"
                )
                logger.error(summary.message)
                return summary

        if not effective_dry_run:
            jitter = self.strategy.pick_startup_jitter()
            if jitter > 0:
                logger.info("启动随机抖动等待 %.1f 秒，避免固定时刻打卡特征...", jitter)
                if self._wait_with_cancel(jitter):
                    summary.cancelled = True
                    summary.message = "已手动停止（启动等待期间取消）"
                    summary.exit_code = EXIT_OK
                    logger.info(summary.message)
                    return summary

        try:
            account = self.client.get_account_info()
            summary.account = account
            logger.info("登录账号: %s (userId=%s)", account.nickname, account.user_id)

            self._try_refresh_cookie(account)

            today_cst = now_cst().strftime("%Y-%m-%d")
            done_base_today, done_extra_today = self.store.get_today_counts(account.user_id, today_cst)
            base_limit = max(0, int(self.config.strategy.base_daily_limit))
            extra_limit = max(0, int(self.config.strategy.extra_daily_limit))
            max_consecutive_failures = max(0, int(self.config.strategy.max_consecutive_failures))

            task: DailyTaskInfo = self.client.get_daily_task()
            logger.info(
                "获取任务成功: taskId=%s, status=%s, completed=%s, 待评/基础作品=%d, 额外作品=%d, 本周积分=%s",
                task.task_id or "-",
                task.status or "-",
                task.completed,
                len(task.works),
                len(task.extra_works),
                task.weekly_score if task.weekly_score is not None else "未知",
            )

            seen_work_ids: set[str] = set()
            submitted_any = False
            consecutive_failures = 0
            self._last_server_extra_count = None
            self._last_receipt_score = None

            # --- Phase 1: Base daily task works ---
            remaining_base = max(0, base_limit - done_base_today)
            if not task.completed and remaining_base > 0:
                pending_base = self.strategy.maybe_shuffle_works(
                    [w for w in task.works if not w.completed and w.work_id not in seen_work_ids]
                )
                for work in pending_base:
                    if self._is_cancelled():
                        summary.cancelled = True
                        break
                    if summary.base_submitted >= remaining_base:
                        break
                    seen_work_ids.add(work.work_id)
                    outcome = self._record_and_submit(
                        account=account,
                        work=work,
                        task_kind="base",
                        dry_run=effective_dry_run,
                        is_first=not submitted_any,
                    )
                    if outcome is None:
                        summary.cancelled = True
                        break
                    submitted_any = True
                    if outcome == "ok":
                        summary.base_submitted += 1
                        consecutive_failures = 0
                    elif outcome == "failed":
                        summary.failed_count += 1
                        consecutive_failures += 1
                        if max_consecutive_failures > 0 and consecutive_failures >= max_consecutive_failures:
                            summary.circuit_broken = True
                            logger.error(
                                "连续 %d 次评定未受理，触发熔断保护立即停止后续提交",
                                consecutive_failures,
                            )
                            break
            elif task.completed:
                logger.info("今日基础评定任务已完成，跳过基础任务阶段")
            else:
                logger.info("今日基础任务本地记录已达上限 (%d/%d)，跳过基础任务阶段", done_base_today, base_limit)

            # --- Phase 2: Extra evaluation works ---
            platform_cap = getattr(task, "platform_extra_limit", None)
            if not (isinstance(platform_cap, int) and not isinstance(platform_cap, bool)):
                platform_cap = None
            effective_extra_limit = min(extra_limit, platform_cap) if platform_cap is not None else extra_limit

            if not summary.cancelled and not summary.circuit_broken and self.config.strategy.enable_extra:
                remaining_extra = max(0, effective_extra_limit - done_extra_today)
                if remaining_extra == 0:
                    logger.info(
                        "今日额外评定已达上限 (本地=%d, 目标=%d, 平台上限=%s)，跳过额外任务阶段",
                        done_extra_today,
                        effective_extra_limit,
                        platform_cap if platform_cap is not None else "未知",
                    )
                else:
                    logger.info(
                        "开始额外评定阶段: 目标最多 %d 首（配置上限=%d, 平台上限=%s, 今日本地已评=%d）",
                        remaining_extra,
                        extra_limit,
                        platform_cap if platform_cap is not None else "未知",
                        done_extra_today,
                    )
                    max_fetch_rounds = 4
                    for loop_idx in range(max_fetch_rounds):
                        if self._is_cancelled() or summary.circuit_broken:
                            break
                        if summary.extra_submitted >= remaining_extra:
                            logger.info("已达到今日额外评定上限 (%d 首)，结束额外任务", effective_extra_limit)
                            break
                        if (
                            self._last_server_extra_count is not None
                            and self._last_server_extra_count >= effective_extra_limit
                        ):
                            logger.info(
                                "平台回执显示今日额外评定已达上限 (%d/%d)，结束额外任务",
                                self._last_server_extra_count,
                                effective_extra_limit,
                            )
                            break

                        if loop_idx > 0 or summary.base_submitted > 0:
                            trans_delay = self.strategy.pick_batch_transition_delay()
                            if trans_delay > 0 and self._wait_with_cancel(trans_delay):
                                summary.cancelled = True
                                break

                        # Prefer the dedicated `/api/music/partner/extra/wait/evaluate/work/list` endpoint.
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
                            if loop_idx > 0 or summary.base_submitted > 0 or not task.extra_works:
                                current_task = self.client.get_daily_task()
                            else:
                                current_task = task
                            raw_candidates = current_task.extra_works + current_task.works

                        candidates = self.strategy.maybe_shuffle_works(
                            [w for w in raw_candidates if not w.completed and w.work_id not in seen_work_ids]
                        )
                        if not candidates:
                            logger.info("没有更多待评定的额外作品，结束额外任务阶段")
                            break

                        progressed_in_loop = False
                        for work in candidates:
                            if self._is_cancelled():
                                summary.cancelled = True
                                break
                            if summary.extra_submitted >= remaining_extra:
                                break
                            if (
                                self._last_server_extra_count is not None
                                and self._last_server_extra_count >= effective_extra_limit
                            ):
                                break
                            seen_work_ids.add(work.work_id)
                            outcome = self._record_and_submit(
                                account=account,
                                work=work,
                                task_kind="extra",
                                dry_run=effective_dry_run,
                                is_first=not submitted_any,
                            )
                            if outcome is None:
                                summary.cancelled = True
                                break
                            submitted_any = True
                            progressed_in_loop = True
                            if outcome == "ok":
                                summary.extra_submitted += 1
                                consecutive_failures = 0
                            elif outcome == "failed":
                                summary.failed_count += 1
                                consecutive_failures += 1
                                if max_consecutive_failures > 0 and consecutive_failures >= max_consecutive_failures:
                                    summary.circuit_broken = True
                                    logger.error(
                                        "连续 %d 次评定未受理，触发熔断保护立即停止后续提交",
                                        consecutive_failures,
                                    )
                                    break

                        if summary.cancelled or summary.circuit_broken or not progressed_in_loop or effective_dry_run:
                            break
            elif not summary.cancelled and not summary.circuit_broken:
                logger.info("策略已关闭额外评定任务 (enable_extra=false)")

            if summary.cancelled:
                logger.info("收到停止指令，已安全中止剩余任务")
                summary.message = (
                    f"已手动停止: 基础提交 {summary.base_submitted} 次, "
                    f"额外提交 {summary.extra_submitted} 次, 失败 {summary.failed_count} 次"
                )
                summary.exit_code = EXIT_OK
                return summary

            # --- Phase 3: Final verification & state snapshot ---
            final_task = self.client.get_daily_task()
            summary.base_completed = final_task.completed
            weekly_score = final_task.weekly_score
            if hasattr(self.client, "get_partner_weekly_score"):
                home_score = self.client.get_partner_weekly_score()
                if isinstance(home_score, (int, float)) and not isinstance(home_score, bool):
                    weekly_score = float(home_score)
            summary.weekly_score = weekly_score

            ts_cst = now_cst().strftime("%Y-%m-%d %H:%M:%S")
            self.store.update_account_state(
                account.user_id,
                account.nickname,
                last_run_cst=ts_cst,
                last_weekly_score=weekly_score,
            )

            mode_label = "[演练] " if effective_dry_run else ""
            cb_label = " [已触发连续失败熔断]" if summary.circuit_broken else ""
            summary.message = (
                f"{mode_label}执行完成{cb_label}: 基础提交 {summary.base_submitted} 次, "
                f"额外提交 {summary.extra_submitted} 次, 失败 {summary.failed_count} 次, "
                f"基础任务完成状态={summary.base_completed}, "
                f"本周积分={summary.weekly_score if summary.weekly_score is not None else '未知'}"
            )
            logger.info(summary.message)
            summary.exit_code = EXIT_OK
            return summary

        except AuthExpiredError as exc:
            summary.exit_code = EXIT_AUTH_EXPIRED
            summary.message = f"登录态失效，已中止执行: {exc}。请重新提取 Cookie 或更新配置。"
            logger.error(summary.message)
            return summary
        except RiskControlError as exc:
            summary.exit_code = EXIT_RISK_CONTROL
            uid = summary.account.user_id if summary.account else "default"
            nick = summary.account.nickname if summary.account else ""
            until = self.store.set_risk_cooldown(
                uid,
                nick,
                self.config.strategy.risk_cooldown_hours,
                str(exc),
            )
            cooldown_hint = f"已自动开启风控冷却保护至 {until} (UTC+8)。" if until else ""
            summary.message = (
                f"触发风控拦截，已立即中止以保护账号: {exc}。{cooldown_hint}"
                "请勿高频重试，建议在浏览器完成验证后重新提取 Cookie。"
            )
            logger.error(summary.message)
            return summary
        except ApiRequestError as exc:
            summary.exit_code = EXIT_ERROR
            summary.message = f"接口请求失败: {exc}"
            logger.error(summary.message)
            return summary

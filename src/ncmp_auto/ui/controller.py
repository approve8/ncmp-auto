"""Background task controller decoupled from Tkinter layout (`NcmpGuiApp`)."""

from __future__ import annotations

import json
import logging
import sys
import threading
from tkinter import messagebox
from typing import TYPE_CHECKING, Callable

from ..api import (
    ApiRequestError,
    AuthExpiredError,
    OfflineMockPartnerClient,
    RiskControlError,
    fetch_status_snapshot,
    sanitize_inspect_payload,
)
from .. import __version__
from ..config import resolve_account_scope, save_app_config, save_cookies, snapshot_config, upsert_cookie_account
from ..notifier import send_notification
from ..runner import TaskRunner, run_all_accounts
from ..storage import get_week_id, now_cst
from ..strategy import RatingStrategy
from ..updater import check_github_release

if TYPE_CHECKING:
    from .app import NcmpGuiApp

logger = logging.getLogger("ncmp_auto.gui")


def _gui_attr(name: str, fallback):
    mod = sys.modules.get("ncmp_auto.gui")
    if mod is not None and hasattr(mod, name):
        return getattr(mod, name)
    return fallback


class AppController:
    """Executes all network I/O, task runs, and large CSV exports off the Tk main thread."""

    def __init__(self, app: NcmpGuiApp) -> None:
        self.app = app

    def check_status_async(self) -> None:
        app = self.app
        mb = _gui_attr("messagebox", messagebox)
        if app._running:
            return
        if not app.cfg.auth.music_u:
            mb.showwarning("提示", "未配置 MUSIC_U，请先点击“一键提取 Cookie”或前往账号管理。", parent=app.root)
            return
        app._set_busy(True, "检查状态中...")
        cfg_snap = snapshot_config(app.cfg)
        client = app._build_client()

        def _worker() -> None:
            try:
                snap = fetch_status_snapshot(client)
                today = now_cst().strftime("%Y-%m-%d")
                done_base, done_extra = app.store.get_today_counts(snap.account.user_id, today)
            except AuthExpiredError as exc:
                app._dispatch(lambda e=str(exc): app._on_auth_status_error("登录态失效", e, "登录失效"))
                return
            except RiskControlError as exc:
                app._dispatch(lambda e=str(exc): app._on_auth_status_error("风控拦截", e, "触发风控"))
                return
            except ApiRequestError as exc:
                app._dispatch(lambda e=str(exc): app._on_simple_error("查询失败", e, "空闲"))
                return

            account = snap.account
            task = snap.task
            weekly_score = snap.weekly_score
            period_score = snap.period_score
            period_anchor = snap.period_anchor
            extra_count = snap.extra_count

            def _apply() -> None:
                upsert_cookie_account(
                    app.cfg,
                    music_u=cfg_snap.auth.music_u,
                    csrf=cfg_snap.auth.csrf,
                    user_id=account.user_id,
                    nickname=account.nickname,
                    set_active=True,
                )
                if app.cfg.loaded_from_file and app.cfg.config_path.is_file() and not app.cfg.env_auth_overrides:
                    save_app_config(app.cfg)
                app._refresh_header_account_switcher()
                app.header_status_badge_var.set("有效 ✓")
                app.header_status_badge.set_tone("success", app.palette)
                app.account_var.set(app._format_account_badge(account))
                app.card_base_var.set("已完成" if task.completed else "未完成")
                app.card_local_var.set(f"{done_base} / {done_extra}")
                app.card_local_sub_var.set(f"本地提交：{done_base} 基础 / {done_extra} 额外")
                app.card_weekly_var.set(f"{weekly_score:g}" if weekly_score is not None else "暂无数据")
                app.card_period_var.set(f"{period_score:g}" if period_score is not None else "暂无数据")

                if weekly_score is not None or period_score is not None:
                    app.store.update_account_state(
                        account.user_id,
                        account.nickname,
                        last_weekly_score=weekly_score,
                        last_period_score=period_score,
                        last_period_index=period_anchor[0] if period_anchor else None,
                        last_week_in_period=period_anchor[1] if period_anchor else None,
                        score_week_id=get_week_id(),
                        sample_date_cst=today,
                    )
                if period_anchor is not None:
                    app.store.save_period_anchor(period_anchor[0], period_anchor[1])
                app._refresh_calendar_view()
                app.accounts_page.refresh_table()
                app.show_toast("账号状态已更新", tone="success")
                logger.info(
                    "状态检查完成: 账号=%s, 基础任务=%s, 基础/待评额外=%d/%d, 本周积分=%s, 本期累计=%s",
                    account.nickname,
                    "已完成" if task.completed else "未完成",
                    len(task.works),
                    extra_count,
                    weekly_score if weekly_score is not None else "暂无数据",
                    period_score if period_score is not None else "暂无数据",
                )
                app._set_busy(False, "空闲")

            app._dispatch(_apply)

        threading.Thread(target=_worker, daemon=True).start()

    def refresh_cookie_async(self) -> None:
        app = self.app
        mb = _gui_attr("messagebox", messagebox)
        if app._running:
            return
        if not app.cfg.auth.music_u:
            mb.showwarning("提示", "未配置 MUSIC_U，请先提取 Cookie 登录。", parent=app.root)
            return
        app._set_busy(True, "续期中...")
        cfg_snap = snapshot_config(app.cfg)
        client = app._build_client()
        old_u, old_csrf = client.music_u, client.csrf

        def _worker() -> None:
            try:
                account = client.get_account_info()
                new_u, new_csrf = client.refresh_token()
            except AuthExpiredError as exc:
                app._dispatch(lambda e=str(exc): app._on_auth_status_error("登录态失效", e, "登录失效"))
                return
            except RiskControlError as exc:
                app._dispatch(lambda e=str(exc): app._on_auth_status_error("风控拦截", e, "触发风控"))
                return
            except ApiRequestError as exc:
                app._dispatch(lambda e=str(exc): app._on_simple_error("续期失败", e, "空闲"))
                return

            changed = (new_u and new_u != old_u) or (new_csrf and new_csrf != old_csrf)
            if changed:
                save_cookies(cfg_snap.config_path, new_u, new_csrf, user_id=account.user_id, nickname=account.nickname)
            app.store.update_account_state(
                account.user_id,
                account.nickname,
                last_refresh_cst=now_cst().strftime("%Y-%m-%d %H:%M:%S"),
            )

            def _apply() -> None:
                upsert_cookie_account(
                    app.cfg,
                    music_u=new_u if changed else cfg_snap.auth.music_u,
                    csrf=new_csrf if changed else cfg_snap.auth.csrf,
                    user_id=account.user_id,
                    nickname=account.nickname,
                    set_active=True,
                )
                if changed:
                    app._loading_form = True
                    try:
                        app.var_music_u.set(new_u)
                        app.var_csrf.set(new_csrf)
                    finally:
                        app._loading_form = False
                    logger.info("Cookie 已更新并写回 %s", cfg_snap.config_path)
                    app.show_toast("Cookie 续期成功并已保存", tone="success")
                else:
                    logger.info("账号 %s 登录态正常，Cookie 无需变更", account.nickname)
                    app.show_toast("登录态正常，Cookie 无需变更", tone="info")
                app._refresh_header_account_switcher()
                app.account_var.set(app._format_account_badge(account))
                app.header_status_badge_var.set("有效 ✓")
                app.header_status_badge.set_tone("success", app.palette)
                app._set_busy(False, "空闲")

            app._dispatch(_apply)

        threading.Thread(target=_worker, daemon=True).start()

    def inspect_async(self) -> None:
        app = self.app
        mb = _gui_attr("messagebox", messagebox)
        if app._running:
            return
        if not app.cfg.auth.music_u:
            mb.showwarning("提示", "未配置 MUSIC_U，请先提取 Cookie 登录。", parent=app.root)
            return
        app._set_busy(True, "拉取接口中...")
        client = app._build_client()
        target = app.inspect_target_var.get()

        def _worker() -> None:
            try:
                if "extra" in target:
                    raw = client.get_extra_works_raw()
                    label = "额外待评列表"
                elif "home" in target:
                    raw = client.get_partner_home_raw()
                    label = "合伙人周期主页"
                else:
                    raw = client.get_daily_task_raw()
                    label = "每日任务"
                formatted = json.dumps(sanitize_inspect_payload(raw), ensure_ascii=False, indent=2)
            except (AuthExpiredError, RiskControlError, ApiRequestError) as exc:
                app._dispatch(lambda e=str(exc): app._on_simple_error("拉取失败", e, "空闲"))
                return

            def _apply() -> None:
                app._last_inspect_json = formatted
                app.inspect_text.config(state="normal")
                app.inspect_text.delete("1.0", "end")
                app.inspect_text.insert("1.0", formatted)
                app.inspect_text.config(state="disabled")
                logger.info("已拉取%s脱敏 JSON 结构", label)
                app.show_toast(f"已拉取{label}（已自动脱敏）", tone="success")
                app._set_busy(False, "空闲")

            app._dispatch(_apply)

        threading.Thread(target=_worker, daemon=True).start()

    def start_offline_sim_async(self) -> None:
        app = self.app
        mb = _gui_attr("messagebox", messagebox)
        if app._running or app._state_blocked:
            return
        try:
            cfg = snapshot_config(app._collect_and_validate_config())
            cfg.strategy.dry_run = True
            cfg.strategy.delay_min_sec = 0.0
            cfg.strategy.delay_max_sec = 0.0
            cfg.strategy.startup_jitter_max_sec = 0.0
            cfg.auth.auto_refresh = False
            strategy = RatingStrategy(cfg.strategy)
        except ValueError as exc:
            mb.showerror("策略参数错误", str(exc), parent=app.root)
            return

        app._stop_event = threading.Event()
        stop_event = app._stop_event
        app.progress_bar.configure(value=0)
        app.progress_pct_var.set("0%")
        app.progress_var.set("正在执行完全离线模拟演练...")
        app._set_busy(True, "离线模拟中...")

        runner = TaskRunner(
            config=cfg,
            client=OfflineMockPartnerClient(),  # type: ignore[arg-type]
            strategy=strategy,
            store=app.store,
            stop_event=stop_event,
            progress_callback=app._on_progress,
            entry_name="gui-offline-sim",
        )

        def _worker() -> None:
            try:
                summary = runner.run(dry_run=True)
            except Exception as exc:
                logger.exception("离线模拟发生异常")
                app._dispatch(lambda e=str(exc): app._on_simple_error("模拟异常", e, "异常"))
                return
            app._dispatch(lambda s=summary: app._on_run_finished(s))

        threading.Thread(target=_worker, daemon=True).start()

    def start_run_async(self, *, from_autorun: bool = False, force_dry_run: bool = False) -> None:
        app = self.app
        mb = _gui_attr("messagebox", messagebox)
        if app._running:
            return
        if app._state_blocked:
            mb.showerror("状态文件异常", "本地 state.json 处于异常锁定状态，请先在诊断中心恢复备份或重置后再运行。", parent=app.root)
            return
        try:
            cfg = snapshot_config(app._collect_and_validate_config())
            strategy = RatingStrategy(cfg.strategy)
        except ValueError as exc:
            mb.showerror("策略参数错误", str(exc), parent=app.root)
            return

        run_dry = True if force_dry_run else bool(app.quick_dry_run.get())
        use_all_accounts = (not force_dry_run) and bool(app.quick_all_accounts.get()) and len(cfg.accounts) > 1
        if not use_all_accounts and not cfg.auth.music_u:
            mb.showwarning("提示", "未配置 MUSIC_U，请先点击“一键提取 Cookie”或前往账号管理。", parent=app.root)
            return

        cfg.strategy.enable_extra = bool(app.quick_extra.get())
        cfg.auth.auto_refresh = False if run_dry else bool(app.quick_refresh.get())

        force_run = False
        if not use_all_accounts and not run_dry and not from_autorun:
            today_str = now_cst().strftime("%Y-%m-%d")
            scope = resolve_account_scope(cfg)
            completed = app.store.get_completed_dates(user_id=scope.record_user_id, strict_empty=scope.strict_empty)
            if today_str not in completed:
                day_plan = app.store.get_day_plan(
                    today_str,
                    account_scope=scope.plan_scope,
                    legacy_scopes=scope.legacy_plan_scopes,
                )
                if day_plan in {"manual_skip", "auto_skip"}:
                    if not mb.askyesno(
                        "今日计划为休息日",
                        "今日在「评定日历」中被设为“休息不打分”。\n\n是否临时强制执行今日评分？",
                        parent=app.root,
                    ):
                        return
                    force_run = True

        app._stop_event = threading.Event()
        stop_event = app._stop_event
        app.progress_bar.configure(value=0)
        app.progress_pct_var.set("0%")
        app.progress_var.set("正在准备只读预览..." if force_dry_run else "正在准备任务...")
        state_lbl = (
            ("多账号演练中..." if run_dry else "多账号评定中...")
            if use_all_accounts
            else ("演练预览中..." if run_dry else "评分运行中...")
        )
        app._set_busy(True, state_lbl)

        if use_all_accounts:
            def _batch_worker() -> None:
                try:
                    batch = run_all_accounts(
                        cfg,
                        app.store,
                        dry_run=run_dry,
                        force_run=force_run,
                        stop_event=stop_event,
                        progress_callback=app._on_progress,
                        entry_name="gui-batch",
                    )
                except Exception as exc:
                    logger.exception("多账号任务执行发生未预期异常")
                    app._dispatch(lambda e=str(exc): app._on_simple_error("运行异常", e, "异常"))
                    return
                app._dispatch(lambda b=batch: app._on_batch_run_finished(b))

            threading.Thread(target=_batch_worker, daemon=True).start()
            return

        client = app._build_client(stop_event=stop_event)
        runner = TaskRunner(
            config=cfg,
            client=client,
            strategy=strategy,
            store=app.store,
            stop_event=stop_event,
            progress_callback=app._on_progress,
            entry_name="gui-preview" if force_dry_run else "gui",
        )

        def _worker() -> None:
            try:
                summary = runner.run(dry_run=run_dry, force_run=force_run)
            except Exception as exc:
                logger.exception("任务执行发生未预期异常")
                app._dispatch(lambda e=str(exc): app._on_simple_error("运行异常", e, "异常"))
                return
            finally:
                client.close()
            app._dispatch(lambda s=summary: app._on_run_finished(s))

        threading.Thread(target=_worker, daemon=True).start()

    def export_csv_async(
        self,
        dest: str,
        *,
        week_id: str | None = None,
        user_id: str | None = None,
        query: str = "",
        include_dry_run: bool = True,
        only_dry_run: bool = False,
        start_date: str | None = None,
        end_date: str | None = None,
        on_done: Callable[[int, str], None] | None = None,
        on_error: Callable[[Exception], None] | None = None,
    ) -> threading.Thread:
        """Stream filtered CSV export on a background thread without blocking the GUI."""
        app = self.app

        def _worker() -> None:
            try:
                count = app.store.export_records_csv(
                    dest,
                    week_id=week_id,
                    user_id=user_id,
                    query=query,
                    include_dry_run=include_dry_run,
                    only_dry_run=only_dry_run,
                    start_date=start_date,
                    end_date=end_date,
                )
            except Exception as exc:
                if on_error is not None:
                    app._dispatch(lambda e=exc: on_error(e))
                else:
                    app._dispatch(
                        lambda e=str(exc): _gui_attr("messagebox", messagebox).showerror(
                            "导出失败",
                            f"写入 CSV 文件失败：{e}",
                            parent=app.root,
                        )
                    )
                return

            def _finish() -> None:
                logger.info("已导出 %d 条评定记录至 CSV: %s", count, dest)
                if on_done is not None:
                    on_done(count, dest)
                else:
                    app.show_toast(f"已导出 {count} 条记录至 CSV", tone="success")
                    _gui_attr("messagebox", messagebox).showinfo(
                        "导出成功",
                        f"已导出 {count} 条评定记录至：\n{dest}",
                        parent=app.root,
                    )

            app._dispatch(_finish)

        th = threading.Thread(target=_worker, daemon=True)
        th.start()
        return th

    def send_test_notification_async(self) -> None:
        """Validate current form notification config and send a redacted test message in background."""
        app = self.app
        mb = _gui_attr("messagebox", messagebox)
        try:
            cfg_snap = snapshot_config(app._collect_and_validate_config())
        except ValueError as exc:
            mb.showerror("通知配置无效", str(exc), parent=app.root)
            return

        notify_cfg = cfg_snap.notify
        app.show_toast("正在发送测试通知...", tone="info")

        def _worker() -> None:
            ok, msg = send_notification(
                notify_cfg,
                event_kind="success_summary",
                title="ncmp-auto 测试通知",
                body="这是一条来自图形界面的脱敏测试消息，收到即表示当前通知渠道配置正常。",
                is_test=True,
            )

            def _apply() -> None:
                if ok:
                    logger.info("测试通知发送成功: %s", msg)
                    app.show_toast(msg, tone="success")
                    mb.showinfo("测试通知已发送", msg, parent=app.root)
                else:
                    logger.warning("测试通知未成功: %s", msg)
                    app.show_toast(msg, tone="warning")
                    mb.showwarning("测试通知失败", msg, parent=app.root)

            app._dispatch(_apply)

        threading.Thread(target=_worker, daemon=True).start()

    def check_updates_async(self) -> None:
        """Read-only GitHub Releases API check running off the main thread."""
        import webbrowser

        app = self.app
        mb = _gui_attr("messagebox", messagebox)
        app.show_toast("正在检查新版本...", tone="info")

        def _worker() -> None:
            res = check_github_release(__version__)

            def _apply() -> None:
                if not res.ok:
                    app.show_toast(res.message, tone="warning")
                    mb.showwarning("检查更新失败", res.message, parent=app.root)
                    return
                if res.has_update:
                    app.show_toast(res.message, tone="info")
                    notes = f"\n\n更新说明：\n{res.release_notes}" if res.release_notes else ""
                    open_it = mb.askyesno(
                        "发现新版本",
                        f"{res.message}{notes}\n\n是否在浏览器中打开 GitHub Release 页面？\n（本程序不会自动下载或执行远程文件）",
                        parent=app.root,
                    )
                    if open_it and res.html_url:
                        webbrowser.open(res.html_url)
                else:
                    app.show_toast(res.message, tone="success")
                    mb.showinfo("已是最新版本", res.message, parent=app.root)

            app._dispatch(_apply)

        threading.Thread(target=_worker, daemon=True).start()

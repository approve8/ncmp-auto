"""Command-line interface for `ncmp-auto`."""

from __future__ import annotations

import argparse
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Sequence

from . import __version__
from .api import (
    ApiRequestError,
    AuthExpiredError,
    NeteasePartnerClient,
    OfflineMockPartnerClient,
    RiskControlError,
    fetch_status_snapshot,
    sanitize_inspect_payload,
)
from .config import (
    AppConfig,
    delete_cookie_account,
    find_cookie_account,
    get_active_account,
    load_config,
    mask_secret,
    save_app_config,
    save_cookies,
    snapshot_config,
    switch_cookie_account,
)
from .cookie_extractor import (
    CookieExtractCancelled,
    CookieExtractError,
    extract_cookie_via_browser,
    find_chromium_browsers,
)
from .logger import ensure_utf8_stdio, setup_logging
from .qrcode_gen import encode_qr_matrix, render_qr_ascii
from .runner import EXIT_AUTH_EXPIRED, EXIT_ERROR, EXIT_OK, EXIT_RISK_CONTROL, TaskRunner, run_all_accounts
from .storage import ProgressStore, StorageError, format_weekly_report, get_week_id, now_cst
from .strategy import RatingStrategy

logger = logging.getLogger("ncmp_auto.cli")


def _build_client(cfg: AppConfig) -> NeteasePartnerClient:
    return NeteasePartnerClient(
        api_config=cfg.api,
        music_u=cfg.auth.music_u,
        csrf=cfg.auth.csrf,
    )


def _render_qr_terminal(url: str, save_path: str | None) -> None:
    """Print QR code in terminal (zero-dependency) and optionally save a crisp PNG via Pillow."""
    try:
        print(render_qr_ascii(url, border=2))
    except Exception as exc:
        print(f"提示：终端二维码渲染失败（{exc}），可直接访问上方链接扫码登录。")
        return

    if save_path:
        try:
            matrix = encode_qr_matrix(url, border=4)
            img_path = Path(save_path)
            img_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                from PIL import Image  # type: ignore[import-not-found]

                scale = 8
                size = len(matrix) * scale
                img = Image.new("1", (size, size), 1)
                pixels = img.load()
                for r, row in enumerate(matrix):
                    for c, val in enumerate(row):
                        if val:
                            for dr in range(scale):
                                for dc in range(scale):
                                    pixels[c * scale + dc, r * scale + dr] = 0
                img.save(img_path)
            except ImportError:
                import qrcode  # type: ignore[import-not-found]

                qr = qrcode.QRCode(border=4)
                qr.add_data(url)
                qr.make(fit=True)
                qr.make_image(fill_color="black", back_color="white").save(img_path)
            print(f"二维码图片已保存至: {img_path}")
        except Exception as exc:
            print(f"保存二维码图片失败（不影响终端扫码）: {exc}")


def _cmd_run(args: argparse.Namespace) -> int:
    cfg = snapshot_config(load_config(args.config))
    if args.account:
        try:
            chosen = switch_cookie_account(cfg, args.account)
            logger.info("已指定账号执行: %s (MUSIC_U=%s)", chosen.name, mask_secret(chosen.music_u))
        except KeyError as exc:
            logger.error("%s", exc)
            return EXIT_ERROR
    if args.dry_run:
        cfg.strategy.dry_run = True
    if args.no_extra:
        cfg.strategy.enable_extra = False
    if args.no_refresh:
        cfg.auth.auto_refresh = False
    if args.max_extra is not None:
        cfg.strategy.extra_daily_limit = args.max_extra
    if args.jitter is not None:
        cfg.strategy.startup_jitter_max_sec = max(0.0, float(args.jitter))

    setup_logging(cfg.logging, debug=args.debug)
    store = ProgressStore(cfg.storage.data_dir)
    if args.offline_sim:
        cfg.strategy.dry_run = True
        cfg.strategy.delay_min_sec = 0.0
        cfg.strategy.delay_max_sec = 0.0
        cfg.strategy.startup_jitter_max_sec = 0.0
        cfg.auth.auto_refresh = False
        strategy = RatingStrategy(cfg.strategy)
        client = OfflineMockPartnerClient()
        runner = TaskRunner(
            config=cfg,
            client=client,  # type: ignore[arg-type]
            strategy=strategy,
            store=store,
            entry_name="cli-offline-sim",
        )
        summary = runner.run(dry_run=True)
        return summary.exit_code

    if args.all_accounts:
        batch = run_all_accounts(
            cfg,
            store,
            dry_run=cfg.strategy.dry_run,
            ignore_cooldown=args.ignore_cooldown,
            force_run=args.force,
            entry_name="cli-batch",
        )
        return batch.exit_code

    strategy = RatingStrategy(cfg.strategy)
    with _build_client(cfg) as client:
        runner = TaskRunner(config=cfg, client=client, strategy=strategy, store=store, entry_name="cli")
        summary = runner.run(
            dry_run=cfg.strategy.dry_run,
            ignore_cooldown=args.ignore_cooldown,
            force_run=args.force,
        )
    return summary.exit_code


def _cmd_login(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    setup_logging(cfg.logging, debug=args.debug)
    mode = args.mode
    if mode == "browser":
        browsers = find_chromium_browsers()
        if not browsers:
            logger.error("未检测到 Microsoft Edge 或 Google Chrome，请使用 `--mode qr` 或手动填写 Cookie。")
            return EXIT_ERROR
        try:
            extracted = extract_cookie_via_browser(
                browser=browsers[0],
                timeout_sec=max(30, int(args.timeout)),
                on_status=print,
            )
        except CookieExtractCancelled as exc:
            logger.warning("%s", exc)
            return EXIT_ERROR
        except CookieExtractError as exc:
            logger.error("一键提取 Cookie 失败: %s", exc)
            return EXIT_ERROR

        account = None
        with NeteasePartnerClient(api_config=cfg.api, music_u=extracted.music_u, csrf=extracted.csrf) as client:
            try:
                account = client.get_account_info()
                print(f"  账号   : {account.nickname} (userId={account.user_id})")
            except Exception as exc:
                logger.warning("凭证已保存，但拉取账号昵称失败: %s", exc)
        save_cookies(
            cfg.config_path,
            extracted.music_u,
            extracted.csrf,
            name=args.name or "",
            user_id=account.user_id if account else "",
            nickname=account.nickname if account else "",
        )
        ProgressStore(cfg.storage.data_dir).clear_risk_cooldown(account.user_id if account else None)
        print(
            f"\nCookie 提取成功！已保存至 {cfg.config_path}\n"
            f"  MUSIC_U: {mask_secret(extracted.music_u)}\n"
            f"  __csrf : {mask_secret(extracted.csrf)}"
        )
        return EXIT_OK

    with NeteasePartnerClient(api_config=cfg.api) as client:
        try:
            unikey = client.create_qr_key()
        except (ApiRequestError, RiskControlError) as exc:
            logger.error("创建扫码登录会话失败: %s", exc)
            return EXIT_ERROR

        login_url = f"https://music.163.com/login?codekey={unikey}"
        print("\n请使用网易云音乐 App 扫描以下二维码确认登录：")
        _render_qr_terminal(login_url, args.save_qr)
        print(f"\n备用登录链接：{login_url}\n")

        deadline = time.monotonic() + max(30, int(args.timeout))
        last_code = -1
        while time.monotonic() < deadline:
            try:
                status = client.poll_qr_status(unikey)
            except RiskControlError as exc:
                logger.error("扫码轮询触发风控: %s", exc)
                return EXIT_RISK_CONTROL
            except ApiRequestError as exc:
                logger.warning("扫码轮询暂时失败: %s", exc)
                time.sleep(2)
                continue

            if status.code != last_code:
                if status.code == 801:
                    print("等待扫码中...")
                elif status.code == 802:
                    print("已扫码，请在手机网易云音乐 App 上点击确认登录...")
                last_code = status.code

            if status.code == 800:
                logger.error("二维码已过期，请重新执行 `python main.py login`。")
                return EXIT_ERROR

            if status.code == 803:
                if not status.music_u:
                    logger.error("扫码已确认但未解析到 MUSIC_U Cookie，请检查响应或手动配置。")
                    return EXIT_ERROR

                save_cookies(cfg.config_path, status.music_u, status.csrf)
                ProgressStore(cfg.storage.data_dir).clear_risk_cooldown()
                print(
                    f"\n登录成功！凭证已保存至 {cfg.config_path}\n"
                    f"  MUSIC_U: {mask_secret(status.music_u)}\n"
                    f"  __csrf : {mask_secret(status.csrf)}"
                )
                try:
                    account = client.get_account_info()
                    print(f"  账号   : {account.nickname} (userId={account.user_id})")
                except Exception as exc:
                    logger.warning("凭证已保存，但拉取账号昵称失败: %s", exc)
                return EXIT_OK

            time.sleep(2)

        logger.error("扫码登录超时（%d 秒），请重试。", args.timeout)
        return EXIT_ERROR


def _cmd_refresh(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    setup_logging(cfg.logging, debug=args.debug)
    if not cfg.auth.music_u:
        logger.error("未配置 MUSIC_U，请先运行 `python main.py login`。")
        return EXIT_AUTH_EXPIRED

    store = ProgressStore(cfg.storage.data_dir)
    with _build_client(cfg) as client:
        old_u, old_csrf = client.music_u, client.csrf

        try:
            account = client.get_account_info()
            new_u, new_csrf = client.refresh_token()
        except AuthExpiredError as exc:
            logger.error("登录态已失效，无法续期: %s", exc)
            return EXIT_AUTH_EXPIRED
        except RiskControlError as exc:
            logger.error("续期触发风控拦截: %s", exc)
            return EXIT_RISK_CONTROL
        except ApiRequestError as exc:
            logger.error("续期请求失败: %s", exc)
            return EXIT_ERROR

    store.update_account_state(
        account.user_id,
        account.nickname,
        last_refresh_cst=now_cst().strftime("%Y-%m-%d %H:%M:%S"),
    )
    changed = (new_u and new_u != old_u) or (new_csrf and new_csrf != old_csrf)
    if changed:
        logger.info("Cookie 已更新: MUSIC_U=%s, __csrf=%s", mask_secret(new_u), mask_secret(new_csrf))
        if cfg.loaded_from_file and cfg.config_path.is_file():
            save_cookies(cfg.config_path, new_u, new_csrf)
            logger.info("已写回配置文件: %s", cfg.config_path)
    else:
        logger.info("账号 %s 登录态正常，Cookie 无需变更", account.nickname)
    return EXIT_OK


def _cmd_status(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    setup_logging(cfg.logging, debug=args.debug)
    store = ProgressStore(cfg.storage.data_dir)
    today = now_cst().strftime("%Y-%m-%d")

    if args.all_accounts:
        if not cfg.accounts:
            print("当前未配置多账号列表，将查询默认账号状态。")
        else:
            def _probe(acc_obj):
                with NeteasePartnerClient(api_config=cfg.api, music_u=acc_obj.music_u, csrf=acc_obj.csrf) as c:
                    try:
                        snap = fetch_status_snapshot(c)
                        done_b, done_e = store.get_today_counts(snap.account.user_id, today)
                        return acc_obj.name, snap, done_b, done_e, ""
                    except Exception as exc:
                        return acc_obj.name, None, 0, 0, str(exc)

            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(_probe, cfg.accounts))
            print(f"=== 多账号状态一览 ({today} UTC+8) ===")
            for name, snap, done_b, done_e, err in results:
                if snap is None:
                    print(f"  [异常] {name}: {err}")
                    continue
                ws = f"{snap.weekly_score:g}" if snap.weekly_score is not None else "未知"
                ps = f" / 本期 {snap.period_score:g}" if snap.period_score is not None else ""
                base_txt = "已完成" if snap.task.completed else "未完成"
                print(
                    f"  [正常] {name} ({snap.account.nickname}, uid={snap.account.user_id}) | "
                    f"基础={base_txt} | 本地={done_b}/{done_e} | 待评额外={snap.extra_count} | 本周={ws}{ps}"
                )
            return EXIT_OK

    if args.account:
        try:
            switch_cookie_account(cfg, args.account)
        except KeyError as exc:
            logger.error("%s", exc)
            return EXIT_ERROR
    if not cfg.auth.music_u:
        logger.error("未配置 MUSIC_U，请先运行 `python main.py login`。")
        return EXIT_AUTH_EXPIRED

    with _build_client(cfg) as client:
        try:
            snap = fetch_status_snapshot(client)
        except AuthExpiredError as exc:
            logger.error("登录态已失效: %s", exc)
            return EXIT_AUTH_EXPIRED
        except RiskControlError as exc:
            logger.error("触发风控拦截: %s", exc)
            return EXIT_RISK_CONTROL
        except ApiRequestError as exc:
            logger.error("查询状态失败: %s", exc)
            return EXIT_ERROR

    if snap.period_anchor is not None:
        store.save_period_anchor(snap.period_anchor[0], snap.period_anchor[1])
    if snap.weekly_score is not None or snap.period_score is not None:
        store.update_account_state(
            snap.account.user_id,
            snap.account.nickname,
            last_weekly_score=snap.weekly_score,
            last_period_score=snap.period_score,
            last_period_index=snap.period_anchor[0] if snap.period_anchor else None,
            last_week_in_period=snap.period_anchor[1] if snap.period_anchor else None,
            score_week_id=get_week_id(),
        )

    done_base, done_extra = store.get_today_counts(snap.account.user_id, today)
    print(f"账号昵称        : {snap.account.nickname} (userId={snap.account.user_id})")
    print(f"任务日期        : {today} (UTC+8)")
    print(f"今日 taskId     : {snap.task.task_id or '-'}")
    print(f"基础任务状态    : {'已完成' if snap.task.completed else '未完成'} (status={snap.task.status or '-'})")
    print(f"返回作品数量    : 基础 {len(snap.task.works)} / 待评额外 {snap.extra_count}")
    print(f"平台额外上限    : {snap.task.platform_extra_limit if snap.task.platform_extra_limit is not None else '未知'}")
    print(f"接口本周积分    : {snap.weekly_score if snap.weekly_score is not None else '未知'}")
    if snap.period_score is not None:
        print(f"官方本期累计    : {snap.period_score:g}")
    print(f"本地已记录提交  : 基础 {done_base} / 额外 {done_extra}")
    return EXIT_OK


def _cmd_stats(args: argparse.Namespace) -> int:
    ensure_utf8_stdio()
    cfg = load_config(args.config)
    store = ProgressStore(cfg.storage.data_dir)
    filter_uid: str | None = None
    if args.account:
        matched = find_cookie_account(cfg, args.account)
        filter_uid = (matched.user_id if (matched and matched.user_id) else args.account)
    if args.export_csv:
        count = store.export_records_csv(args.export_csv, week_id=args.week, user_id=filter_uid)
        print(f"已导出 {count} 条评定记录至: {args.export_csv}")
        return EXIT_OK
    report = store.build_weekly_report(week_id=args.week, user_id=filter_uid)
    print(format_weekly_report(report, markdown=args.markdown))
    return EXIT_OK


def _cmd_inspect(args: argparse.Namespace) -> int:
    ensure_utf8_stdio()
    cfg = load_config(args.config)
    setup_logging(cfg.logging, debug=args.debug)
    if not cfg.auth.music_u:
        logger.error("未配置 MUSIC_U，请先运行 `python main.py login`。")
        return EXIT_AUTH_EXPIRED

    with _build_client(cfg) as client:
        try:
            if args.target == "extra":
                raw = client.get_extra_works_raw()
            elif args.target == "home":
                raw = client.get_partner_home_raw()
            else:
                raw = client.get_daily_task_raw()
        except AuthExpiredError as exc:
            logger.error("登录态已失效: %s", exc)
            return EXIT_AUTH_EXPIRED
        except RiskControlError as exc:
            logger.error("触发风控拦截: %s", exc)
            return EXIT_RISK_CONTROL
        except ApiRequestError as exc:
            logger.error("获取原始任务结构失败: %s", exc)
            return EXIT_ERROR

    output = raw if args.raw else sanitize_inspect_payload(raw)
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return EXIT_OK


def _cmd_gui(args: argparse.Namespace) -> int:
    from .gui import launch_gui

    return launch_gui(
        config_path=args.config,
        debug=args.debug,
        auto_run=args.auto_run,
        auto_close=args.auto_close,
        startup_delay_sec=args.startup_delay,
        all_accounts=args.all_accounts,
    )


def _cmd_autostart(args: argparse.Namespace) -> int:
    from .scheduler import (
        AUTOSTART_VALUE_NAME,
        SchedulerError,
        disable_autostart,
        enable_autostart,
        query_autostart,
    )

    try:
        if args.action == "status":
            st = query_autostart()
            if not st.enabled:
                print(f"开机自启动 ({AUTOSTART_VALUE_NAME}): 未开启")
                return EXIT_OK
            mode_desc = "打开窗口自动评分" if st.mode == "gui" else "后台静默运行"
            close_desc = "完成后自动关闭/退出" if st.auto_close else "完成后保留窗口"
            print(f"开机自启动 ({AUTOSTART_VALUE_NAME}): 已开启")
            print(f"运行模式    : {mode_desc}（{close_desc}）")
            print(f"多账号顺序  : {'是' if st.all_accounts else '否'}")
            print(f"启动等待    : {st.delay_sec} 秒")
            print(f"启动命令    : {st.command}")
            return EXIT_OK
        if args.action == "enable":
            cfg_path = Path(args.config) if args.config else None
            st = enable_autostart(
                mode=args.mode,
                delay_sec=args.delay,
                auto_close=not args.no_auto_close,
                all_accounts=args.all_accounts,
                config_path=cfg_path,
            )
            mode_desc = "打开窗口自动评分" if st.mode == "gui" else "后台静默运行"
            print(f"已开启 Windows 开机自启动：{mode_desc}（等待 {st.delay_sec} 秒，自动关闭={'是' if st.auto_close else '否'}）")
            return EXIT_OK
        if args.action == "disable":
            removed = disable_autostart()
            print("已关闭 Windows 开机自启动。" if removed else "当前未开启开机自启动。")
            return EXIT_OK
    except (SchedulerError, ValueError) as exc:
        logger.error("开机自启动操作失败: %s", exc)
        return EXIT_ERROR
    return EXIT_ERROR


def _cmd_accounts(args: argparse.Namespace) -> int:
    ensure_utf8_stdio()
    cfg = load_config(args.config)
    action = args.action
    if action == "list":
        if not cfg.accounts:
            if not cfg.auth.music_u:
                print("当前尚未保存任何账号 Cookie。")
                return EXIT_OK
            print("当前配置使用单账号模式（可通过 GUI「管理 Cookie」或 `login --name` 添加多账号）：")
            print(f"  * [默认] MUSIC_U={mask_secret(cfg.auth.music_u)}  __csrf={mask_secret(cfg.auth.csrf)}")
            return EXIT_OK
        active = get_active_account(cfg)
        active_id = active.id if active else ""
        print(f"已保存 {len(cfg.accounts)} 个账号 Cookie：")
        for acc in cfg.accounts:
            mark = "*" if acc.id == active_id else " "
            nick = acc.nickname or "-"
            uid = acc.user_id or "-"
            upd = acc.updated_at or "-"
            print(
                f"  {mark} [{acc.id}] {acc.name}  昵称={nick}  userId={uid}  "
                f"MUSIC_U={mask_secret(acc.music_u)}  更新={upd}"
            )
        return EXIT_OK
    if action == "use":
        if not args.target:
            logger.error("请指定要切换的账号标识（ID / userId / 备注名）。")
            return EXIT_ERROR
        try:
            acc = switch_cookie_account(cfg, args.target)
        except KeyError as exc:
            logger.error("%s", exc)
            return EXIT_ERROR
        save_app_config(cfg)
        print(f"已切换当前账号为：{acc.name} (id={acc.id}, MUSIC_U={mask_secret(acc.music_u)})")
        return EXIT_OK
    if action == "remove":
        if not args.target:
            logger.error("请指定要删除的账号标识（ID / userId / 备注名）。")
            return EXIT_ERROR
        if not delete_cookie_account(cfg, args.target):
            logger.error("未找到账号: %s", args.target)
            return EXIT_ERROR
        save_app_config(cfg)
        print(f"已删除账号: {args.target}")
        return EXIT_OK
    return EXIT_ERROR


def _cmd_notify_test(args: argparse.Namespace) -> int:
    from .notifier import send_notification

    ensure_utf8_stdio()
    cfg = load_config(args.config)
    setup_logging(cfg.logging, debug=args.debug)
    ok, msg = send_notification(
        cfg.notify,
        event_kind="success_summary",
        title="ncmp-auto 测试通知",
        body="这是一条来自 ncmp-auto 的脱敏测试消息，收到即表示通知渠道配置正常。",
        is_test=True,
    )
    print(msg)
    return 0 if ok else 1


def _cmd_state_recover(args: argparse.Namespace) -> int:
    ensure_utf8_stdio()
    cfg = load_config(args.config)
    store = ProgressStore(cfg.storage.data_dir)
    if args.from_backup:
        try:
            archived = store.recover_state_from_backup()
        except StorageError as exc:
            logger.error("从备份恢复失败: %s", exc)
            return EXIT_ERROR
        print(f"已从有效备份恢复 state.json！原损坏文件已归档为: {archived or '无'}")
        return EXIT_OK
    if args.reset:
        try:
            archived = store.reset_corrupted_state()
        except StorageError as exc:
            logger.error("归档重置失败: %s", exc)
            return EXIT_ERROR
        print(f"已归档原状态文件并重置为空状态！原文件已保留为: {archived or '无'}")
        return EXIT_OK

    try:
        st = store.load_state()
        print(f"状态文件正常: {store.state_path}")
        print(f"包含账号记录数: {len(st.get('accounts', {}))}")
        print(f"备份文件可用: {'是' if store.has_valid_backup() else '否'} ({store.backup_state_path})")
        return EXIT_OK
    except StorageError as exc:
        print(f"状态文件异常: {exc}")
        print(f"可用备份: {'是' if exc.backup_available else '否'}")
        print("可执行以下任一命令显式修复：")
        if exc.backup_available:
            print("  python main.py state-recover --from-backup")
        print("  python main.py state-recover --reset")
        return EXIT_ERROR


def _cmd_schedule(args: argparse.Namespace) -> int:
    from .scheduler import SchedulerError, install_daily_task, query_daily_task, remove_daily_task

    try:
        if args.action == "status":
            st = query_daily_task()
            if not st.installed:
                print(f"定时任务 ({st.task_name}): {st.status_text}")
                return EXIT_OK
            print(f"定时任务    : {st.task_name} ({st.status_text})")
            print(f"每日时间    : {st.daily_time or '-'} (UTC+8)")
            print(f"多账号顺序  : {'是' if st.all_accounts else '否'}")
            print(f"启动抖动    : 0~{st.jitter_sec} 秒")
            print(f"错过补跑    : {'开启' if st.catch_up_missed else '关闭'}")
            print(f"下次运行    : {st.next_run or '-'}")
            print(f"上次运行    : {st.last_run or '-'} (结果={st.last_result or '-'})")
            return EXIT_OK
        if args.action == "enable":
            cfg_path = Path(args.config) if args.config else None
            st = install_daily_task(
                daily_time=args.time,
                jitter_sec=args.jitter,
                catch_up_missed=not args.no_catch_up,
                all_accounts=args.all_accounts,
                config_path=cfg_path,
            )
            print(f"已开启每日定时任务 {st.task_name}：每天 {args.time}（+ 0~{args.jitter} 秒随机抖动）")
            if st.next_run:
                print(f"下次运行时间：{st.next_run}")
            return EXIT_OK
        if args.action == "disable":
            removed = remove_daily_task()
            print("已关闭并删除每日定时任务。" if removed else "当前未开启每日定时任务。")
            return EXIT_OK
    except (SchedulerError, ValueError) as exc:
        logger.error("定时任务操作失败: %s", exc)
        return EXIT_ERROR
    return EXIT_ERROR


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ncmp-auto",
        description="网易云音乐-音乐合伙人自动评分 CLI 工具",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--config",
        default=None,
        help="配置文件路径（默认: config/setting.yaml）",
    )
    common.add_argument(
        "--debug",
        action="store_true",
        help="启用 DEBUG 级别日志",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    run_p = subparsers.add_parser("run", parents=[common], help="执行每日基础与额外评定任务")
    run_p.add_argument("--dry-run", action="store_true", help="演练模式（不实际提交评分）")
    run_p.add_argument("--no-extra", action="store_true", help="禁用额外评定任务")
    run_p.add_argument("--no-refresh", action="store_true", help="跳过执行前的登录态续期")
    run_p.add_argument("--max-extra", type=int, default=None, help="覆盖今日额外评定数量上限")
    run_p.add_argument("--jitter", type=float, default=None, help="覆盖启动随机抖动上限秒数（0=不等待）")
    run_p.add_argument("--ignore-cooldown", action="store_true", help="忽略本地风控冷却保护期强制运行")
    run_p.add_argument("--force", action="store_true", help="忽略今日日历/随机休息计划，强制执行评分")
    run_p.add_argument("--account", default=None, help="指定要执行的已保存账号（ID / userId / 备注名）")
    run_p.add_argument("--all-accounts", action="store_true", help="按安全间隔顺序执行所有已保存账号")
    run_p.add_argument("--offline-sim", action="store_true", help="完全离线模拟演练（无需 Cookie 或网络，不改正式状态）")
    run_p.set_defaults(func=_cmd_run)

    login_p = subparsers.add_parser("login", parents=[common], help="登录获取并保存 Cookie（默认浏览器一键提取）")
    login_p.add_argument(
        "--mode",
        choices=("browser", "qr"),
        default="browser",
        help="登录方式：browser=打开临时浏览器自动提取 Cookie（推荐），qr=终端扫码登录",
    )
    login_p.add_argument("--name", default=None, help="为本次登录保存的账号设置备注名")
    login_p.add_argument("--save-qr", default=None, help="qr 模式下将二维码同时保存为 PNG 图片路径")
    login_p.add_argument("--timeout", type=int, default=180, help="等待登录超时秒数（默认 180）")
    login_p.set_defaults(func=_cmd_login)

    refresh_p = subparsers.add_parser("refresh", parents=[common], help="校验并刷新登录态 Cookie")
    refresh_p.set_defaults(func=_cmd_refresh)

    status_p = subparsers.add_parser("status", parents=[common], help="查看当前账号及今日任务状态")
    status_p.add_argument("--account", default=None, help="指定要查询的已保存账号（ID / userId / 备注名）")
    status_p.add_argument("--all-accounts", action="store_true", help="并发查询所有已保存账号状态一览")
    status_p.set_defaults(func=_cmd_status)

    acc_p = subparsers.add_parser("accounts", parents=[common], help="管理多个已保存账号 Cookie（列表/切换/删除）")
    acc_p.add_argument("action", choices=("list", "use", "remove"), help="list=查看，use=切换，remove=删除")
    acc_p.add_argument("target", nargs="?", default=None, help="账号标识（ID / userId / 备注名）")
    acc_p.set_defaults(func=_cmd_accounts)

    stats_p = subparsers.add_parser("stats", parents=[common], help="查看本地周积分与评定统计报告")
    stats_p.add_argument("--week", default=None, help="指定 ISO 周，例如 2026-W52（默认本周）")
    stats_p.add_argument("--account", default=None, help="按账号筛选（ID / userId / 备注名）")
    stats_p.add_argument("--markdown", action="store_true", help="以 Markdown 格式输出（适合 Actions 摘要）")
    stats_p.add_argument("--export-csv", default=None, help="导出评定历史为 Excel 兼容 CSV 文件路径")
    stats_p.set_defaults(func=_cmd_stats)

    inspect_p = subparsers.add_parser("inspect", parents=[common], help="打印每日任务原始 JSON 结构用于排障")
    inspect_p.add_argument("--target", choices=("daily", "extra", "home"), default="daily", help="要检查的接口")
    inspect_p.add_argument("--raw", action="store_true", help="输出未脱敏原始字段（默认自动脱敏敏感信息）")
    inspect_p.set_defaults(func=_cmd_inspect)

    gui_p = subparsers.add_parser("gui", parents=[common], help="启动桌面图形化窗口界面")
    gui_p.add_argument("--auto-run", action="store_true", help="启动后自动开始评分任务")
    gui_p.add_argument("--auto-close", action="store_true", help="任务正常完成后自动关闭窗口")
    gui_p.add_argument("--startup-delay", type=int, default=0, help="自启后等待联网秒数（默认 0）")
    gui_p.add_argument("--all-accounts", action="store_true", help="自动顺序执行全部已保存账号")
    gui_p.set_defaults(func=_cmd_gui)

    auto_p = subparsers.add_parser("autostart", parents=[common], help="管理 Windows 开机自启动")
    auto_p.add_argument("action", choices=("status", "enable", "disable"), help="查看/开启/关闭开机自启动")
    auto_p.add_argument("--mode", choices=("gui", "silent"), default="gui", help="自启动模式：gui=开窗口完成后自动关闭，silent=纯后台静默")
    auto_p.add_argument("--delay", type=int, default=25, help="开机等待联网秒数（默认 25）")
    auto_p.add_argument("--no-auto-close", action="store_true", help="gui 模式下任务完成后不自动关闭窗口")
    auto_p.add_argument("--all-accounts", action="store_true", help="开机自启时顺序评定全部已保存账号")
    auto_p.set_defaults(func=_cmd_autostart)

    sched_p = subparsers.add_parser("schedule", parents=[common], help="管理 Windows 本地每日定时任务")
    sched_p.add_argument("action", choices=("status", "enable", "disable"), help="查看/开启/关闭定时任务")
    sched_p.add_argument("--time", default="09:30", help="每日运行时间 HH:MM（默认 09:30）")
    sched_p.add_argument("--jitter", type=int, default=300, help="启动随机抖动上限秒数（默认 300）")
    sched_p.add_argument("--no-catch-up", action="store_true", help="关闭错过计划时间时的开机补跑")
    sched_p.add_argument("--all-accounts", action="store_true", help="定时任务顺序评定全部已保存账号")
    sched_p.set_defaults(func=_cmd_schedule)

    recover_p = subparsers.add_parser("state-recover", parents=[common], help="诊断或恢复损坏的本地 state.json 状态文件")
    recover_group = recover_p.add_mutually_exclusive_group()
    recover_group.add_argument("--from-backup", action="store_true", help="归档损坏文件并从 state.json.bak 恢复")
    recover_group.add_argument("--reset", action="store_true", help="归档损坏文件并重置为空状态（历史 JSONL 保留）")
    recover_p.set_defaults(func=_cmd_state_recover)

    notify_p = subparsers.add_parser("notify-test", parents=[common], help="发送一条脱敏测试通知以验证推送配置")
    notify_p.set_defaults(func=_cmd_notify_test)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))

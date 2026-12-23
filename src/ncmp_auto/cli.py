"""Command-line interface for `ncmp-auto`."""

from __future__ import annotations

import argparse
import json
import logging
import time
from pathlib import Path
from typing import Sequence

from . import __version__
from .api import (
    ApiRequestError,
    AuthExpiredError,
    NeteasePartnerClient,
    RiskControlError,
)
from .config import AppConfig, load_config, mask_secret, save_cookies
from .cookie_extractor import (
    CookieExtractCancelled,
    CookieExtractError,
    extract_cookie_via_browser,
    find_chromium_browsers,
)
from .logger import ensure_utf8_stdio, setup_logging
from .qrcode_gen import encode_qr_matrix, render_qr_ascii
from .runner import EXIT_AUTH_EXPIRED, EXIT_ERROR, EXIT_OK, EXIT_RISK_CONTROL, TaskRunner
from .storage import ProgressStore, format_weekly_report, now_cst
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
    cfg = load_config(args.config)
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
    strategy = RatingStrategy(cfg.strategy)
    client = _build_client(cfg)
    store = ProgressStore(cfg.storage.data_dir)
    runner = TaskRunner(config=cfg, client=client, strategy=strategy, store=store)
    summary = runner.run(dry_run=cfg.strategy.dry_run, ignore_cooldown=args.ignore_cooldown)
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

        save_cookies(cfg.config_path, extracted.music_u, extracted.csrf)
        ProgressStore(cfg.storage.data_dir).clear_risk_cooldown()
        print(
            f"\nCookie 提取成功！已保存至 {cfg.config_path}\n"
            f"  MUSIC_U: {mask_secret(extracted.music_u)}\n"
            f"  __csrf : {mask_secret(extracted.csrf)}"
        )
        client = NeteasePartnerClient(api_config=cfg.api, music_u=extracted.music_u, csrf=extracted.csrf)
        try:
            account = client.get_account_info()
            print(f"  账号   : {account.nickname} (userId={account.user_id})")
        except Exception as exc:
            logger.warning("凭证已保存，但拉取账号昵称失败: %s", exc)
        return EXIT_OK

    client = NeteasePartnerClient(api_config=cfg.api)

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

    client = _build_client(cfg)
    store = ProgressStore(cfg.storage.data_dir)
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
    if not cfg.auth.music_u:
        logger.error("未配置 MUSIC_U，请先运行 `python main.py login`。")
        return EXIT_AUTH_EXPIRED

    client = _build_client(cfg)
    store = ProgressStore(cfg.storage.data_dir)

    try:
        account = client.get_account_info()
        task = client.get_daily_task()
        weekly_score = task.weekly_score
        try:
            home_score = client.get_partner_weekly_score()
            if home_score is not None:
                weekly_score = home_score
        except Exception:
            pass
        extra_count = len(task.extra_works)
        try:
            extra_list = client.get_extra_works(default_task_id=task.task_id)
            extra_count = sum(1 for w in extra_list if not w.completed)
        except Exception:
            pass
    except AuthExpiredError as exc:
        logger.error("登录态已失效: %s", exc)
        return EXIT_AUTH_EXPIRED
    except RiskControlError as exc:
        logger.error("触发风控拦截: %s", exc)
        return EXIT_RISK_CONTROL
    except ApiRequestError as exc:
        logger.error("查询状态失败: %s", exc)
        return EXIT_ERROR

    today = now_cst().strftime("%Y-%m-%d")
    done_base, done_extra = store.get_today_counts(account.user_id, today)
    print(f"账号昵称        : {account.nickname} (userId={account.user_id})")
    print(f"任务日期        : {today} (UTC+8)")
    print(f"今日 taskId     : {task.task_id or '-'}")
    print(f"基础任务状态    : {'已完成' if task.completed else '未完成'} (status={task.status or '-'})")
    print(f"返回作品数量    : 基础 {len(task.works)} / 待评额外 {extra_count}")
    print(f"平台额外上限    : {task.platform_extra_limit if task.platform_extra_limit is not None else '未知'}")
    print(f"接口本周积分    : {weekly_score if weekly_score is not None else '未知'}")
    print(f"本地已记录提交  : 基础 {done_base} / 额外 {done_extra}")
    return EXIT_OK


def _cmd_stats(args: argparse.Namespace) -> int:
    ensure_utf8_stdio()
    cfg = load_config(args.config)
    store = ProgressStore(cfg.storage.data_dir)
    report = store.build_weekly_report(week_id=args.week)
    print(format_weekly_report(report, markdown=args.markdown))
    return EXIT_OK


def _cmd_inspect(args: argparse.Namespace) -> int:
    ensure_utf8_stdio()
    cfg = load_config(args.config)
    setup_logging(cfg.logging, debug=args.debug)
    if not cfg.auth.music_u:
        logger.error("未配置 MUSIC_U，请先运行 `python main.py login`。")
        return EXIT_AUTH_EXPIRED

    client = _build_client(cfg)
    try:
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

    print(json.dumps(raw, ensure_ascii=False, indent=2))
    return EXIT_OK


def _cmd_gui(args: argparse.Namespace) -> int:
    from .gui import launch_gui

    return launch_gui(
        config_path=args.config,
        debug=args.debug,
        auto_run=args.auto_run,
        auto_close=args.auto_close,
        startup_delay_sec=args.startup_delay,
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
            print(f"启动等待    : {st.delay_sec} 秒")
            print(f"启动命令    : {st.command}")
            return EXIT_OK
        if args.action == "enable":
            cfg_path = Path(args.config) if args.config else None
            st = enable_autostart(
                mode=args.mode,
                delay_sec=args.delay,
                auto_close=not args.no_auto_close,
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
    run_p.set_defaults(func=_cmd_run)

    login_p = subparsers.add_parser("login", parents=[common], help="登录获取并保存 Cookie（默认浏览器一键提取）")
    login_p.add_argument(
        "--mode",
        choices=("browser", "qr"),
        default="browser",
        help="登录方式：browser=打开临时浏览器自动提取 Cookie（推荐），qr=终端扫码登录",
    )
    login_p.add_argument("--save-qr", default=None, help="qr 模式下将二维码同时保存为 PNG 图片路径")
    login_p.add_argument("--timeout", type=int, default=180, help="等待登录超时秒数（默认 180）")
    login_p.set_defaults(func=_cmd_login)

    refresh_p = subparsers.add_parser("refresh", parents=[common], help="校验并刷新登录态 Cookie")
    refresh_p.set_defaults(func=_cmd_refresh)

    status_p = subparsers.add_parser("status", parents=[common], help="查看当前账号及今日任务状态")
    status_p.set_defaults(func=_cmd_status)

    stats_p = subparsers.add_parser("stats", parents=[common], help="查看本地周积分与评定统计报告")
    stats_p.add_argument("--week", default=None, help="指定 ISO 周，例如 2026-W52（默认本周）")
    stats_p.add_argument("--markdown", action="store_true", help="以 Markdown 格式输出（适合 Actions 摘要）")
    stats_p.set_defaults(func=_cmd_stats)

    inspect_p = subparsers.add_parser("inspect", parents=[common], help="打印每日任务原始 JSON 结构用于排障")
    inspect_p.set_defaults(func=_cmd_inspect)

    gui_p = subparsers.add_parser("gui", parents=[common], help="启动桌面图形化窗口界面")
    gui_p.add_argument("--auto-run", action="store_true", help="启动后自动开始评分任务")
    gui_p.add_argument("--auto-close", action="store_true", help="任务正常完成后自动关闭窗口")
    gui_p.add_argument("--startup-delay", type=int, default=0, help="自启后等待联网秒数（默认 0）")
    gui_p.set_defaults(func=_cmd_gui)

    auto_p = subparsers.add_parser("autostart", parents=[common], help="管理 Windows 开机自启动")
    auto_p.add_argument("action", choices=("status", "enable", "disable"), help="查看/开启/关闭开机自启动")
    auto_p.add_argument("--mode", choices=("gui", "silent"), default="gui", help="自启动模式：gui=开窗口完成后自动关闭，silent=纯后台静默")
    auto_p.add_argument("--delay", type=int, default=25, help="开机等待联网秒数（默认 25）")
    auto_p.add_argument("--no-auto-close", action="store_true", help="gui 模式下任务完成后不自动关闭窗口")
    auto_p.set_defaults(func=_cmd_autostart)

    sched_p = subparsers.add_parser("schedule", parents=[common], help="管理 Windows 本地每日定时任务")
    sched_p.add_argument("action", choices=("status", "enable", "disable"), help="查看/开启/关闭定时任务")
    sched_p.add_argument("--time", default="09:30", help="每日运行时间 HH:MM（默认 09:30）")
    sched_p.add_argument("--jitter", type=int, default=300, help="启动随机抖动上限秒数（默认 300）")
    sched_p.add_argument("--no-catch-up", action="store_true", help="关闭错过计划时间时的开机补跑")
    sched_p.set_defaults(func=_cmd_schedule)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))

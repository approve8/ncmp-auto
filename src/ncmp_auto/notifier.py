"""Privacy-safe notification dispatcher (Webhook + Windows desktop toast) with cooldown dedup."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import subprocess
import sys
import threading
import time
import urllib.parse
from typing import Any, Callable

import requests

from .config import AppConfig, NotifyConfig, get_active_account
from .privacy import redact_sensitive_text

logger = logging.getLogger("ncmp_auto.notifier")

_COOLDOWN_LOCK = threading.Lock()
_COOLDOWN_CACHE: dict[tuple[str, str], float] = {}

_EVENT_FLAG_MAP = {
    "auth_expired": "on_auth_expired",
    "risk_control": "on_risk_control",
    "needs_verify": "on_needs_verify",
    "partial_or_fail": "on_partial_or_fail",
    "success_summary": "on_success_summary",
}


def clear_notification_cooldowns() -> None:
    """Clear in-memory alert deduplication cache (used in tests)."""
    with _COOLDOWN_LOCK:
        _COOLDOWN_CACHE.clear()


def _dingtalk_sign(secret: str, timestamp_ms: int) -> str:
    string_to_sign = f"{timestamp_ms}\n{secret}".encode("utf-8")
    digest = hmac.new(secret.encode("utf-8"), string_to_sign, digestmod=hashlib.sha256).digest()
    return urllib.parse.quote_plus(base64.b64encode(digest).decode("utf-8"))


def _feishu_sign(secret: str, timestamp_sec: int) -> str:
    key = f"{timestamp_sec}\n{secret}".encode("utf-8")
    digest = hmac.new(key, b"", digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def build_webhook_payload(
    channel_type: str,
    title: str,
    body: str,
    *,
    webhook_url: str,
    secret: str = "",
    now_ts: float | None = None,
) -> tuple[str, dict[str, Any], dict[str, str]]:
    """Build `(target_url, json_payload, headers)` for supported webhook channels."""
    ch = (channel_type or "generic").strip().lower()
    url = (webhook_url or "").strip()
    sec = (secret or "").strip()
    headers = {"Content-Type": "application/json; charset=utf-8"}
    ts = time.time() if now_ts is None else float(now_ts)
    combined = f"{title}\n{body}" if body else title

    if ch == "feishu":
        payload: dict[str, Any] = {"msg_type": "text", "content": {"text": combined}}
        if sec:
            ts_sec = int(ts)
            payload["timestamp"] = str(ts_sec)
            payload["sign"] = _feishu_sign(sec, ts_sec)
        return url, payload, headers

    if ch == "dingtalk":
        target = url
        if sec and target:
            ts_ms = int(ts * 1000)
            sep = "&" if "?" in target else "?"
            target = f"{target}{sep}timestamp={ts_ms}&sign={_dingtalk_sign(sec, ts_ms)}"
        return target, {"msgtype": "text", "text": {"content": combined}}, headers

    if ch == "wecom":
        return url, {"msgtype": "text", "text": {"content": combined}}, headers

    if ch == "pushplus":
        target = url or "https://www.pushplus.plus/send"
        token = sec
        return (
            target,
            {"token": token, "title": title, "content": body or title, "template": "txt"},
            headers,
        )

    if ch == "serverchan":
        target = url or (f"https://sctapi.ftqq.com/{sec}.send" if sec else "")
        return target, {"title": title, "desp": body or title}, headers

    return url, {"title": title, "content": body, "text": combined}, headers


def send_windows_toast(title: str, body: str) -> bool:
    """Best-effort local Windows desktop balloon notification; never raises."""
    if sys.platform != "win32":
        return False
    safe_title = redact_sensitive_text(title).replace("'", "''")[:120]
    safe_body = redact_sensitive_text(body).replace("'", "''").replace("\n", " ")[:240]
    ps_script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$n = New-Object System.Windows.Forms.NotifyIcon; "
        "$n.Icon = [System.Drawing.SystemIcons]::Information; "
        "$n.Visible = $true; "
        f"$n.ShowBalloonTip(5000, '{safe_title}', '{safe_body}', [System.Windows.Forms.ToolTipIcon]::Info); "
        "Start-Sleep -Milliseconds 1200; "
        "$n.Dispose()"
    )
    try:
        subprocess.Popen(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return True
    except Exception as exc:
        logger.warning("Windows 本地通知发送失败（已降级忽略）: %s", redact_sensitive_text(str(exc)))
        return False


def _should_notify_event(cfg: NotifyConfig, event_kind: str) -> bool:
    flag = _EVENT_FLAG_MAP.get(event_kind)
    if flag is None:
        return True
    return bool(getattr(cfg, flag, False))


def _check_and_mark_cooldown(account_key: str, event_kind: str, cooldown_minutes: float) -> bool:
    if cooldown_minutes <= 0:
        return True
    now_mono = time.monotonic()
    key = (account_key or "default", event_kind)
    ttl = float(cooldown_minutes) * 60.0
    with _COOLDOWN_LOCK:
        last_sent = _COOLDOWN_CACHE.get(key)
        if last_sent is not None and (now_mono - last_sent) < ttl:
            return False
        _COOLDOWN_CACHE[key] = now_mono
        return True


def send_notification(
    notify_cfg: NotifyConfig,
    *,
    event_kind: str,
    title: str,
    body: str,
    account_key: str = "",
    dry_run: bool = False,
    is_test: bool = False,
    http_post: Callable[..., Any] | None = None,
    windows_notify_fn: Callable[[str, str], bool] | None = None,
) -> tuple[bool, str]:
    """Send a redacted notification safely. Never raises and never alters task exit codes."""
    if not is_test:
        if not notify_cfg.enabled:
            return False, "通知未启用"
        if dry_run:
            return False, "演练模式默认不发送正式通知"
        if not _should_notify_event(notify_cfg, event_kind):
            return False, f"事件 {event_kind} 未开启通知"
        if not _check_and_mark_cooldown(account_key, event_kind, float(notify_cfg.cooldown_minutes)):
            return False, f"处于告警冷却期内（{notify_cfg.cooldown_minutes:g} 分钟），已去重跳过"

    safe_title = redact_sensitive_text(str(title or "ncmp-auto 通知"))
    safe_body = redact_sensitive_text(str(body or ""))
    channel = (notify_cfg.channel_type or "generic").strip().lower()

    if channel == "windows":
        sender = windows_notify_fn or send_windows_toast
        try:
            ok = bool(sender(safe_title, safe_body))
            return ok, "已发送 Windows 桌面通知" if ok else "当前环境不支持或发送 Windows 通知失败"
        except Exception as exc:
            msg = redact_sensitive_text(str(exc))
            logger.warning("Windows 通知异常: %s", msg)
            return False, f"发送失败：{msg}"

    url, payload, headers = build_webhook_payload(
        channel,
        safe_title,
        safe_body,
        webhook_url=notify_cfg.webhook_url,
        secret=notify_cfg.secret,
    )
    if not url:
        return False, f"渠道 {channel} 未配置有效的 Webhook 地址或 Token"

    post_fn = http_post or requests.post
    timeout = max(1, int(notify_cfg.timeout_sec or 10))
    try:
        resp = post_fn(url, json=payload, headers=headers, timeout=timeout)
        status = int(getattr(resp, "status_code", 200))
        if 200 <= status < 300:
            return True, f"通知已发送（{channel}, HTTP {status}）"
        msg = f"通知接口返回 HTTP {status}"
        logger.warning(msg)
        return False, msg
    except Exception as exc:
        msg = redact_sensitive_text(str(exc))
        logger.warning("通知发送失败（已忽略，不影响主流程）: %s", msg)
        return False, f"发送失败：{msg}"


def _classify_run_event(summary: Any) -> tuple[str | None, str]:
    from .execution.models import (
        EXIT_AUTH_EXPIRED,
        EXIT_RISK_CONTROL,
        OUTCOME_CANCELLED,
        OUTCOME_FAILED,
        OUTCOME_NEEDS_VERIFY,
        OUTCOME_PARTIAL_SUCCESS,
        OUTCOME_PROTECTED_STOP,
        OUTCOME_SKIPPED,
    )

    if getattr(summary, "cancelled", False) or getattr(summary, "outcome", "") == OUTCOME_CANCELLED:
        return None, ""
    if getattr(summary, "skipped_by_plan", False) or getattr(summary, "outcome", "") == OUTCOME_SKIPPED:
        return None, ""
    if getattr(summary, "needs_manual_verify", False) or getattr(summary, "outcome", "") == OUTCOME_NEEDS_VERIFY:
        return "needs_verify", "【结果待核对】ncmp-auto 已停止后续提交"
    exit_code = int(getattr(summary, "exit_code", 0))
    if exit_code == EXIT_AUTH_EXPIRED:
        return "auth_expired", "【登录态失效】ncmp-auto 需要重新提取 Cookie"
    if exit_code == EXIT_RISK_CONTROL:
        return "risk_control", "【风控拦截】ncmp-auto 已开启冷却保护"
    outcome = getattr(summary, "outcome", "")
    if outcome in {OUTCOME_PARTIAL_SUCCESS, OUTCOME_PROTECTED_STOP, OUTCOME_FAILED} or exit_code != 0:
        return "partial_or_fail", "【执行异常】ncmp-auto 部分成功或中止"
    return "success_summary", "【任务完成】ncmp-auto 评定已完成"


def notify_run_summary(
    config: AppConfig,
    summary: Any,
    *,
    account_key: str = "",
) -> tuple[bool, str]:
    """Send an alert/summary after a single-account task finishes (safe no-op if disabled)."""
    try:
        event_kind, title = _classify_run_event(summary)
        if not event_kind:
            return False, "无需通知"
        acc = get_active_account(config)
        acc_label = account_key or (acc.id if acc else (summary.account.user_id if getattr(summary, "account", None) else "default"))
        acc_name = acc.name if acc else (summary.account.nickname if getattr(summary, "account", None) else "默认账号")
        msg = str(getattr(summary, "message", "") or "").strip()
        body = f"账号：{acc_name}\n结果：{msg}"
        return send_notification(
            config.notify,
            event_kind=event_kind,
            title=title,
            body=body,
            account_key=acc_label,
            dry_run=bool(getattr(summary, "dry_run", False)),
        )
    except Exception as exc:
        logger.warning("构建任务通知失败: %s", redact_sensitive_text(str(exc)))
        return False, str(exc)


def notify_batch_summary(config: AppConfig, batch: Any) -> tuple[bool, str]:
    """Send an alert/summary after a multi-account batch run finishes."""
    try:
        event_kind, title = _classify_run_event(batch)
        if not event_kind:
            return False, "无需通知"
        summaries = getattr(batch, "summaries", None) or []
        is_dry = bool(summaries) and all(bool(getattr(s, "dry_run", False)) for s in summaries)
        body = str(getattr(batch, "message", "") or "").strip()
        return send_notification(
            config.notify,
            event_kind=event_kind,
            title=f"{title}（多账号）",
            body=body,
            account_key="__batch__",
            dry_run=is_dry,
        )
    except Exception as exc:
        logger.warning("构建多账号通知失败: %s", redact_sensitive_text(str(exc)))
        return False, str(exc)

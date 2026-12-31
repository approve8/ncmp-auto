"""NetEase Cloud Music & Music Partner HTTP client built on `weapi`."""

from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import requests
from requests.adapters import HTTPAdapter

from .api_models import (
    AUTH_EXPIRED_CODES,
    RISK_CONTROL_CODES,
    AccountInfo,
    ApiRequestError,
    AuthExpiredError,
    DailyTaskInfo,
    EvaluateReceipt,
    NcmError,
    PartnerHomeInfo,
    PartnerWork,
    QrStatus,
    RiskControlError,
    StatusSnapshot,
    WriteOutcomeUncertainError,
)
from .api_parsers import (
    OfflineMockPartnerClient,
    _extract_cookies_from_headers,
    _extract_weekly_score,
    _extract_work_dimensions,
    _parse_work_item,
    parse_daily_task,
    parse_extra_works,
)
from .config import ApiConfig, parse_raw_cookie
from .crypto import weapi_encrypt
from .privacy import redact_sensitive_text, sanitize_payload

logger = logging.getLogger("ncmp_auto.api")

__all__ = [
    "AUTH_EXPIRED_CODES",
    "RISK_CONTROL_CODES",
    "AccountInfo",
    "ApiRequestError",
    "AuthExpiredError",
    "DailyTaskInfo",
    "EvaluateReceipt",
    "NcmError",
    "NeteasePartnerClient",
    "OfflineMockPartnerClient",
    "PartnerHomeInfo",
    "PartnerWork",
    "QrStatus",
    "RiskControlError",
    "StatusSnapshot",
    "WriteOutcomeUncertainError",
    "fetch_status_snapshot",
    "parse_daily_task",
    "parse_extra_works",
    "sanitize_inspect_payload",
]


def sanitize_inspect_payload(payload: Any) -> Any:
    """Recursively mask sensitive fields in raw API payloads before displaying or exporting."""
    return sanitize_payload(payload)


def _classify_json_response(
    resp: requests.Response,
    *,
    check_auth: bool = True,
    allow_405_resource: bool = False,
    is_write: bool = False,
    write_meta: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Shared JSON decoding + auth/risk classification for both weapi POST and api GET."""
    meta = write_meta or {}
    try:
        data = resp.json()
    except ValueError as exc:
        snippet = redact_sensitive_text(resp.text[:200])
        if is_write:
            raise WriteOutcomeUncertainError(
                f"写请求返回非 JSON 响应 (HTTP {resp.status_code})，结果待核对: {snippet}",
                task_id=meta.get("task_id", ""),
                work_id=meta.get("work_id", ""),
                stage=meta.get("stage", "write"),
            ) from exc
        raise ApiRequestError(
            f"接口返回非 JSON 数据 (HTTP {resp.status_code}): {snippet}"
        ) from exc

    if not isinstance(data, dict):
        raise ApiRequestError(f"接口返回非对象 JSON: {type(data).__name__}")

    code = data.get("code")
    msg = str(data.get("message") or data.get("msg") or "")
    if check_auth and code in AUTH_EXPIRED_CODES:
        raise AuthExpiredError(
            f"登录态已失效 (code={code}): {msg or '需要重新登录'}",
            code=code,
            payload=data,
        )
    if code in RISK_CONTROL_CODES:
        if allow_405_resource and code == 405 and "资源状态异常" in msg:
            return data
        raise RiskControlError(
            f"触发网易云风控/验证拦截 (code={code}): {msg or '请手动在浏览器验证并更新 Cookie'}",
            code=code,
            payload=data,
        )
    return data


class NeteasePartnerClient:
    """HTTP client for NetEase Cloud Music authentication and Music Partner APIs."""

    def __init__(
        self,
        api_config: ApiConfig,
        music_u: str = "",
        csrf: str = "",
        session: requests.Session | None = None,
        stop_event: threading.Event | None = None,
    ) -> None:
        self.api_config = api_config
        self.music_u = music_u.strip()
        self.csrf = csrf.strip()
        self.stop_event = stop_event
        self._owns_session = session is None
        self._session_lock = threading.Lock()
        self._thread_local = threading.local()
        self._owned_sessions: list[requests.Session] = []
        if self._owns_session:
            self.session = self._new_owned_session()
            self._primary_session: requests.Session | None = self.session
            self._thread_local.session = self.session
        else:
            self._primary_session = None
            self.session = self._configure_session(session)

    def _configure_session(self, sess: requests.Session) -> requests.Session:
        sess.headers.update(
            {
                "User-Agent": self.api_config.user_agent,
                "Referer": "https://music.163.com/",
                "Origin": "https://music.163.com",
                "Accept": "*/*",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                "Content-Type": "application/x-www-form-urlencoded",
            }
        )
        if self.music_u:
            sess.cookies.set("MUSIC_U", self.music_u, domain=".music.163.com")
        if self.csrf:
            sess.cookies.set("__csrf", self.csrf, domain=".music.163.com")
        return sess

    def _new_owned_session(self) -> requests.Session:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=4, pool_maxsize=4)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        self._configure_session(sess)
        with self._session_lock:
            self._owned_sessions.append(sess)
        return sess

    def _get_session(self) -> requests.Session:
        if not self._owns_session or self.session is not self._primary_session:
            return self.session
        sess = getattr(self._thread_local, "session", None)
        if sess is None:
            sess = self._new_owned_session()
            self._thread_local.session = sess
        return sess

    def close(self) -> None:
        if not self._owns_session:
            return
        with self._session_lock:
            sessions = list(self._owned_sessions)
            self._owned_sessions.clear()
        self._thread_local.__dict__.clear()
        for sess in sessions:
            try:
                sess.close()
            except Exception:
                pass

    def __enter__(self) -> "NeteasePartnerClient":
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.close()

    def set_cookies(self, music_u: str, csrf: str) -> None:
        self.music_u = music_u.strip()
        self.csrf = csrf.strip()
        if self._owns_session:
            with self._session_lock:
                targets = list(self._owned_sessions)
            if self.session is not self._primary_session and self.session not in targets:
                targets.append(self.session)
        else:
            targets = [self.session]
        for sess in targets:
            if self.music_u:
                sess.cookies.set("MUSIC_U", self.music_u, domain=".music.163.com")
            if self.csrf:
                sess.cookies.set("__csrf", self.csrf, domain=".music.163.com")

    def _current_cookie_pair(self, fallback_headers: Any = None) -> tuple[str, str]:
        sess = self._get_session()
        music_u = sess.cookies.get("MUSIC_U") or ""
        csrf = sess.cookies.get("__csrf") or ""
        if (not music_u or not csrf) and fallback_headers is not None:
            hdr_u, hdr_csrf = _extract_cookies_from_headers(fallback_headers)
            music_u = music_u or hdr_u
            csrf = csrf or hdr_csrf
        return music_u or self.music_u, csrf or self.csrf

    def _sleep_backoff(self, seconds: float) -> None:
        if self.stop_event is not None:
            self.stop_event.wait(seconds)
        else:
            time.sleep(seconds)

    def _execute_request(
        self,
        method: str,
        url: str,
        *,
        data: dict[str, Any] | None = None,
        retries: int | None = None,
        check_auth: bool = True,
        allow_405_resource: bool = False,
        extra_headers: dict[str, str] | None = None,
        is_write: bool = False,
        write_meta: dict[str, str] | None = None,
    ) -> tuple[dict[str, Any], requests.Response]:
        """Shared retry/backoff/error-handling transport for read and write endpoints."""
        max_retries = 0 if is_write else (self.api_config.retries if retries is None else retries)
        last_error: Exception | None = None
        meta = write_meta or {}
        label = "GET" if method == "GET" else "请求"

        sess = self._get_session()
        for attempt in range(max_retries + 1):
            try:
                if method == "GET":
                    resp = sess.get(url, headers=extra_headers, timeout=self.api_config.timeout_sec)
                else:
                    resp = sess.post(url, data=data, headers=extra_headers, timeout=self.api_config.timeout_sec)
            except requests.RequestException as exc:
                last_error = exc
                safe_err = redact_sensitive_text(str(exc))
                if is_write:
                    raise WriteOutcomeUncertainError(
                        f"写请求结果未知（已禁止自动重试，请人工核对）: {safe_err}",
                        task_id=meta.get("task_id", ""),
                        work_id=meta.get("work_id", ""),
                        stage=meta.get("stage", "write"),
                    ) from exc
                logger.warning("%s网络异常 (%s/%s): %s", label, attempt + 1, max_retries + 1, safe_err)
                if attempt < max_retries:
                    self._sleep_backoff(min(2.0 * (attempt + 1), 5.0))
                    continue
                raise ApiRequestError(f"网络请求失败: {safe_err}") from exc

            if resp.status_code >= 500:
                if is_write:
                    raise WriteOutcomeUncertainError(
                        f"写请求返回服务端 HTTP {resp.status_code}（结果待核对，已禁止自动重试）",
                        task_id=meta.get("task_id", ""),
                        work_id=meta.get("work_id", ""),
                        stage=meta.get("stage", "write"),
                    )
                last_error = ApiRequestError(f"服务端 HTTP {resp.status_code}")
                logger.warning("服务端错误 HTTP %s (%s/%s)", resp.status_code, attempt + 1, max_retries + 1)
                if attempt < max_retries:
                    self._sleep_backoff(min(2.0 * (attempt + 1), 5.0))
                    continue
                raise ApiRequestError(f"服务端错误 HTTP {resp.status_code}")

            parsed = _classify_json_response(
                resp,
                check_auth=check_auth,
                allow_405_resource=allow_405_resource,
                is_write=is_write,
                write_meta=meta,
            )
            return parsed, resp

        raise ApiRequestError(f"请求重试耗尽: {last_error}")

    def _weapi_post(
        self,
        url: str,
        payload: dict[str, Any],
        retries: int | None = None,
        check_auth: bool = True,
        extra_headers: dict[str, str] | None = None,
        is_write: bool = False,
        write_meta: dict[str, str] | None = None,
    ) -> tuple[dict[str, Any], requests.Response]:
        body_payload = dict(payload)
        csrf_token = self.csrf
        body_payload.setdefault("csrf_token", csrf_token)

        request_url = url
        if csrf_token and "csrf_token=" not in url:
            sep = "&" if "?" in url else "?"
            request_url = f"{url}{sep}csrf_token={csrf_token}"

        form_data = weapi_encrypt(body_payload)
        return self._execute_request(
            "POST",
            request_url,
            data=form_data,
            retries=retries,
            check_auth=check_auth,
            allow_405_resource=True,
            extra_headers=extra_headers,
            is_write=is_write,
            write_meta=write_meta,
        )

    def _api_get(
        self,
        url: str,
        retries: int | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        data, _ = self._execute_request(
            "GET",
            url,
            retries=retries,
            check_auth=True,
            allow_405_resource=False,
            extra_headers=extra_headers,
        )
        return data

    def get_account_info(self) -> AccountInfo:
        data, _ = self._weapi_post(self.api_config.account_url, {})
        profile = data.get("profile")
        if not isinstance(profile, dict) or not profile.get("userId"):
            raise AuthExpiredError(
                "未获取到有效用户信息，Cookie 可能已过期或未登录",
                code=data.get("code"),
                payload=data,
            )
        return AccountInfo(
            user_id=str(profile.get("userId")),
            nickname=str(profile.get("nickname") or f"user_{profile.get('userId')}"),
            raw=data,
        )

    def refresh_token(self) -> tuple[str, str]:
        data, resp = self._weapi_post(
            self.api_config.refresh_url,
            {},
            is_write=True,
            write_meta={"stage": "refresh_token"},
        )
        code = data.get("code")
        if code == 400:
            logger.info("当前网页端 Cookie 不支持 token/refresh 续期接口 (code=400)，继续使用现有有效凭证")
        elif code not in (200, None):
            logger.warning("刷新登录态返回非 200: code=%s, msg=%s", code, data.get("message") or data.get("msg"))
        new_u, new_csrf = self._current_cookie_pair(resp.headers)
        if (new_u and new_u != self.music_u) or (new_csrf and new_csrf != self.csrf):
            self.set_cookies(new_u or self.music_u, new_csrf or self.csrf)
        return self.music_u, self.csrf

    def create_qr_key(self) -> str:
        data, _ = self._weapi_post(self.api_config.qr_key_url, {"type": 3}, check_auth=False)
        unikey = str(data.get("unikey") or "")
        if not unikey:
            raise ApiRequestError(f"获取登录二维码 key 失败: {data}", code=data.get("code"), payload=data)
        return unikey

    def poll_qr_status(self, unikey: str) -> QrStatus:
        data, resp = self._weapi_post(
            self.api_config.qr_check_url,
            {"key": unikey, "type": 3, "noCheckToken": True},
            check_auth=False,
        )
        code = int(data.get("code") or -1)
        message = str(data.get("message") or data.get("msg") or "")
        music_u = ""
        csrf = ""
        if code == 803:
            music_u, csrf = self._current_cookie_pair(resp.headers)
            if not music_u and isinstance(data.get("cookie"), str):
                parsed_u, parsed_csrf = parse_raw_cookie(data["cookie"])
                music_u = music_u or parsed_u
                csrf = csrf or parsed_csrf
            if music_u or csrf:
                self.set_cookies(music_u, csrf)
        return QrStatus(code=code, message=message, music_u=music_u, csrf=csrf, raw=data)

    def get_daily_task_raw(self) -> dict[str, Any]:
        headers = {"Referer": "https://mp.music.163.com/"}
        data, _ = self._weapi_post(self.api_config.daily_task_url, {}, extra_headers=headers)
        code = data.get("code")
        if code not in (200, None):
            msg = str(data.get("message") or data.get("msg") or "")
            raise ApiRequestError(f"获取每日合伙人任务失败 (code={code}): {msg}", code=code, payload=data)
        return data

    def get_daily_task(self) -> DailyTaskInfo:
        return parse_daily_task(self.get_daily_task_raw())

    def get_extra_works_raw(self) -> dict[str, Any]:
        headers = {"Referer": "https://mp.music.163.com/"}
        url = self.api_config.extra_task_url
        if "/weapi/" in url:
            data, _ = self._weapi_post(url, {}, extra_headers=headers)
        else:
            data = self._api_get(url, extra_headers=headers)
        code = data.get("code")
        if code not in (200, None):
            msg = str(data.get("message") or data.get("msg") or "")
            raise ApiRequestError(f"获取额外评定列表失败 (code={code}): {msg}", code=code, payload=data)
        return data

    def get_extra_works(self, default_task_id: str = "") -> list[PartnerWork]:
        return parse_extra_works(self.get_extra_works_raw(), default_task_id=default_task_id)

    def get_partner_home_raw(self) -> dict[str, Any]:
        headers = {"Referer": "https://mp.music.163.com/"}
        data, _ = self._weapi_post(self.api_config.partner_home_url, {}, extra_headers=headers)
        code = data.get("code")
        if code not in (200, None):
            msg = str(data.get("message") or data.get("msg") or "")
            raise ApiRequestError(f"获取合伙人周期主页失败 (code={code}): {msg}", code=code, payload=data)
        return data

    def get_partner_home_info(self) -> PartnerHomeInfo | None:
        try:
            data = self.get_partner_home_raw()
        except (AuthExpiredError, RiskControlError):
            raise
        except ApiRequestError as exc:
            logger.debug("获取合伙人周期信息失败（非致命）: %s", exc)
            return None
        home = data.get("data")
        if not isinstance(home, dict):
            return None

        raw_period = home.get("period")
        period = raw_period if type(raw_period) is int and raw_period >= 1 else None
        raw_week = home.get("week")
        week = raw_week if type(raw_week) is int and 1 <= raw_week <= 4 else None

        weekly_score: float | None = None
        period_score: float | None = None
        integral = home.get("integral")
        if isinstance(integral, dict):
            points = integral.get("currentWeekIntegral")
            if isinstance(points, (int, float)) and not isinstance(points, bool):
                weekly_score = float(points)
            for key in ("currentPeriodIntegral", "periodIntegral", "totalIntegral"):
                p_val = integral.get(key)
                if isinstance(p_val, (int, float)) and not isinstance(p_val, bool):
                    period_score = float(p_val)
                    break

        return PartnerHomeInfo(
            period=period,
            week=week,
            weekly_score=weekly_score,
            period_score=period_score,
            raw=data,
        )

    def get_partner_weekly_score(self) -> float | None:
        info = self.get_partner_home_info()
        return info.weekly_score if info is not None else None

    def report_play_end(self, work_id: str, resource_id: str) -> bool:
        headers = {"Referer": "https://mp.music.163.com/"}
        payload = {
            "workId": work_id,
            "resourceId": resource_id,
            "bizResourceId": "",
            "interactType": "PLAY_END",
        }
        data, _ = self._weapi_post(
            self.api_config.interact_report_url,
            payload,
            extra_headers=headers,
            is_write=True,
            write_meta={"work_id": str(work_id), "stage": "play_end"},
        )
        return str(data.get("code")) == "200"

    def evaluate_work(
        self,
        task_id: str,
        work_id: str,
        score: int,
        tags: list[str] | None = None,
        custom_tags: list[str] | None = None,
        comment: str = "",
        sync_yun_circle: bool = False,
        is_extra: bool = False,
        dimension_scores: list[dict[str, Any]] | None = None,
    ) -> EvaluateReceipt:
        score_str = str(int(score))
        if tags:
            tag_value = tags[0] if len(tags) == 1 and "-A-" in tags[0] else json.dumps(tags, ensure_ascii=False)
        else:
            tag_value = f"{score_str}-A-1"
        custom_tag_value = json.dumps(custom_tags, ensure_ascii=False) if custom_tags else "%5B%5D"

        payload: dict[str, Any] = {
            "taskId": str(task_id),
            "workId": str(work_id),
            "score": score_str,
            "tags": tag_value,
            "customTags": custom_tag_value,
            "comment": comment or "",
            "syncYunCircle": "true" if sync_yun_circle else "false",
        }
        if is_extra:
            payload["extraResource"] = "true"

        has_server_dims = bool(
            dimension_scores
            and all(isinstance(d, dict) and d.get("from_server") == "true" and d.get("id") for d in dimension_scores)
        )
        if has_server_dims and dimension_scores is not None:
            payload["dimensionScores"] = json.dumps(
                [{"dimensionId": d["id"], "score": int(d["score"])} for d in dimension_scores],
                ensure_ascii=False,
            )

        headers = {"Referer": "https://mp.music.163.com/"}
        write_meta = {"task_id": str(task_id), "work_id": str(work_id), "stage": "evaluate"}
        data, _ = self._weapi_post(
            self.api_config.evaluate_url,
            payload,
            extra_headers=headers,
            is_write=True,
            write_meta=write_meta,
        )
        code = int(data.get("code") if data.get("code") is not None else -1)
        if code == 400 and "dimensionScores" in payload:
            logger.warning("提交 dimensionScores 返回 400，回退标准评分字段重试一次 (workId=%s)", work_id)
            fallback_payload = dict(payload)
            fallback_payload.pop("dimensionScores", None)
            data, _ = self._weapi_post(
                self.api_config.evaluate_url,
                fallback_payload,
                extra_headers=headers,
                is_write=True,
                write_meta=write_meta,
            )
            code = int(data.get("code") if data.get("code") is not None else -1)
        message = str(data.get("message") or data.get("msg") or "")

        if code == 405 and "资源状态异常" in message:
            return EvaluateReceipt(
                code=code,
                message=message,
                success=False,
                skipped_abnormal=True,
                raw=data,
            )

        cur_score: int | None = None
        today_ext: int | None = None
        accepted = code == 200
        if code == 200 and isinstance(data.get("data"), dict):
            result = data["data"]
            if type(result.get("evaluateRes")) is bool:
                accepted = result["evaluateRes"]
            cs = result.get("curScore")
            if type(cs) is int and cs >= 0:
                cur_score = cs
            te = result.get("todayExtendEvaNum")
            if type(te) is int and te >= 0:
                today_ext = te

        return EvaluateReceipt(
            code=code,
            message=message,
            success=accepted,
            cur_score=cur_score,
            today_extend_eva_num=today_ext,
            raw=data,
        )


def fetch_status_snapshot(client: NeteasePartnerClient) -> StatusSnapshot:
    """Concurrently fetch account profile, daily task, partner home info, and extra works."""
    with ThreadPoolExecutor(max_workers=4) as pool:
        fut_account = pool.submit(client.get_account_info)
        fut_task = pool.submit(client.get_daily_task)
        fut_home = pool.submit(client.get_partner_home_info)
        fut_extra = pool.submit(client.get_extra_works)

        account = fut_account.result()
        task = fut_task.result()

        home_info: PartnerHomeInfo | None = None
        try:
            res_home = fut_home.result()
            if isinstance(res_home, PartnerHomeInfo):
                home_info = res_home
        except Exception:
            home_info = None

        extra_count = len(task.extra_works)
        try:
            res_extra = fut_extra.result()
            if isinstance(res_extra, list):
                extra_count = sum(1 for w in res_extra if not w.completed)
        except Exception:
            pass

    weekly_score = task.weekly_score
    period_score: float | None = None
    period_anchor: tuple[int, int] | None = None
    if home_info is not None:
        if home_info.weekly_score is not None:
            weekly_score = home_info.weekly_score
        if home_info.period_score is not None:
            period_score = home_info.period_score
        if home_info.period and home_info.week:
            period_anchor = (home_info.period, home_info.week)

    return StatusSnapshot(
        account=account,
        task=task,
        home_info=home_info,
        weekly_score=weekly_score,
        period_score=period_score,
        period_anchor=period_anchor,
        extra_count=extra_count,
    )

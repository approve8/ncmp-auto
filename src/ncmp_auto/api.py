"""NetEase Cloud Music & Music Partner API client built on `weapi`."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from typing import Any

import requests

from .config import ApiConfig
from .crypto import weapi_encrypt

logger = logging.getLogger("ncmp_auto.api")

RISK_CONTROL_CODES = {8821, 460, 405, -462}
AUTH_EXPIRED_CODES = {301}


class NcmError(RuntimeError):
    """Base error for NetEase Cloud Music client failures."""

    def __init__(self, message: str, code: int | None = None, payload: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.payload = payload or {}


class AuthExpiredError(NcmError):
    """Raised when login credentials are missing or expired (e.g. code 301)."""


class RiskControlError(NcmError):
    """Raised when NetEase triggers anti-bot / behavior captcha verification (e.g. code 8821)."""


class ApiRequestError(NcmError):
    """Raised on network errors, malformed responses, or unexpected API errors."""


@dataclass
class AccountInfo:
    user_id: str
    nickname: str
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class PartnerWork:
    task_id: str
    work_id: str
    song_name: str = ""
    artist_name: str = ""
    resource_id: str = ""
    completed: bool = False
    is_extra: bool = False
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class DailyTaskInfo:
    task_id: str
    status: str = ""
    completed: bool = False
    weekly_score: float | None = None
    count: int = 0
    completed_count: int = 0
    platform_extra_limit: int | None = None
    works: list[PartnerWork] = field(default_factory=list)
    extra_works: list[PartnerWork] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class EvaluateReceipt:
    code: int
    message: str
    success: bool
    cur_score: int | None = None
    today_extend_eva_num: int | None = None
    skipped_abnormal: bool = False
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class QrStatus:
    code: int
    message: str
    music_u: str = ""
    csrf: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


def _extract_cookies_from_headers(headers: Any) -> tuple[str, str]:
    """Fallback parser extracting MUSIC_U and __csrf from raw Set-Cookie headers."""
    music_u = ""
    csrf = ""
    if not headers:
        return music_u, csrf

    raw_values: list[str] = []
    if hasattr(headers, "get_all"):
        raw_values = headers.get_all("Set-Cookie") or []
    else:
        single = headers.get("Set-Cookie") or headers.get("set-cookie")
        if single:
            raw_values = [single]

    for header_val in raw_values:
        cookie = SimpleCookie()
        try:
            cookie.load(header_val)
        except Exception:
            continue
        if "MUSIC_U" in cookie and cookie["MUSIC_U"].value:
            music_u = cookie["MUSIC_U"].value
        if "__csrf" in cookie and cookie["__csrf"].value:
            csrf = cookie["__csrf"].value
    return music_u, csrf


def _parse_work_item(item: dict[str, Any], default_task_id: str, is_extra: bool = False) -> PartnerWork | None:
    """Parse either nested (`item['work']`) or flat partner work entries defensively."""
    if not isinstance(item, dict):
        return None

    nested = item.get("work") if isinstance(item.get("work"), dict) else {}
    task_id = str(item.get("taskId") or nested.get("taskId") or default_task_id or "")
    work_id = str(
        item.get("workId")
        or nested.get("id")
        or nested.get("workId")
        or item.get("id")
        or ""
    )
    if not work_id:
        return None

    song_name = str(
        nested.get("name")
        or item.get("songName")
        or item.get("name")
        or (nested.get("resourceName") or "")
        or (item.get("resourceName") or "")
        or ""
    )

    artist_name = ""
    artists = (
        nested.get("authorName")
        or item.get("authorName")
        or nested.get("artists")
        or item.get("artists")
        or nested.get("artistName")
        or item.get("artistName")
    )
    if isinstance(artists, str):
        artist_name = artists
    elif isinstance(artists, list):
        names: list[str] = []
        for entry in artists:
            if isinstance(entry, dict) and entry.get("name"):
                names.append(str(entry["name"]))
            elif isinstance(entry, str) and entry:
                names.append(entry)
        artist_name = " / ".join(names)

    resource_id = str(nested.get("resourceId") or item.get("resourceId") or "")

    completed_flag = item.get("completed")
    if completed_flag is None:
        status_val = item.get("status")
        if isinstance(status_val, str):
            completed_flag = status_val.strip().upper() in {"COMPLETED", "DONE", "FINISHED", "EVALUATED"}
        elif isinstance(status_val, int):
            completed_flag = status_val in {2, 3}
        else:
            completed_flag = bool(item.get("evaluated") or item.get("finished"))

    return PartnerWork(
        task_id=task_id,
        work_id=work_id,
        song_name=song_name,
        artist_name=artist_name,
        resource_id=resource_id,
        completed=bool(completed_flag),
        is_extra=is_extra or bool(item.get("isExtra") or item.get("extra")),
        raw=item,
    )


def _extract_weekly_score(data: dict[str, Any]) -> float | None:
    """Best-effort extraction of weekly score from varying daily/task payloads."""
    candidate_keys = (
        "weeklyScore",
        "weekScore",
        "totalScore",
        "score",
        "currentScore",
        "evaluateScore",
    )
    for key in candidate_keys:
        val = data.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return float(val)
    week_info = data.get("weekInfo") or data.get("weeklyInfo") or data.get("scoreInfo")
    if isinstance(week_info, dict):
        for key in candidate_keys:
            val = week_info.get(key)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                return float(val)
    return None


def parse_daily_task(raw: dict[str, Any]) -> DailyTaskInfo:
    """Defensively parse `music/partner/daily/task/get` response across schema variants."""
    data = raw.get("data") if isinstance(raw.get("data"), dict) else raw
    if not isinstance(data, dict):
        data = {}

    task_id = str(data.get("taskId") or data.get("id") or "")
    status = str(data.get("status") or data.get("taskStatus") or "")

    works: list[PartnerWork] = []
    extra_works: list[PartnerWork] = []

    raw_works = data.get("works") or data.get("workList") or data.get("tasks") or []
    if isinstance(raw_works, list):
        for item in raw_works:
            parsed = _parse_work_item(item, default_task_id=task_id, is_extra=False)
            if parsed is not None:
                if parsed.is_extra:
                    extra_works.append(parsed)
                else:
                    works.append(parsed)

    raw_extra = data.get("extraWorks") or data.get("extraWorkList") or data.get("extraTasks") or []
    if isinstance(raw_extra, list):
        for item in raw_extra:
            parsed = _parse_work_item(item, default_task_id=task_id, is_extra=True)
            if parsed is not None:
                extra_works.append(parsed)

    raw_count = data.get("count")
    count = raw_count if isinstance(raw_count, int) and not isinstance(raw_count, bool) else len(works)
    raw_done = data.get("completedCount")
    completed_count = (
        raw_done
        if isinstance(raw_done, int) and not isinstance(raw_done, bool)
        else sum(1 for w in works if w.completed)
    )

    platform_extra_limit: int | None = None
    limits = data.get("dailyTaskScoreLimit")
    if isinstance(limits, dict):
        per_extra = limits.get("dailyExtendEvaluateScore")
        max_extra_score = limits.get("dailyMaxExtendEvaluateScore")
        if (
            isinstance(per_extra, int)
            and not isinstance(per_extra, bool)
            and per_extra > 0
            and isinstance(max_extra_score, int)
            and not isinstance(max_extra_score, bool)
            and max_extra_score >= 0
        ):
            platform_extra_limit = max_extra_score // per_extra

    completed_val = data.get("completed")
    if completed_val is None:
        if status:
            completed_val = status.strip().upper() in {"COMPLETED", "DONE", "FINISHED"}
        elif count > 0 and isinstance(raw_done, int) and not isinstance(raw_done, bool):
            completed_val = completed_count >= count
        elif works:
            completed_val = all(w.completed for w in works)
        else:
            completed_val = False

    return DailyTaskInfo(
        task_id=task_id,
        status=status,
        completed=bool(completed_val),
        weekly_score=_extract_weekly_score(data),
        count=count,
        completed_count=completed_count,
        platform_extra_limit=platform_extra_limit,
        works=works,
        extra_works=extra_works,
        raw=raw,
    )


def parse_extra_works(raw: dict[str, Any], default_task_id: str = "") -> list[PartnerWork]:
    """Parse `/api/music/partner/extra/wait/evaluate/work/list` response into PartnerWork list."""
    data = raw.get("data")
    rows: list[Any] = []
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        for key in ("works", "extraWorks", "workList", "list"):
            candidate = data.get(key)
            if isinstance(candidate, list):
                rows = candidate
                break

    works: list[PartnerWork] = []
    for item in rows:
        parsed = _parse_work_item(item, default_task_id=default_task_id, is_extra=True)
        if parsed is not None:
            works.append(parsed)
    return works


class NeteasePartnerClient:
    """HTTP client for NetEase Cloud Music authentication and Music Partner APIs."""

    def __init__(
        self,
        api_config: ApiConfig,
        music_u: str = "",
        csrf: str = "",
        session: requests.Session | None = None,
    ) -> None:
        self.api_config = api_config
        self.music_u = music_u.strip()
        self.csrf = csrf.strip()
        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "User-Agent": api_config.user_agent,
                "Referer": "https://music.163.com/",
                "Origin": "https://music.163.com",
                "Accept": "*/*",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                "Content-Type": "application/x-www-form-urlencoded",
            }
        )
        self.set_cookies(self.music_u, self.csrf)

    def set_cookies(self, music_u: str, csrf: str) -> None:
        """Update session cookies for `.music.163.com`."""
        self.music_u = music_u.strip()
        self.csrf = csrf.strip()
        if self.music_u:
            self.session.cookies.set("MUSIC_U", self.music_u, domain=".music.163.com")
        if self.csrf:
            self.session.cookies.set("__csrf", self.csrf, domain=".music.163.com")

    def _current_cookie_pair(self, fallback_headers: Any = None) -> tuple[str, str]:
        music_u = self.session.cookies.get("MUSIC_U") or ""
        csrf = self.session.cookies.get("__csrf") or ""
        if (not music_u or not csrf) and fallback_headers is not None:
            hdr_u, hdr_csrf = _extract_cookies_from_headers(fallback_headers)
            music_u = music_u or hdr_u
            csrf = csrf or hdr_csrf
        return music_u or self.music_u, csrf or self.csrf

    def _weapi_post(
        self,
        url: str,
        payload: dict[str, Any],
        retries: int | None = None,
        check_auth: bool = True,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[dict[str, Any], requests.Response]:
        """Encrypt and POST a `weapi` payload with retries and status-code classification."""
        max_retries = self.api_config.retries if retries is None else retries
        body_payload = dict(payload)
        csrf_token = self.csrf
        body_payload.setdefault("csrf_token", csrf_token)

        request_url = url
        if csrf_token and "csrf_token=" not in url:
            sep = "&" if "?" in url else "?"
            request_url = f"{url}{sep}csrf_token={csrf_token}"

        form_data = weapi_encrypt(body_payload)
        last_error: Exception | None = None

        for attempt in range(max_retries + 1):
            try:
                resp = self.session.post(
                    request_url,
                    data=form_data,
                    headers=extra_headers,
                    timeout=self.api_config.timeout_sec,
                )
            except requests.RequestException as exc:
                last_error = exc
                logger.warning("请求网络异常 (%s/%s): %s", attempt + 1, max_retries + 1, exc)
                if attempt < max_retries:
                    time.sleep(min(2.0 * (attempt + 1), 5.0))
                    continue
                raise ApiRequestError(f"网络请求失败: {exc}") from exc

            if resp.status_code >= 500:
                last_error = ApiRequestError(f"服务端 HTTP {resp.status_code}")
                logger.warning("服务端错误 HTTP %s (%s/%s)", resp.status_code, attempt + 1, max_retries + 1)
                if attempt < max_retries:
                    time.sleep(min(2.0 * (attempt + 1), 5.0))
                    continue
                raise ApiRequestError(f"服务端错误 HTTP {resp.status_code}")

            try:
                data = resp.json()
            except ValueError as exc:
                raise ApiRequestError(
                    f"接口返回非 JSON 数据 (HTTP {resp.status_code}): {resp.text[:200]}"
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
                # NetEase returns 405 "资源状态异常" for a single bad track; let evaluate_work skip it.
                if code == 405 and "资源状态异常" in msg:
                    return data, resp
                raise RiskControlError(
                    f"触发网易云风控/验证拦截 (code={code}): {msg or '请手动在浏览器验证并更新 Cookie'}",
                    code=code,
                    payload=data,
                )
            return data, resp

        raise ApiRequestError(f"请求重试耗尽: {last_error}")

    def _api_get(
        self,
        url: str,
        retries: int | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """GET a plain `/api/` endpoint with retries and auth/risk classification."""
        max_retries = self.api_config.retries if retries is None else retries
        last_error: Exception | None = None

        for attempt in range(max_retries + 1):
            try:
                resp = self.session.get(
                    url,
                    headers=extra_headers,
                    timeout=self.api_config.timeout_sec,
                )
            except requests.RequestException as exc:
                last_error = exc
                logger.warning("GET 网络异常 (%s/%s): %s", attempt + 1, max_retries + 1, exc)
                if attempt < max_retries:
                    time.sleep(min(2.0 * (attempt + 1), 5.0))
                    continue
                raise ApiRequestError(f"网络请求失败: {exc}") from exc

            if resp.status_code >= 500:
                last_error = ApiRequestError(f"服务端 HTTP {resp.status_code}")
                logger.warning("服务端错误 HTTP %s (%s/%s)", resp.status_code, attempt + 1, max_retries + 1)
                if attempt < max_retries:
                    time.sleep(min(2.0 * (attempt + 1), 5.0))
                    continue
                raise ApiRequestError(f"服务端错误 HTTP {resp.status_code}")

            try:
                data = resp.json()
            except ValueError as exc:
                raise ApiRequestError(
                    f"接口返回非 JSON 数据 (HTTP {resp.status_code}): {resp.text[:200]}"
                ) from exc

            if not isinstance(data, dict):
                raise ApiRequestError(f"接口返回非对象 JSON: {type(data).__name__}")

            code = data.get("code")
            msg = str(data.get("message") or data.get("msg") or "")
            if code in AUTH_EXPIRED_CODES:
                raise AuthExpiredError(
                    f"登录态已失效 (code={code}): {msg or '需要重新登录'}",
                    code=code,
                    payload=data,
                )
            if code in RISK_CONTROL_CODES:
                raise RiskControlError(
                    f"触发网易云风控/验证拦截 (code={code}): {msg or '请手动在浏览器验证并更新 Cookie'}",
                    code=code,
                    payload=data,
                )
            return data

        raise ApiRequestError(f"请求重试耗尽: {last_error}")

    def get_account_info(self) -> AccountInfo:
        """Verify credentials and return current account profile."""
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
        """Call token refresh endpoint and return the latest (MUSIC_U, __csrf) pair."""
        data, resp = self._weapi_post(self.api_config.refresh_url, {})
        code = data.get("code")
        if code == 400:
            logger.info("当前网页端 Cookie 不支持 token/refresh 续期接口 (code=400)，继续使用现有有效凭证")
        elif code not in (200, None):
            logger.warning("刷新登录态返回非 200: code=%s, msg=%s", code, data.get("message") or data.get("msg"))
        new_u, new_csrf = self._current_cookie_pair(resp.headers)
        if new_u:
            self.music_u = new_u
        if new_csrf:
            self.csrf = new_csrf
        return self.music_u, self.csrf

    def create_qr_key(self) -> str:
        """Request a QR-code login unikey using PC client type=3."""
        data, _ = self._weapi_post(self.api_config.qr_key_url, {"type": 3}, check_auth=False)
        unikey = str(data.get("unikey") or "")
        if not unikey:
            raise ApiRequestError(f"获取登录二维码 key 失败: {data}", code=data.get("code"), payload=data)
        return unikey

    def poll_qr_status(self, unikey: str) -> QrStatus:
        """Poll QR-code scan status (`800` expired, `801` waiting, `802` confirming, `803` success)."""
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
                from .config import parse_raw_cookie

                parsed_u, parsed_csrf = parse_raw_cookie(data["cookie"])
                music_u = music_u or parsed_u
                csrf = csrf or parsed_csrf
            if music_u or csrf:
                self.set_cookies(music_u, csrf)
        return QrStatus(code=code, message=message, music_u=music_u, csrf=csrf, raw=data)

    def get_daily_task_raw(self) -> dict[str, Any]:
        """Fetch raw daily partner task JSON response."""
        headers = {"Referer": "https://mp.music.163.com/"}
        data, _ = self._weapi_post(self.api_config.daily_task_url, {}, extra_headers=headers)
        code = data.get("code")
        if code not in (200, None):
            msg = str(data.get("message") or data.get("msg") or "")
            raise ApiRequestError(f"获取每日合伙人任务失败 (code={code}): {msg}", code=code, payload=data)
        return data

    def get_daily_task(self) -> DailyTaskInfo:
        """Fetch and defensively parse daily partner tasks."""
        return parse_daily_task(self.get_daily_task_raw())

    def get_extra_works_raw(self) -> dict[str, Any]:
        """Fetch raw extra wait-to-evaluate work list."""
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
        """Fetch and parse NetEase Music Partner extra evaluation works."""
        return parse_extra_works(self.get_extra_works_raw(), default_task_id=default_task_id)

    def get_partner_weekly_score(self) -> float | None:
        """Fetch current week's partner integral from `music/partner/home/get`."""
        headers = {"Referer": "https://mp.music.163.com/"}
        try:
            data, _ = self._weapi_post(self.api_config.partner_home_url, {}, extra_headers=headers)
        except (AuthExpiredError, RiskControlError):
            raise
        except ApiRequestError as exc:
            logger.debug("获取合伙人本周积分失败（非致命）: %s", exc)
            return None
        home = data.get("data")
        if isinstance(home, dict) and isinstance(home.get("integral"), dict):
            points = home["integral"].get("currentWeekIntegral")
            if isinstance(points, (int, float)) and not isinstance(points, bool):
                return float(points)
        return None

    def report_play_end(self, work_id: str, resource_id: str) -> bool:
        """Report `PLAY_END` interaction required before extra-task evaluations."""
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
    ) -> EvaluateReceipt:
        """Submit a rating evaluation for a single music partner work."""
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

        headers = {"Referer": "https://mp.music.163.com/"}
        data, _ = self._weapi_post(self.api_config.evaluate_url, payload, extra_headers=headers)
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

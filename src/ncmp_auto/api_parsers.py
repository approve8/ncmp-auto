"""Pure payload parsers and zero-network offline mock client for NetEase Partner APIs."""

from __future__ import annotations

from http.cookies import SimpleCookie
from typing import Any

from .api_models import (
    AccountInfo,
    DailyTaskInfo,
    EvaluateReceipt,
    PartnerHomeInfo,
    PartnerWork,
)

_DEFAULT_DIM_NAMES = ("词曲", "编曲", "演唱")
_DEFAULT_DIM_CODES = ("A", "B", "C")
_DIM_LIST_KEYS = (
    "dimensions",
    "dimensionList",
    "evaluateDimensions",
    "scoreDimensions",
    "subDimensions",
    "evaluateItems",
    "scoreItems",
    "dimensionConfigs",
    "rubrics",
    "subScores",
    "dimensionScores",
)
_MULTI_DIM_TYPE_VALUES = {2, 3, "MULTI", "THREE_DIM", "DIMENSION", "MULTI_DIMENSION"}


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


def _extract_work_dimensions(
    item: dict[str, Any],
    nested: dict[str, Any],
) -> tuple[bool, list[dict[str, str]]]:
    """Detect whether a partner work carries a multi-dimension evaluation schema."""
    for container in (nested, item):
        if not isinstance(container, dict):
            continue
        for key in _DIM_LIST_KEYS:
            raw_list = container.get(key)
            if isinstance(raw_list, list) and len(raw_list) >= 2:
                dims: list[dict[str, str]] = []
                for idx, entry in enumerate(raw_list):
                    fallback_name = _DEFAULT_DIM_NAMES[idx] if idx < len(_DEFAULT_DIM_NAMES) else f"维度{idx + 1}"
                    fallback_code = _DEFAULT_DIM_CODES[idx] if idx < len(_DEFAULT_DIM_CODES) else chr(ord("A") + idx)
                    if isinstance(entry, dict):
                        raw_id = entry.get("id") or entry.get("dimensionId") or entry.get("key") or entry.get("code") or ""
                        name = str(
                            entry.get("name")
                            or entry.get("dimensionName")
                            or entry.get("title")
                            or entry.get("label")
                            or fallback_name
                        ).strip() or fallback_name
                        code = str(entry.get("code") or entry.get("tagGroup") or fallback_code).strip() or fallback_code
                        dims.append(
                            {
                                "id": str(raw_id),
                                "name": name,
                                "code": code,
                                "from_server": "true" if raw_id else "false",
                            }
                        )
                    elif isinstance(entry, str) and entry.strip():
                        dims.append(
                            {
                                "id": "",
                                "name": entry.strip(),
                                "code": fallback_code,
                                "from_server": "false",
                            }
                        )
                if len(dims) >= 2:
                    return True, dims

    for container in (nested, item):
        if not isinstance(container, dict):
            continue
        if bool(container.get("multiDimension") or container.get("isMultiDimension")):
            return True, [
                {"id": "", "name": n, "code": c, "from_server": "false"}
                for n, c in zip(_DEFAULT_DIM_NAMES, _DEFAULT_DIM_CODES)
            ]
        if container.get("dimensionCount") == 3:
            return True, [
                {"id": "", "name": n, "code": c, "from_server": "false"}
                for n, c in zip(_DEFAULT_DIM_NAMES, _DEFAULT_DIM_CODES)
            ]
        eval_type = container.get("evaluateType")
        score_type = container.get("scoreType")
        norm_eval = eval_type.strip().upper() if isinstance(eval_type, str) else eval_type
        norm_score = score_type.strip().upper() if isinstance(score_type, str) else score_type
        if norm_eval in _MULTI_DIM_TYPE_VALUES or norm_score in {2, 3, "MULTI", "THREE_DIM"}:
            return True, [
                {"id": "", "name": n, "code": c, "from_server": "false"}
                for n, c in zip(_DEFAULT_DIM_NAMES, _DEFAULT_DIM_CODES)
            ]

    return False, []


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

    is_multi_dim, dimensions = _extract_work_dimensions(item, nested)

    return PartnerWork(
        task_id=task_id,
        work_id=work_id,
        song_name=song_name,
        artist_name=artist_name,
        resource_id=resource_id,
        completed=bool(completed_flag),
        is_extra=is_extra or bool(item.get("isExtra") or item.get("extra")),
        is_multi_dimension=is_multi_dim,
        dimensions=dimensions,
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


class OfflineMockPartnerClient:
    """Zero-network, zero-credential deterministic client for completely offline simulation."""

    def __init__(self, *, user_id: str = "sim_0000", nickname: str = "离线模拟账号") -> None:
        self.music_u = "offline_simulation"
        self.csrf = ""
        self._user_id = user_id
        self._nickname = nickname

    def get_account_info(self) -> AccountInfo:
        return AccountInfo(user_id=self._user_id, nickname=self._nickname)

    def refresh_token(self) -> tuple[str, str]:
        raise RuntimeError("离线模拟模式禁止调用 refresh_token")

    def get_daily_task(self) -> DailyTaskInfo:
        base_works = [
            PartnerWork(
                task_id="sim_task",
                work_id=f"sim_base_{i}",
                song_name=f"模拟基础曲目 {i}",
                artist_name="模拟歌手",
                is_multi_dimension=(i == 2),
                dimensions=(
                    [
                        {"id": "sim_d1", "name": "词曲", "code": "A", "from_server": "false"},
                        {"id": "sim_d2", "name": "编曲", "code": "B", "from_server": "false"},
                        {"id": "sim_d3", "name": "演唱", "code": "C", "from_server": "false"},
                    ]
                    if i == 2
                    else []
                ),
            )
            for i in range(1, 6)
        ]
        return DailyTaskInfo(
            task_id="sim_task",
            status="WAITING",
            completed=False,
            weekly_score=None,
            count=5,
            completed_count=0,
            platform_extra_limit=15,
            works=base_works,
        )

    def get_extra_works(self, default_task_id: str = "sim_task") -> list[PartnerWork]:
        return [
            PartnerWork(
                task_id=default_task_id or "sim_task",
                work_id=f"sim_extra_{i}",
                song_name=f"模拟额外曲目 {i}",
                artist_name="模拟歌手",
                is_extra=True,
                is_multi_dimension=(i % 3 == 0),
            )
            for i in range(1, 16)
        ]

    def get_partner_home_info(self) -> PartnerHomeInfo | None:
        return None

    def get_partner_weekly_score(self) -> float | None:
        return None

    def report_play_end(self, work_id: str, resource_id: str) -> bool:
        raise RuntimeError("离线模拟模式禁止调用 report_play_end")

    def evaluate_work(self, **_kwargs: Any) -> EvaluateReceipt:
        raise RuntimeError("离线模拟模式禁止调用 evaluate_work")

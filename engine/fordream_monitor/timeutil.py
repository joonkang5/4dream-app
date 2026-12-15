"""한국시간(KST) 유틸리티. 한국은 서머타임이 없으므로 고정 UTC+9를 사용한다
(Windows에서 tzdata 패키지가 없어도 동작하도록)."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9), "KST")


def now_kst() -> datetime:
    return datetime.now(KST).replace(microsecond=0)


def to_kst(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=KST)
    return dt.astimezone(KST)


def iso(dt: datetime | None) -> str | None:
    return to_kst(dt).isoformat(timespec="seconds") if dt else None


def parse_iso(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return to_kst(datetime.fromisoformat(s))
    except ValueError:
        return None


_PATTERNS = [
    ("%Y-%m-%d %H:%M:%S", r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$"),
    ("%Y-%m-%d %H:%M", r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$"),
    ("%Y-%m-%d", r"^\d{4}-\d{2}-\d{2}$"),
    ("%Y.%m.%d %H:%M", r"^\d{4}\.\d{2}\.\d{2} \d{2}:\d{2}$"),
    ("%Y.%m.%d", r"^\d{4}\.\d{2}\.\d{2}$"),
    ("%Y%m%d%H%M", r"^\d{12}$"),
    ("%Y%m%d", r"^\d{8}$"),
]


def parse_kst(s: str | None) -> datetime | None:
    """공고 원문/API의 날짜 문자열(한국시간)을 KST datetime으로. 실패 시 None."""
    if not s:
        return None
    s = str(s).strip()
    if not s:
        return None
    for fmt, pat in _PATTERNS:
        if re.match(pat, s):
            try:
                return datetime.strptime(s, fmt).replace(tzinfo=KST)
            except ValueError:
                return None
    return parse_iso(s)


def fmt_kst(dt: datetime | str | None, with_time: bool = True) -> str:
    if isinstance(dt, str):
        dt = parse_iso(dt)
    if not dt:
        return "확인 필요"
    dt = to_kst(dt)
    return dt.strftime("%Y-%m-%d %H:%M") if with_time else dt.strftime("%Y-%m-%d")


def ymd(dt: datetime) -> str:
    return to_kst(dt).strftime("%Y%m%d")


def parse_user_datetime(s: str) -> datetime:
    """사용자가 입력한 'YYYY-MM-DD HH:MM'(한국시간)을 해석."""
    s = s.strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y%m%d %H%M", "%Y/%m/%d %H:%M"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=KST)
        except ValueError:
            pass
    raise ValueError(f"날짜·시각 형식을 이해할 수 없습니다: '{s}' (예: 2026-12-10 14:30)")

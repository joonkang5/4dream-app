"""수집기 공통 부분."""
from __future__ import annotations

import json
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime

import requests

from ..logutil import log, mask_secrets
from ..store import NoticeRecord

# 연동 상태 구분(보고서·상태 화면에 그대로 표시)
ST_LIVE = "실제 연동 완료"          # 이 프로그램 개발 중 실데이터로 수집·검증함
ST_KEY = "연동 구현 · 키 필요"       # 공식 문서로 주소·필드를 확인해 구현, 인증키 발급 후 사용 가능(실데이터 미검증)
ST_RESTRICTED = "접근 제한"         # robots.txt 수집 금지, 로그인 필요 등으로 자동 수집하지 않음
ST_PENDING = "구현 대기"            # 공식 공개 API·게시판 확인 전이라 수집하지 않음


class SourceError(Exception):
    pass


class KeyMissing(SourceError):
    pass


@dataclass
class CollectResult:
    records: list = field(default_factory=list)
    pages_read: int = 0
    pages_failed: int = 0
    fetched: int = 0
    complete: bool = True
    errors: list = field(default_factory=list)

    @property
    def status(self) -> str:
        if self.pages_read == 0 and self.errors:
            return "failed"
        if not self.complete or self.pages_failed or self.errors:
            return "partial"
        return "success"


class Source:
    id = "base"
    name = ""
    org = ""
    kinds: list = []
    status = ST_PENDING
    needs_key = False
    doc_url = ""
    note = ""
    implemented = False
    sample = False

    def __init__(self, cfg, session: requests.Session | None = None):
        self.cfg = cfg
        self.session = session or make_session()

    def collect(self, since: datetime, until: datetime) -> CollectResult:  # pragma: no cover
        raise NotImplementedError

    # --- HTTP helpers -----------------------------------------------------
    def get(self, url, params=None, retries=2, timeout=None):
        timeout = timeout or self.cfg.get("http_timeout_sec", 30)
        last = None
        for attempt in range(retries + 1):
            try:
                r = self.session.get(url, params=params, timeout=timeout)
                if r.status_code >= 500:
                    raise SourceError(f"HTTP {r.status_code}")
                return r
            except (requests.RequestException, SourceError) as e:  # noqa: PERF203
                last = e
                log.debug(mask_secrets(f"[{self.id}] 요청 실패({attempt + 1}회): {url} {e}"))
                time.sleep(1.5 * (attempt + 1))
        # 인증키가 주소에 들어가므로 http(암호화 안 됨)로는 절대 다시 보내지 않는다. https가 안 되면 실패로 기록한다.
        if url.startswith("https://") and isinstance(last, (requests.ConnectionError, requests.Timeout)):
            raise SourceError(f"{HTTPS_FAIL}({type(last).__name__}). 인증키 보호를 위해 http로 다시 시도하지 않았습니다. "
                              "GitHub 서버(해외)에서 계속 실패하면 국내 PC 수집이 필요합니다.")
        raise SourceError(mask_secrets(f"{type(last).__name__}: {last}"))


HTTPS_FAIL = "HTTPS 연결 실패"


def make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": "FordreamNoticeMonitor/1.0 (public notice monitoring; contact: site admin of user)",
        "Accept-Language": "ko-KR,ko;q=0.9",
    })
    return s


_CODE_KEYS = ("resultCode", "returnReasonCode", "result_code")
_MSG_KEYS = ("resultMsg", "returnAuthMsg", "errMsg", "result_msg")


def _find_first(obj, keys, depth=0):
    """중첩된 JSON 어디에 있든 첫 번째로 나오는 키 값을 찾는다(오류 응답은 형식이 제각각이라)."""
    if depth > 6:
        return None
    if isinstance(obj, dict):
        for k in keys:
            if k in obj and obj[k] not in (None, ""):
                return obj[k]
        for v in obj.values():
            r = _find_first(v, keys, depth + 1)
            if r not in (None, ""):
                return r
    elif isinstance(obj, list):
        for v in obj[:3]:
            r = _find_first(v, keys, depth + 1)
            if r not in (None, ""):
                return r
    return None


def _find_body(obj, depth=0):
    if depth > 6 or not isinstance(obj, dict):
        return None
    if "items" in obj or "totalCount" in obj:
        return obj
    for v in obj.values():
        r = _find_body(v, depth + 1)
        if r is not None:
            return r
    return None


def snippet(resp, n=160) -> str:
    t = re.sub(r"\s+", " ", (resp.text or "")).strip()
    return mask_secrets(t[:n])


def parse_data_go_kr(resp) -> tuple[list[dict], int, str, str]:
    """공공데이터포털 응답을 (items, totalCount, resultCode, resultMsg)로.
    정상: {"response":{"header":{resultCode,resultMsg},"body":{items,totalCount}}}
    게이트웨이 오류: {"OpenAPI_ServiceResponse":{"cmmMsgHeader":{errMsg,returnAuthMsg,returnReasonCode}}} (JSON 또는 XML)
    기관 오류: 최상위 키가 다른 JSON 등 → 어디에 있든 resultCode/returnReasonCode를 찾는다.
    코드를 못 찾으면 code='?', msg에 HTTP 상태와 응답 앞부분을 담는다."""
    text = (resp.text or "").strip().lstrip("\ufeff")
    if text.startswith("{"):
        try:
            d = json.loads(text)
        except ValueError as e:
            raise SourceError(f"JSON 해석 실패(HTTP {resp.status_code}): {snippet(resp)}") from e
        code = str(_find_first(d, _CODE_KEYS) or "").strip()
        msg = str(_find_first(d, _MSG_KEYS) or "").strip()
        body = _find_body(d) or {}
        items = body.get("items", [])
        if isinstance(items, dict):
            items = items.get("item", [])
        if isinstance(items, dict):
            items = [items]
        if not isinstance(items, list):
            items = []
        try:
            total = int(body.get("totalCount") or 0)
        except (TypeError, ValueError):
            total = 0
    elif text.startswith("<"):
        try:
            root = ET.fromstring(text)
        except ET.ParseError as e:
            raise SourceError(f"응답 해석 실패(HTTP {resp.status_code}): {snippet(resp)}") from e
        code = next((root.findtext(f".//{k}") for k in _CODE_KEYS if root.findtext(f".//{k}")), "") or ""
        msg = next((root.findtext(f".//{k}") for k in _MSG_KEYS if root.findtext(f".//{k}")), "") or ""
        code, msg = code.strip(), msg.strip()
        items = [{c.tag: (c.text or "").strip() for c in it} for it in root.iter("item")]
        total = int((root.findtext(".//totalCount") or "0").strip() or 0)
    else:
        raise SourceError(f"알 수 없는 응답(HTTP {resp.status_code}): {snippet(resp) or '(빈 응답)'}")
    if not code:
        if items or total or (resp.status_code == 200 and '"items"' in text):
            code = "00"
        else:
            code, msg = "?", f"결과코드 없음(HTTP {resp.status_code}) 응답: {snippet(resp)}"
    return items, total, code, msg


# 공공데이터포털·조달청 공통 오류코드(조달청 OpenAPI 참고자료 '에러코드별 조치방안')
ERROR_HINTS = {
    "01": "제공기관 서비스 오류(Application Error)",
    "02": "제공기관 DB 오류",
    "03": "데이터 없음",
    "04": "제공기관 HTTP 오류",
    "05": "제공기관 응답 시간 초과",
    "06": "날짜 형식 오류",
    "07": "입력범위값 초과(조회 기간이 너무 김)",
    "08": "필수값 누락",
    "10": "serviceKey 파라미터 누락",
    "11": "필수 요청 파라미터 누락",
    "12": "해당 오픈API 서비스가 없거나 폐기됨",
    "20": "서비스 접근 거부(활용신청 승인 안 됨)",
    "22": "일일 활용건수 초과",
    "30": "등록되지 않은 서비스키(키 오류 또는 승인 반영 전)",
    "31": "기한 만료된 서비스키",
    "32": "등록되지 않은 IP",
}


def describe(code: str, msg: str) -> str:
    hint = ERROR_HINTS.get(code, "")
    parts = [f"결과코드 {code}"]
    if msg:
        parts.append(msg)
    if hint and hint not in (msg or ""):
        parts.append(f"({hint})")
    return " ".join(parts)


def clean(v):
    if v is None:
        return None
    v = str(v).strip()
    return v or None


def won(v):
    v = clean(v)
    if not v:
        return None
    try:
        n = float(v.replace(",", ""))
        if n <= 0:
            return None
        return f"{int(n):,}원"
    except ValueError:
        return v

"""공고명·기관명 정규화와 중복 판정 키."""
from __future__ import annotations

import re
import unicodedata

# 공고명 앞뒤에 붙는 상태 표시(정정/재공고/긴급 등)는 같은 사업으로 보기 위해 제거
_TAG_RE = re.compile(
    r"[\[\(【〔<]\s*(정정|재공고|재\s*공고|긴급|변경|수정|연장|마감\s*연장|기간\s*연장|취소|공고\s*취소|재입찰|추가|재)\s*(공고)?\s*[\]\)】〕>]"
)
_PUNCT_RE = re.compile(r"[\s\-_·•ㆍ,./\\:;'\"“”‘’「」『』《》〈〉\[\]\(\)【】〔〕<>!?~@#$%^&*+=|]+")


def norm_text(s: str | None) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", str(s))
    return re.sub(r"\s+", " ", s).strip()


def normalize_title(title: str | None) -> str:
    s = norm_text(title)
    s = _TAG_RE.sub("", s)
    s = re.sub(r"^(정정|재공고|긴급|취소)\s*[:：-]?\s*", "", s)
    s = re.sub(r"(정정|변경|취소)\s*공고$", "", s)
    s = _PUNCT_RE.sub("", s).lower()
    return s


def normalize_org(org: str | None) -> str:
    s = norm_text(org)
    s = re.sub(r"^\(?(재|사|주)\)?\s*", "", s)
    return _PUNCT_RE.sub("", s).lower()


def dedup_key(publisher: str | None, stage: str, notice_no: str | None, notice_ord: str | None,
              title: str, posted_date: str | None) -> str:
    """1순위: 같은 발행기관의 공고번호·차수·단계. 2순위: 기관+정규화 사업명+게시일."""
    pub = normalize_org(publisher)
    if notice_no:
        return f"no|{pub}|{stage}|{norm_text(notice_no)}|{norm_text(notice_ord) or '-'}"
    return f"tt|{pub}|{stage}|{normalize_title(title)}|{(posted_date or '')[:10]}"

"""포드림 적합도·참여자격·우선순위·다음 행동 판단.

원칙
- 회사 역량 자료(md)가 없으면 '근거 자료 미등록'으로 표시하고 수집은 계속한다.
- 근거 문장은 반드시 회사 자료 원문에서 가져오며, 실제 수행·수주·제안·계획과
  자체개발·외부 제품 연동을 구분해 표시한다.
- 키워드 일치나 시험 수행만으로 면허·인증·실적 요건 충족을 선언하지 않는다.
  참여 자격 '충족 확인'은 사용자가 직접 확인해 입력한 경우에만 표시한다.
- 담당자는 배정하지 않는다.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

from .classify import FIELDS
from .store import days_left, effective_status
from .timeutil import fmt_kst, now_kst, parse_iso

NO_DOCS = "근거 자료 미등록"

_EVIDENCE_TYPES = [
    ("수주", re.compile(r"수주|계약\s*체결|낙찰|선정되")),
    ("실제 수행", re.compile(r"수행|완료|구축했|운영\s*중|운영하고|납품|실증했|개발했|구축\s*완료|진행\s*중")),
    ("제안", re.compile(r"제안|응찰|입찰\s*참여")),
    ("계획", re.compile(r"계획|예정|추진\s*예정|검토\s*중|목표")),
]
_ORIGIN_TYPES = [
    ("외부 제품 연동", re.compile(r"연동|외부\s*제품|타사|OEM|도입|라이선스|재판매")),
    ("자체개발", re.compile(r"자체\s*개발|자체개발|자사\s*개발|직접\s*개발|자체\s*솔루션|자체\s*플랫폼")),
]
_STOP = set("및 등 의 를 을 에 위한 대한 사업 구축 용역 공고 모집 지원 개발 운영 시스템 기반 년 년도 2025 2026 2027".split())


@dataclass
class Evidence:
    sentence: str
    doc: str
    kind: str      # 수주/실제 수행/제안/계획/언급
    origin: str    # 자체개발/외부 제품 연동/구분 불가
    overlap: list = field(default_factory=list)


@dataclass
class CompanyDocs:
    sentences: list  # (doc, sentence)
    missing: list
    loaded: list

    @property
    def available(self) -> bool:
        return bool(self.sentences)


TEMPLATE_MARK = "작성 전: 이 줄을 지우고"


def is_unfilled_template(text: str) -> bool:
    """아직 채우지 않은 작성 양식이면 True(첫 줄의 안내 문구가 남아 있음)."""
    return TEMPLATE_MARK in (text or "")[:300]


def load_company_docs(folder: Path | None, names: list[str]) -> CompanyDocs:
    sents, missing, loaded = [], [], []
    for n in names:
        p = (folder / n) if folder else None
        if not p or not p.exists():
            missing.append(n)
            continue
        text = p.read_text(encoding="utf-8-sig", errors="replace")
        if is_unfilled_template(text):
            missing.append(n)
            continue
        loaded.append(n)
        for line in text.splitlines():
            line = line.strip(" -*#>\t|")
            if not line:
                continue
            for s in re.split(r"(?<=[.다요])\s+", line):
                s = s.strip()
                if len(s) >= 8:
                    sents.append((n, s))
    return CompanyDocs(sents, missing, loaded)


def _tokens(text: str) -> set:
    toks = set()
    for t in re.findall(r"[가-힣]{2,}|[A-Za-z]{2,}[A-Za-z0-9]*", text or ""):
        if t not in _STOP:
            toks.add(t.lower())
    return toks


def _classify_sentence(s: str) -> tuple[str, str]:
    kind = next((k for k, p in _EVIDENCE_TYPES if p.search(s)), "언급")
    origin = next((k for k, p in _ORIGIN_TYPES if p.search(s)), "구분 불가")
    return kind, origin


def find_evidence(docs: CompanyDocs, notice_text: str, fields: list[str]) -> list[Evidence]:
    ntoks = _tokens(notice_text)
    fkw = {w.lower() for f in fields for w in FIELDS.get(f, [])}
    out = []
    for doc, s in docs.sentences:
        stoks = _tokens(s)
        overlap = sorted(ntoks & stoks)
        field_hit = any(k in s.lower() for k in fkw)
        if len(overlap) >= 2 or (field_hit and overlap):
            kind, origin = _classify_sentence(s)
            out.append(Evidence(s[:200], doc, kind, origin, overlap[:6]))
    rank = {"수주": 0, "실제 수행": 1, "제안": 2, "계획": 3, "언급": 4}
    out.sort(key=lambda e: (rank[e.kind], -len(e.overlap)))
    return out[:3]


def assess_fit(row, docs: CompanyDocs) -> tuple[str, str]:
    fields = [f for f in (row["fields"] or "").split(",") if f]
    if not docs.available:
        return NO_DOCS, f"{NO_DOCS}: 회사 역량 자료({', '.join(docs.missing) or '지정 폴더 없음'})를 읽지 못해 기술 적합도를 판단하지 않았습니다. 분야 분류: {', '.join(fields) or '없음'}"
    text = " ".join(filter(None, [row["title"], row["tasks"]]))
    ev = find_evidence(docs, text, fields)
    if not ev:
        return "낮음", f"회사 자료에서 공고 과업({', '.join(fields) or '분야 미분류'})과 대조되는 문장을 찾지 못함"
    top = ev[0]
    if top.kind in ("수주", "실제 수행") and len(top.overlap) >= 2:
        level = "높음"
    elif top.kind in ("수주", "실제 수행", "제안", "계획"):
        level = "보통"
    else:
        level = "낮음"
    reason = " / ".join(f"[{e.kind}·{e.origin}] \"{e.sentence}\" ({e.doc}; 일치: {', '.join(e.overlap)})" for e in ev)
    return level, reason


def assess_eligibility(row, user_override: str | None) -> tuple[str, str]:
    try:
        e = json.loads(row["eligibility_json"] or "{}")
    except ValueError:
        e = {}
    conds = [f"{k}: {v}" for k, v in e.items() if v and v != "확인 필요"]
    unknown = [k for k, v in e.items() if not v or v == "확인 필요"]
    if user_override in ("충족 확인", "불충족", "추가 확인"):
        return user_override, f"사용자 확인값({user_override}). 원문 조건: {'; '.join(conds) or '확인 필요'}"
    reason = "원문 조건: " + ("; ".join(conds) if conds else "원문에서 확인된 조건 없음")
    if unknown:
        reason += f" / 확인 필요: {', '.join(unknown)}"
    reason += " — 자동 판정으로는 충족을 선언하지 않습니다(증빙 대조 필요)."
    return "추가 확인", reason


def next_actions(row, now=None) -> list[dict]:
    now = now or now_kst()
    acts = []

    def due(dt, days_before):
        if not dt:
            return "원문 기한 확인 후 즉시"
        d = dt - timedelta(days=days_before)
        if d < now:
            d = now
        return fmt_kst(d, with_time=False)

    dl = parse_iso(row["deadline_at"])
    od = parse_iso(row["opinion_deadline_at"])
    try:
        e = json.loads(row["eligibility_json"] or "{}")
    except ValueError:
        e = {}
    if row["stage"] == "사전규격":
        acts.append({"action": "사전규격 의견 제출 검토", "due": due(od, 1)})
    if row["stage"] == "발주계획":
        acts.append({"action": "발주 예정 시기 모니터링 및 사전규격 공개 여부 확인", "due": row["planned_period"] or "확인 필요"})
    if (e.get("면허") or "확인 필요") != "확인 필요" or (e.get("업종") or "확인 필요") != "확인 필요":
        acts.append({"action": "자격증빙 확인(업종·면허 등록 여부)", "due": due(dl, 5)})
    if (e.get("실적") or "확인 필요") != "확인 필요":
        acts.append({"action": "실적증명 보유 여부 확인", "due": due(dl, 5)})
    if (e.get("지역") or "확인 필요") != "확인 필요":
        acts.append({"action": "참가가능 지역 조건 확인", "due": due(dl, 5)})
    cs = e.get("공동수급") or "확인 필요"
    if row["stage"] in ("입찰공고", "사전규격"):
        acts.append({"action": "공동수급 허용 여부 확인" + ("" if cs == "확인 필요" else f"({cs})"), "due": due(dl or od, 5)})
    if row["stage"] in ("정부지원사업", "R&D공고"):
        acts.append({"action": "신청자격·자부담 조건 확인", "due": due(dl, 7)})
        acts.append({"action": "사업계획서 작성 착수 여부 결정", "due": due(dl, 10)})
    if row["stage"] == "입찰공고":
        acts.append({"action": "제안요청서·과업지시서 검토 후 참여 결정", "due": due(dl, 4)})
    if not acts:
        acts.append({"action": "공고 원문 확인", "due": due(dl, 3)})
    return acts


def assess_priority(row, fit: str, elig: str, major_change: bool, now=None) -> tuple[str, str]:
    now = now or now_kst()
    st = effective_status(row, now)
    if st == "취소":
        return "제외", "취소 공고"
    if st == "마감":
        return "제외", "마감 경과"
    if elig == "불충족":
        return "보류", "참여 자격 불충족(사용자 확인)"
    dleft = days_left(row, now)
    if row["is_watch"] and major_change:
        return "P1", "관심사업(전기차 전주기 통합환경정보) 중대 변경"
    if fit == "높음" and dleft is not None and dleft <= 3:
        return "P1", f"적합도 높음 + {'의견제출' if row['stage']=='사전규격' else '마감'} {max(dleft,0):.1f}일 이내"
    if fit == "높음":
        return "P2", "직접 수행 경험 근거 있음, 준비 기간 있음" + ("" if dleft is not None else "(마감 확인 필요)")
    if row["is_watch"]:
        return "P2", "관심사업(전기차 전주기 통합환경정보) 추적"
    if row["stage"] == "발주계획":
        return "P3", "계획 단계"
    if fit == NO_DOCS:
        return "P3", "회사 근거 자료 미등록으로 추가 확인 필요"
    if fit == "보통":
        return "P3", "인접 분야 또는 제안·계획 수준의 근거"
    return "P3", "추가 확인 필요(직접 근거 부족)"

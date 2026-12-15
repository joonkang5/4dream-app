"""정보통신산업진흥원(NIPA) 사업공고 공개 게시판.

공식 근거(2026-12-09 확인)
- 게시판: https://www.nipa.kr/home/2-2 (목록 ?curPage=N, 상세 /home/2-2/{번호})
- robots.txt: 'User-agent: Googlebot'에 대한 일부 경로 제한만 있고 일반 수집기 제한 없음(사업공고 경로 허용)
- 인증키 불필요. 요청 사이 간격을 두고 설정된 쪽수까지만 읽는다.
"""
from __future__ import annotations

import html as htmlmod
import re
import time
from datetime import datetime

from ..logutil import log
from ..store import NoticeRecord
from ..timeutil import iso, parse_kst
from .base import ST_LIVE, CollectResult, Source, SourceError

BASE = "https://www.nipa.kr"
LIST = BASE + "/home/2-2"

_ROW_RE = re.compile(r"<tr>(.*?)</tr>", re.S)
_LINK_RE = re.compile(r'<a href="(/home/2-2/(\d+))">(.*?)</a>', re.S)
_BIZ_RE = re.compile(r'<span class="box bluebox">(.*?)</span>', re.S)
_PERIOD_RE = re.compile(r"신청기간\s*:\s*([0-9]{4}-[0-9]{2}-[0-9]{2}(?: [0-9]{2}:[0-9]{2})?)\s*~\s*([0-9]{4}-[0-9]{2}-[0-9]{2}(?: [0-9]{2}:[0-9]{2})?)")
_DATE_RE = re.compile(r'<span class="bco">\s*([0-9]{4}-[0-9]{2}-[0-9]{2})\s*</span>')
_DDAY_RE = re.compile(r'class="point d-day">\s*<b>(.*?)</b>', re.S)


def _txt(s: str) -> str:
    s = re.sub(r"<!--.*?-->", "", s, flags=re.S)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", htmlmod.unescape(s)).strip()


def parse_list(page_html: str) -> list[dict]:
    i = page_html.find('<table class="tbgg">')
    if i < 0:
        raise SourceError("NIPA 목록 표(tbgg)를 찾지 못함 — 게시판 구조 변경 가능성")
    j = page_html.find("</table>", i)
    out = []
    for m in _ROW_RE.finditer(page_html[i:j]):
        row = m.group(1)
        lk = _LINK_RE.search(row)
        if not lk:
            continue
        per = _PERIOD_RE.search(_txt(row))
        dates = _DATE_RE.findall(row)
        dd = _DDAY_RE.search(row)
        biz = _BIZ_RE.search(row)
        out.append({
            "path": lk.group(1), "board_id": lk.group(2), "title": _txt(lk.group(3)),
            "biz_name": _txt(biz.group(1)) if biz else None,
            "apply_from": per.group(1) if per else None, "apply_to": per.group(2) if per else None,
            "posted": dates[-1] if dates else None, "dday": _txt(dd.group(1)) if dd else None,
        })
    return out


def parse_detail(page_html: str) -> dict:
    m = re.search(r'<td colspan="6" class="tbTit">(.*?)</td>', page_html, re.S)
    title = _txt(m.group(1)) if m else None
    text = _txt(page_html)
    per = _PERIOD_RE.search(text)
    no = re.search(r"([가-힣]+(?:부|청|원|처|회|공단|진흥원)\s*공고\s*제\s*[0-9]{4}\s*-\s*[0-9]+\s*호)", text)
    files = re.findall(r"fileDown[^>]*>\s*([^<]+\.(?:hwp|hwpx|pdf|zip|docx|xlsx))", page_html)
    body_i = page_html.find(">내용<")
    body = _txt(page_html[body_i:body_i + 20000]) if body_i > 0 else ""
    return {
        "title": title, "apply_from": per.group(1) if per else None, "apply_to": per.group(2) if per else None,
        "notice_no_text": re.sub(r"\s+", " ", no.group(1)) if no else None, "files": files[:10], "body": body[:3000],
    }


def stage_of(title: str) -> str:
    if re.search(r"R&D|연구개발|기술개발|과제\s*공모|신규\s*과제", title or ""):
        return "R&D공고"
    return "정부지원사업"


class NipaBoard(Source):
    id = "nipa_board"
    name = "정보통신산업진흥원(NIPA) 사업공고"
    org = "정보통신산업진흥원"
    kinds = ["정부지원사업", "R&D공고"]
    status = ST_LIVE
    implemented = True
    doc_url = LIST
    note = "공개 게시판(robots.txt 허용 확인). 인증키 불필요."

    def collect(self, since: datetime, until: datetime) -> CollectResult:
        res = CollectResult()
        max_pages = int(self.cfg.get("board_max_pages", 5))
        for page in range(1, max_pages + 1):
            try:
                r = self.get(LIST, params={"curPage": page})
                if r.status_code != 200:
                    raise SourceError(f"HTTP {r.status_code}")
                rows = parse_list(r.text)
            except SourceError as e:
                res.pages_failed += 1
                res.complete = False
                res.errors.append(f"목록 {page}쪽: {e}")
                break
            res.pages_read += 1
            res.fetched += len(rows)
            older = 0
            for it in rows:
                posted = parse_kst(it["posted"])
                deadline = parse_kst(it["apply_to"])
                open_now = deadline is not None and deadline >= until
                if posted and posted < since.replace(hour=0, minute=0, second=0) and not open_now:
                    older += 1
                    continue
                res.records.append(self.to_record(it))
            if rows and older == len(rows):
                break  # 이 쪽 전체가 조회 범위 이전 게시분이고 접수중인 건도 없음
            if page == max_pages:
                res.errors.append(f"설정한 최대 {max_pages}쪽까지만 확인")
                res.complete = False
            time.sleep(0.7)
        log.debug(f"[{self.id}] {res.pages_read}쪽, {len(res.records)}건")
        return res

    def to_record(self, it: dict) -> NoticeRecord:
        return NoticeRecord(
            source_id=self.id, publisher=self.org, stage=stage_of(it["title"]), title=it["title"],
            url=BASE + it["path"], org=self.org, posted_at=iso(parse_kst(it["posted"])),
            deadline_at=iso(parse_kst(it["apply_to"])),
            apply_period=(f"{it['apply_from']} ~ {it['apply_to']}" if it.get("apply_from") else None),
            tasks=it.get("biz_name"), summary=it.get("biz_name"), external_id=it["board_id"],
            status=None, raw=it,
        )

    def verify(self, url: str, title: str, deadline_at: str | None) -> tuple[str, str, dict]:
        """원문 상세 페이지를 열어 제목·신청기간을 대조한다."""
        r = self.get(url)
        if r.status_code != 200:
            return "실패", f"원문 HTTP {r.status_code}", {}
        d = parse_detail(r.text)
        notes = []
        ok = True
        if not d["title"] or re.sub(r"\s+", "", d["title"]) != re.sub(r"\s+", "", title):
            ok = False
            notes.append(f"제목 불일치(원문: {d['title']})")
        if deadline_at and d["apply_to"]:
            if iso(parse_kst(d["apply_to"])) != deadline_at:
                ok = False
                notes.append(f"마감 불일치(원문: {d['apply_to']})")
        if d["notice_no_text"]:
            notes.append(d["notice_no_text"])
        return ("일치" if ok else "불일치"), ("; ".join(notes) or "제목·신청기간 일치"), d

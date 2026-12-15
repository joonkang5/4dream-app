"""한글 A4 PDF 보고서 (reportlab). 파일명: 최준강_YYYYMMDD_일일사업공고보고_포드림.pdf (KST 날짜)."""
from __future__ import annotations

import os
import re
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

FONT_CANDIDATES = [
    (r"C:\Windows\Fonts\malgun.ttf", r"C:\Windows\Fonts\malgunbd.ttf"),
    ("/usr/share/fonts/truetype/nanum/NanumGothic.ttf", "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf"),
    ("/Library/Fonts/NanumGothic.ttf", "/Library/Fonts/NanumGothicBold.ttf"),
]
_registered = None


def register_fonts(cfg) -> tuple[str, str]:
    global _registered
    if _registered:
        return _registered
    cands = []
    if cfg.get("pdf_font_path"):
        p = cfg.get("pdf_font_path")
        cands.append((p, p))
    windir = os.environ.get("WINDIR")
    if windir:
        cands.append((os.path.join(windir, "Fonts", "malgun.ttf"), os.path.join(windir, "Fonts", "malgunbd.ttf")))
    cands += FONT_CANDIDATES
    for reg, bold in cands:
        if Path(reg).exists():
            pdfmetrics.registerFont(TTFont("KR", reg))
            pdfmetrics.registerFont(TTFont("KR-B", bold if Path(bold).exists() else reg))
            _registered = ("KR", "KR-B")
            return _registered
    raise RuntimeError("한글 글꼴(맑은 고딕 malgun.ttf 등)을 찾지 못했습니다. config.json의 pdf_font_path에 .ttf 경로를 지정하세요.")


def _styles(f, fb):
    base = dict(fontName=f, fontSize=9, leading=12.5, wordWrap="CJK", alignment=TA_LEFT)
    return {
        "title": ParagraphStyle("t", **{**base, "fontName": fb, "fontSize": 17, "leading": 22}),
        "sub": ParagraphStyle("s", **{**base, "fontSize": 10, "leading": 14, "textColor": colors.HexColor("#444444")}),
        "h": ParagraphStyle("h", **{**base, "fontName": fb, "fontSize": 12, "leading": 16, "spaceBefore": 8, "spaceAfter": 4, "keepWithNext": 1,
                                    "textColor": colors.HexColor("#1f3b5b")}),
        "b": ParagraphStyle("b", **base),
        "c": ParagraphStyle("c", **{**base, "fontSize": 8, "leading": 10.5}),
        "cb": ParagraphStyle("cb", **{**base, "fontName": fb, "fontSize": 8, "leading": 10.5}),
        "warn": ParagraphStyle("w", **{**base, "fontName": fb, "textColor": colors.HexColor("#b00000")}),
    }


def _p(text, st):
    return Paragraph(escape("" if text is None else str(text)), st)


def _link(title, url, st, prefix=""):
    t = escape(title or "")
    prefix = f"<b>{escape(prefix)}</b> " if prefix else ""
    if url and re.match(r"^https?://", url):
        return Paragraph(f'{prefix}<a href="{escape(url)}" color="#0b57d0"><u>{t}</u></a>', st)
    return Paragraph(prefix + t + ' <font color="#888888">(원문 링크 확인 필요)</font>', st)


def _table(rows, widths, st_head):
    t = Table(rows, colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8edf3")),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#b8c2cc")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))
    return t


def build_pdf(cfg, d, path: Path):
    f, fb = register_fonts(cfg)
    S = _styles(f, fb)
    W = A4[0] - 30 * mm  # 본문 폭
    story = []
    story.append(_p(d["company"], S["sub"]))
    story.append(_p("일일 사업공고 보고", S["title"]))
    story.append(_p(f"보고일: {d['day']} (한국시간) · 작성: {d['author']} · 생성 {d['generated_at']} · 실행 #{d['run_id']}", S["sub"]))
    if d["sample"]:
        story.append(_p("※ 테스트 샘플 실행 결과입니다. 실제 공고가 아닙니다.", S["warn"]))
    story.append(Spacer(1, 4 * mm))

    story.append(_p("1. 종합현황", S["h"]))
    if not d["determinate"]:
        story.append(_p(d["det_note"], S["warn"]))
    for line in d["exec"]:
        story.append(_p(f"• {line}", S["b"]))
    rows = [[_p(h, S["cb"]) for h in ("신규", "변경", "마감 임박(3일)", "우선검토(P1·P2)", "조회 상태")]]
    rows.append([_p(x, S["c"]) for x in (
        len(d["new"]) if d["determinate"] else "미확정", len(d["changed"]), len(d["imminent"]),
        len([x for x in d["priority"] if x["priority"] in ("P1", "P2")]), d["det_note"])])
    story.append(Spacer(1, 2 * mm))
    story.append(_table(rows, [W * 0.12, W * 0.12, W * 0.16, W * 0.18, W * 0.42], S["cb"]))

    story.append(_p("2. 우선검토", S["h"]))
    if not d["top3"]:
        story.append(_p("우선검토 대상 없음", S["b"]))
    for x in d["top3"]:
        blk = [_link(x["title"], x["url"], S["b"], prefix=f"[{x['priority']}]" + (" [관심사업]" if x["is_watch"] else "")),
               _p(f"기관 {x['org']} · {x['stage']} · {x['deadline']} · 사업비 {x['budget']}", S["c"]),
               _p(f"선정 이유: {x['priority_reason']}", S["c"]),
               _p(f"기술 적합도: {x['fit']} — {x['fit_reason'][:300]}", S["c"]),
               _p(f"참여 자격: {x['elig']} — {x['elig_reason'][:300]}", S["c"]),
               _p("다음 행동: " + "; ".join(f"{a['action']}(권장 기한 {a['due']})" for a in x["actions"]), S["c"]),
               Spacer(1, 2 * mm)]
        story.append(KeepTogether(blk))

    def notice_table(items, extra=None):
        hdr = ["사업명", "기관", "단계", "기한", "우선"] + ([extra[0]] if extra else [])
        widths = [W * 0.40, W * 0.18, W * 0.10, W * 0.22, W * 0.10]
        if extra:
            widths = [W * 0.32, W * 0.15, W * 0.09, W * 0.18, W * 0.07, W * 0.19]
        rows = [[_p(h, S["cb"]) for h in hdr]]
        for x in items:
            r = [_link(x["title"], x["url"], S["c"]), _p(x["org"], S["c"]), _p(x["stage"], S["c"]),
                 _p(x["deadline"], S["c"]), _p(x["priority"], S["c"])]
            if extra:
                r.append(_p(extra[1](x), S["c"]))
            rows.append(r)
        return _table(rows, widths, S["cb"])

    cap = int(cfg.get("pdf_items_per_section", 15))

    def top(items):
        return sorted(items, key=lambda x: ({"P1": 0, "P2": 1, "P3": 2}.get(x["priority"], 3),
                                            x["days_left"] if x["days_left"] is not None else 999))[:cap]

    def more(items):
        if len(items) > cap:
            story.append(_p(f"… 외 {len(items) - cap}건은 관리 페이지(관리페이지.html)에서 확인", S["c"]))

    story.append(_p("3. 분야별 신규", S["h"]))
    if not d["determinate"]:
        story.append(_p("전 기관 조회 실패로 신규 여부를 확정할 수 없습니다.", S["warn"]))
    elif not d["by_field"]:
        story.append(_p("신규 공고 없음(조회된 기관 기준)", S["b"]))
    for fld, items in d["by_field"].items():
        story.append(Paragraph(escape(f"■ {fld} ({len(items)}건)"), ParagraphStyle("fh", parent=S["cb"], keepWithNext=1)))
        story.append(notice_table(top(items)))
        more(items)
        story.append(Spacer(1, 2 * mm))

    story.append(_p("4. 변경(정정·취소·마감 연장)", S["h"]))
    if d["changed"]:
        story.append(notice_table(top(d["changed"]), ("변경 내용", lambda x: "; ".join(
            f"{c['type']}: {c['field']} {c['old'] or '-'}→{c['new'] or '-'}" for c in x["changes"])[:200])))
        more(d["changed"])
    else:
        story.append(_p("변경 없음", S["b"]))

    story.append(_p("5. 마감 임박(3일 이내)", S["h"]))
    story.append(notice_table(d["imminent"][:cap * 2]) if d["imminent"] else _p("없음", S["b"]))
    if len(d["imminent"]) > cap * 2:
        story.append(_p(f"… 외 {len(d['imminent']) - cap * 2}건은 관리 페이지에서 확인", S["c"]))

    story.append(_p("6. 후속 검토사항", S["h"]))
    if d["followups"]:
        rows = [[_p(h, S["cb"]) for h in ("우선", "사업명", "다음 행동", "권장 기한", "담당")]]
        for fu in d["followups"][:25]:
            rows.append([_p(fu["priority"], S["c"]), _p(fu["title"], S["c"]), _p(fu["action"], S["c"]),
                         _p(fu["due"], S["c"]), _p(fu["owner"], S["c"])])
        story.append(_table(rows, [W * 0.07, W * 0.38, W * 0.30, W * 0.13, W * 0.12], S["cb"]))
    else:
        story.append(_p("없음", S["b"]))
    if d["company_docs_missing"]:
        story.append(_p("회사 역량 판단: 근거 자료 미등록(" + ", ".join(d["company_docs_missing"]) + ")", S["c"]))

    story.append(_p("7. 출처(기관별 조회 시각·범위·오류)", S["h"]))
    rows = [[_p(h, S["cb"]) for h in ("출처", "연동 상태", "결과", "조회 범위", "조회 시각", "저장/수신", "오류")]]
    for s in d["sources"]:
        rows.append([_p(s["name"], S["c"]), _p(s["conn"], S["c"]), _p(s["label"], S["c"]),
                     _p(f"{s['from']} ~ {s['to']}", S["c"]), _p(s["at"], S["c"]), _p(f"{s['kept']}/{s['fetched']}", S["c"]),
                     _p(s["error"][:160], S["c"])])
    story.append(_table(rows, [W * 0.20, W * 0.12, W * 0.10, W * 0.18, W * 0.10, W * 0.08, W * 0.22], S["cb"]))
    story.append(Spacer(1, 3 * mm))
    story.append(_p("원문 링크는 각 기관 공식 누리집으로 연결됩니다.", S["c"]))

    def on_page(canvas, doc):
        canvas.saveState()
        canvas.setFont(f, 7.5)
        canvas.setFillColor(colors.HexColor("#666666"))
        canvas.drawString(15 * mm, 10 * mm, f"{d['company']} · 일일 사업공고 보고 · {d['day']}")
        canvas.drawRightString(A4[0] - 15 * mm, 10 * mm, f"{doc.page} 쪽")
        canvas.restoreState()

    tmp = path.with_suffix(".tmp.pdf")
    doc = SimpleDocTemplate(str(tmp), pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=14 * mm,
                            bottomMargin=16 * mm, title=f"일일 사업공고 보고 {d['day']}", author=d["company"])
    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)
    d["pdf_listed_titles"] = [x["title"] for x in d["top3"]] + [x["title"] for v in d["by_field"].values() for x in top(v)]
    os.replace(tmp, path)


def _key(s: str) -> str:
    """제목 대조용: 글꼴·추출 방식에 따라 달라지는 기호(·, 「」, 괄호 등)와 공백을 빼고 글자·숫자만 비교."""
    import unicodedata

    s = unicodedata.normalize("NFKC", s or "")
    return "".join(ch for ch in s if ch.isalnum())


def verify_pdf(path: Path, d) -> tuple[bool, str]:
    """저장 확인: 파일 열기, 한글 텍스트 추출, 글꼴 포함, 링크 개수, 사업명 잘림 여부."""
    from pypdf import PdfReader

    if not path.exists() or path.stat().st_size < 1000:
        return False, "PDF 파일이 없거나 비어 있음"
    rd = PdfReader(str(path))
    n = len(rd.pages)
    text = "".join(p.extract_text() or "" for p in rd.pages)
    flat = re.sub(r"\s+", "", text)
    flat_key = _key(text)
    problems = []
    for must in ("주식회사포드림", "보고일", "종합현황", "우선검토", "분야별신규", "변경", "마감임박", "후속검토사항", "출처"):
        if must not in flat:
            problems.append(f"'{must}' 없음")
    embedded = False
    links = 0
    for p in rd.pages:
        res = p.get("/Resources") or {}
        fonts = res.get("/Font") or {}
        for _k, fo in fonts.items():
            fo = fo.get_object()
            for df in fo.get("/DescendantFonts", []) or [fo]:
                fd = df.get_object().get("/FontDescriptor")
                if fd and fd.get_object().get("/FontFile2"):
                    embedded = True
        for a in p.get("/Annots", []) or []:
            a = a.get_object()
            if a.get("/Subtype") == "/Link" and a.get("/A") and a["/A"].get("/URI"):
                links += 1
    if not embedded:
        problems.append("한글 글꼴 미포함")
    titles = d.get("pdf_listed_titles") or [x["title"] for x in d["top3"]]
    cut = [t for t in titles if _key(t) not in flat_key]
    if cut:
        problems.append(f"사업명 누락·잘림 {len(cut)}건(예: {cut[0][:30]})")
    expected_links = len({x["url"] for x in d["top3"] + [x for v in d["by_field"].values() for x in v] if x["url"]})
    if expected_links and links == 0:
        problems.append("클릭 가능한 원문 링크 없음")
    detail = f"{n}쪽, 한글 글꼴 포함={'예' if embedded else '아니오'}, 원문 링크 {links}개"
    if problems:
        return False, detail + " / 문제: " + "; ".join(problems)
    return True, detail + f", 저장 확인: {path.name}"

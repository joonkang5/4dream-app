"""일일 보고 데이터 구성과 Markdown·카카오톡·관리 페이지(HTML) 게시."""
from __future__ import annotations

import html
import json
from collections import OrderedDict
from pathlib import Path

from .classify import FIELDS
from .db import get_setting
from .runner_labels import SR_LABEL
from .sources import CATALOG, IMPLEMENTED
from .store import days_left, effective_status
from .timeutil import fmt_kst, iso, now_kst, parse_iso, ymd

PRI_ORDER = {"P1": 0, "P2": 1, "P3": 2, "보류": 3, "제외": 4, None: 5}
CHATGPT_RESULT = "이 PC에 저장 완료"
CHATGPT_REASON = "PC 웹사이트(http://127.0.0.1:8770)에서 더 편하게 볼 수 있습니다."


def pdf_name(cfg, d: str) -> str:
    return f"{cfg.get('report_author')}_{d}_일일사업공고보고_포드림.pdf"


def _source_meta():
    meta = {c.id: (c.name, c.status) for c in IMPLEMENTED}
    meta.update({c.id: (c.name, c.status) for c in CATALOG})
    return meta


def _deadline_label(n) -> str:
    if n["stage"] == "사전규격":
        return f"의견제출 {fmt_kst(n['opinion_deadline_at'])}"
    if n["stage"] == "발주계획":
        return f"발주예정 {n['planned_period'] or '확인 필요'}"
    return f"마감 {fmt_kst(n['deadline_at'])}"


def _budget_label(n) -> str:
    parts = []
    for k, lab in (("budget_total", "총사업비/배정예산"), ("budget_annual", "연차예산"), ("est_price", "추정가격"), ("gov_grant", "정부지원금")):
        if n[k]:
            parts.append(f"{lab} {n[k]}")
    if n["vat_included"]:
        parts.append(n["vat_included"])
    return " · ".join(parts) if parts else "확인 필요"


def notice_dict(n, notes, now) -> dict:
    un = notes.get(n["id"])
    try:
        acts = json.loads(n["next_actions_json"] or "[]")
    except ValueError:
        acts = []
    try:
        elig = json.loads(n["eligibility_json"] or "{}")
    except ValueError:
        elig = {}
    dl = days_left(n, now)
    return {
        "id": n["id"], "title": n["title"], "org": n["org"] or n["publisher"] or "확인 필요", "stage": n["stage"],
        "fields": [f for f in (n["fields"] or "").split(",") if f], "notice_no": n["notice_no"] or "",
        "notice_ord": n["notice_ord"] or "", "posted": fmt_kst(n["posted_at"]), "first_seen": fmt_kst(n["first_seen_at"]),
        "last_checked": fmt_kst(n["last_checked_at"]), "deadline": _deadline_label(n), "deadline_at": n["deadline_at"],
        "opinion_deadline_at": n["opinion_deadline_at"], "planned_period": n["planned_period"] or "",
        "apply_period": n["apply_period"] or "", "days_left": None if dl is None else round(dl, 1),
        "budget": _budget_label(n), "budget_note": n["budget_note"] or "", "eligibility": elig,
        "tasks": n["tasks"] or "확인 필요", "url": n["url"] or "", "status": effective_status(n, now),
        "notice_kind": n["notice_kind"] or "", "priority": n["priority"] or "", "priority_reason": n["priority_reason"] or "",
        "fit": n["fit_tech"] or "", "fit_reason": n["fit_reason"] or "", "elig": n["elig_status"] or "",
        "elig_reason": n["elig_reason"] or "", "actions": acts, "verify": n["verify_status"] or "",
        "verify_note": n["verify_note"] or "", "is_watch": bool(n["is_watch"]), "group_id": n["group_id"],
        "source_id": n["source_id"],
        "owner": (un["owner"] if un else "") or "", "memo": (un["memo"] if un else "") or "",
        "decision": (un["decision"] if un else "") or "", "done": (un["done"] if un else "") or "",
        "elig_override": (un["elig_override"] if un else "") or "",
    }


def build_report_data(cfg, con, run_id: int, now=None) -> dict:
    now = now or now_kst()
    d = ymd(now)
    day = now.strftime("%Y-%m-%d")
    notes = {r["notice_id"]: r for r in con.execute("SELECT * FROM user_notes")}
    rows = con.execute("SELECT * FROM notices").fetchall()
    allnd = {n["id"]: notice_dict(n, notes, now) for n in rows}
    new_ids = [n["id"] for n in rows if (n["first_seen_at"] or "")[:10] == day]
    ch_rows = con.execute("SELECT * FROM notice_changes WHERE substr(checked_at,1,10)=? ORDER BY id", (day,)).fetchall()
    changes = OrderedDict()
    for c in ch_rows:
        changes.setdefault(c["notice_id"], []).append({
            "field": c["field"], "old": c["old_value"], "new": c["new_value"], "type": c["change_type"],
            "at": fmt_kst(c["checked_at"])})
    changed = [dict(allnd[i], changes=v) for i, v in changes.items() if i in allnd and i not in new_ids]
    open_items = [x for x in allnd.values() if x["status"] in ("진행", "계획")]
    imminent = sorted([x for x in open_items if x["days_left"] is not None and 0 <= x["days_left"] <= 3],
                      key=lambda x: x["days_left"])
    pri = sorted([x for x in open_items if x["priority"] in ("P1", "P2", "P3")],
                 key=lambda x: (PRI_ORDER.get(x["priority"], 9), x["days_left"] if x["days_left"] is not None else 999))
    top3 = [x for x in pri if x["priority"] in ("P1", "P2")][:3] or pri[:3]
    by_field = OrderedDict((f, []) for f in FIELDS)
    for i in new_ids:
        for f in allnd[i]["fields"] or ["기타"]:
            by_field.setdefault(f, []).append(allnd[i])
    meta = _source_meta()
    srs = []
    for s in con.execute("SELECT * FROM source_runs WHERE run_id=? ORDER BY rowid", (run_id,)):
        name, conn = meta.get(s["source_id"], (s["source_id"], "테스트 샘플" if cfg.sample else ""))
        st = con.execute("SELECT last_complete_to FROM source_state WHERE source_id=?", (s["source_id"],)).fetchone()
        srs.append({
            "id": s["source_id"], "name": name, "conn": conn, "status": s["status"], "label": SR_LABEL.get(s["status"], s["status"]),
            "from": fmt_kst(s["query_from"]) if s["query_from"] else "-", "to": fmt_kst(s["query_to"]) if s["query_to"] else "-",
            "at": fmt_kst(s["finished_at"]) if s["finished_at"] else "-", "pages": s["pages_read"] or 0,
            "fetched": s["fetched"] or 0, "kept": s["kept"] or 0, "error": s["error"] or "",
            "last_complete": fmt_kst(st["last_complete_to"]) if st and st["last_complete_to"] else "없음",
        })
    tried = [s for s in srs if s["status"] in ("success", "partial", "failed", "key_missing")]
    ok_src = [s for s in srs if s["status"] in ("success", "partial")]
    determinate = bool(ok_src)
    if not determinate:
        det_note = "전 기관 조회 실패 · 결과 미확정(신규 여부 판단 불가)"
    elif len(ok_src) < len(tried) or any(s["status"] == "partial" for s in ok_src):
        det_note = f"일부 기관만 조회됨({len(ok_src)}/{len(tried)}) · 미조회 기관 결과는 미확정"
    else:
        det_note = "조회 대상 기관 모두 조회 완료"
    watch = [x for x in allnd.values() if x["is_watch"]]
    followups = []
    for x in pri[:15]:
        for a in x["actions"]:
            followups.append({"title": x["title"], "priority": x["priority"], "action": a["action"], "due": a["due"],
                              "owner": x["owner"] or "미정", "decision": x["decision"] or "미정"})
    rd = cfg.reports_dir / d
    rd.mkdir(parents=True, exist_ok=True)
    data = {
        "date": d, "day": day, "generated_at": fmt_kst(now), "run_id": run_id, "sample": cfg.sample,
        "company": cfg.get("company_name"), "author": cfg.get("report_author"),
        "new": [allnd[i] for i in new_ids], "changed": changed, "imminent": imminent, "priority": pri,
        "top3": top3, "by_field": {k: v for k, v in by_field.items() if v}, "sources": srs,
        "determinate": determinate, "det_note": det_note, "watch": watch, "followups": followups,
        "all": sorted(allnd.values(), key=lambda x: (PRI_ORDER.get(x["priority"], 9), x["days_left"] if x["days_left"] is not None else 999)),
        "report_dir": str(rd), "pdf_path": str(rd / pdf_name(cfg, d)),
        "md_path": str(rd / f"일일보고_{d}.md"), "kakao_path": str(rd / f"공유요약_{d}.txt"),
        "fulltext_path": str(rd / f"보고서_전문_{d}.txt"), "company_docs_missing": _docs_missing(cfg),
        "history": [dict(r) for r in con.execute("SELECT * FROM reports ORDER BY report_date DESC LIMIT 60")],
    }
    data["exec"] = exec_summary(data)
    data["kakao"] = kakao_text(data)
    return data


def _docs_missing(cfg):
    folder = cfg.company_docs_dir()
    from .fit import is_unfilled_template

    return [n for n in cfg.get("company_docs") if not folder or not (folder / n).exists()
            or is_unfilled_template((folder / n).read_text(encoding="utf-8-sig", errors="replace"))]


def exec_summary(d) -> list[str]:
    lines = []
    tag = "[테스트 샘플] " if d["sample"] else ""
    if not d["determinate"]:
        lines.append(f"{tag}{d['day']} 공고 조회: {d['det_note']}.")
    else:
        lines.append(f"{tag}{d['day']} 신규 {len(d['new'])}건 · 변경 {len(d['changed'])}건 · 마감 임박(3일 이내) {len(d['imminent'])}건 ({d['det_note']}).")
    if d["top3"]:
        for i, x in enumerate(d["top3"], 1):
            lines.append(f"{i}) [{x['priority']}] {x['title']} — {x['org']}, {x['deadline']} / 선정 이유: {x['priority_reason']}")
    else:
        lines.append("우선검토 대상 없음.")
    if d["company_docs_missing"]:
        lines.append("대응 방향: 회사 역량 자료가 등록되지 않아(근거 자료 미등록) 기술 적합도는 판단하지 않았고, 우선순위는 마감·관심사업 기준입니다.")
    else:
        lines.append("대응 방향: P1은 자격·공동수급 확인 후 즉시 참여 결정, P2는 제안 준비 착수 여부 검토, P3는 원문 확인 후 판단.")
    dec = [x for x in d["top3"] if not x["decision"]]
    if dec:
        lines.append("오늘 필요한 결정: " + "; ".join(f"'{x['title'][:30]}' 참여 여부" for x in dec[:3]) + ".")
    else:
        lines.append("오늘 필요한 결정: 없음.")
    fail = [s for s in d["sources"] if s["status"] in ("failed", "key_missing", "partial")]
    if fail:
        lines.append("조회 이상: " + ", ".join(f"{s['name']}({s['label']})" for s in fail[:4]) + (" 외" if len(fail) > 4 else "") + ".")
    return lines[:10]


def kakao_text(d) -> str:
    out = [f"[{d['company']}] 일일 사업공고 보고 {d['day']}" + (" (테스트 샘플)" if d["sample"] else "")]
    out += d["exec"]
    if d["imminent"]:
        out.append("■ 마감 임박")
        out += [f"- {x['title'][:40]} ({x['deadline']})" for x in d["imminent"][:5]]
    out.append("※ PDF·원문 링크는 관리 페이지에서 확인")
    return "\n".join(out)


# ---------------------------------------------------------------- Markdown
def _md_esc(s: str) -> str:
    return (s or "").replace("|", "／").replace("\n", " ")


def build_markdown(cfg, d, pdf_ok) -> str:
    L = []
    if d["sample"]:
        L.append("> ⚠ 테스트 샘플 실행 결과입니다. 실제 공고가 아닙니다.\n")
    L.append(f"# {d['company']} 일일 사업공고 보고 ({d['day']})\n")
    L.append(f"- 생성 시각(KST): {d['generated_at']} · 실행 #{d['run_id']}")
    L.append(f"- 페이지 게시 결과: {CHATGPT_RESULT}")
    if pdf_ok is True:
        L.append(f"- PDF: [{Path(d['pdf_path']).name}](<{Path(d['pdf_path']).name}>) (이 PC의 로컬 파일 · 공유 링크 아님)")
    elif pdf_ok is False:
        L.append(f"- PDF: 생성 실패 — 텍스트 전문 `{Path(d['fulltext_path']).name}` 참고")
    else:
        L.append("- PDF: 생성 중")
    L.append("\n## 최신 일일 핵심 요약\n")
    L += [f"- {x}" for x in d["exec"]]
    L.append("\n## 우선검토\n")
    if d["top3"]:
        for x in d["top3"]:
            L.append(f"### [{x['priority']}] {x['title']}")
            L.append(f"- 기관: {x['org']} · 단계: {x['stage']} · {x['deadline']} · 사업비: {x['budget']}")
            L.append(f"- 선정 이유: {x['priority_reason']}")
            L.append(f"- 기술 적합도: {x['fit']} — {x['fit_reason']}")
            L.append(f"- 참여 자격: {x['elig']} — {x['elig_reason']}")
            L.append("- 다음 행동: " + "; ".join(f"{a['action']}(권장 기한 {a['due']})" for a in x["actions"]))
            L.append(f"- 원문: {x['url'] or '확인 필요'}\n")
    else:
        L.append("없음\n")
    L.append("## 누적 공고 관리대장 (진행 중 상위 30건)\n")
    L.append("| 우선 | 사업명 | 기관 | 단계 | 기한 | 상태 | 담당 | 참여결정 |")
    L.append("|---|---|---|---|---|---|---|---|")
    for x in [y for y in d["all"] if y["status"] in ("진행", "계획")][:30]:
        t = f"[{_md_esc(x['title'])}]({x['url']})" if x["url"] else _md_esc(x["title"])
        L.append(f"| {x['priority']} | {t} | {_md_esc(x['org'])} | {x['stage']} | {x['deadline']} | {x['status']} | {_md_esc(x['owner']) or '-'} | {_md_esc(x['decision']) or '-'} |")
    L.append("\n## 변경 공고\n")
    if d["changed"]:
        for x in d["changed"]:
            L.append(f"- {x['title']} ({x['org']})")
            for c in x["changes"]:
                L.append(f"  - {c['type']}: {c['field']} `{c['old'] or '-'}` → `{c['new'] or '-'}` (확인 {c['at']})")
    else:
        L.append("없음" if d["determinate"] else "결과 미확정")
    L.append("\n## 후속 대응 관리\n")
    for f in d["followups"][:20]:
        L.append(f"- [{f['priority']}] {f['title'][:40]} — {f['action']} (권장 기한 {f['due']}, 담당 {f['owner']})")
    if not d["followups"]:
        L.append("없음")
    L.append("\n## 일일 보고 이력\n")
    for h in d["history"][:14]:
        L.append(f"- {h['report_date']}: PDF {'생성' if h['pdf_ok'] else '실패/없음'}")
    L.append("\n## 기관별 조회 결과\n")
    L.append("| 출처 | 연동 상태 | 결과 | 조회 범위 | 조회 시각 | 건수 | 오류 |")
    L.append("|---|---|---|---|---|---|---|")
    for s in d["sources"]:
        L.append(f"| {s['name']} | {s['conn']} | {s['label']} | {s['from']} ~ {s['to']} | {s['at']} | {s['kept']}/{s['fetched']} | {_md_esc(s['error'])[:80]} |")
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------- HTML 관리 페이지
def _e(s):
    return html.escape(str(s or ""))


def build_management_html(cfg, d, pdf_ok) -> str:
    items = json.dumps(d["all"], ensure_ascii=False).replace("</", "<\\/")
    fields = json.dumps(list(FIELDS.keys()), ensure_ascii=False)
    rel_pdf = Path(d["pdf_path"]).relative_to(cfg.output_dir).as_posix() if pdf_ok else None
    hist = "".join(
        f"<li>{_e(h['report_date'])}: "
        + (f"<a href=\"reports/{_e(h['report_date'])}/{_e(Path(h['pdf_path']).name)}\">PDF</a>" if h["pdf_ok"] else "PDF 없음")
        + f" · <a href=\"reports/{_e(h['report_date'])}/{_e(Path(h['md_path']).name)}\">Markdown</a></li>"
        for h in d["history"] if h.get("md_path"))
    src_rows = "".join(
        f"<tr><td>{_e(s['name'])}</td><td>{_e(s['conn'])}</td><td class='st-{_e(s['status'])}'>{_e(s['label'])}</td>"
        f"<td>{_e(s['from'])} ~ {_e(s['to'])}</td><td>{_e(s['at'])}</td><td>{s['kept']}/{s['fetched']}</td>"
        f"<td>{_e(s['last_complete'])}</td><td class='err'>{_e(s['error'])}</td></tr>" for s in d["sources"])
    exec_html = "".join(f"<li>{_e(x)}</li>" for x in d["exec"])
    banner = "<div class='sample'>⚠ 테스트 샘플 실행 결과입니다. 실제 공고가 아닙니다.</div>" if d["sample"] else ""
    pdf_html = (f"<a href='{_e(rel_pdf)}'>{_e(Path(d['pdf_path']).name)}</a> <small>(이 PC의 로컬 파일 · 공유 링크 아님)</small>"
                if pdf_ok else ("생성 실패 — 텍스트 전문 참고" if pdf_ok is False else "생성 중"))
    return f"""<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>포드림 사업공고 관리 페이지</title>
<style>
body{{font-family:'Malgun Gothic','맑은 고딕','Apple SD Gothic Neo',sans-serif;margin:0;background:#f5f6f8;color:#1d2430}}
header{{background:#1f3b5b;color:#fff;padding:14px 22px}} header h1{{margin:0;font-size:20px}}
main{{padding:16px 22px}} section{{background:#fff;border-radius:8px;padding:14px 18px;margin-bottom:14px;box-shadow:0 1px 2px #0001}}
h2{{font-size:16px;margin:0 0 10px}} table{{border-collapse:collapse;width:100%;font-size:13px}}
th,td{{border-bottom:1px solid #e3e6ea;padding:6px 6px;text-align:left;vertical-align:top}} th{{background:#f0f2f5;position:sticky;top:0}}
.pub{{display:inline-block;background:#fff3cd;color:#6b4e00;border-radius:4px;padding:2px 8px;font-weight:bold}}
.sample{{background:#ffe0e0;color:#900;padding:8px 12px;font-weight:bold}}
.P1{{color:#fff;background:#c62828;border-radius:3px;padding:1px 5px}} .P2{{color:#fff;background:#ef6c00;border-radius:3px;padding:1px 5px}}
.P3{{color:#fff;background:#546e7a;border-radius:3px;padding:1px 5px}} .제외,.보류{{color:#555;background:#ddd;border-radius:3px;padding:1px 5px}}
.filters input,.filters select{{padding:5px;margin-right:6px;font-size:13px}} .err{{color:#a00;font-size:12px;max-width:340px}}
.st-success{{color:#1b5e20}} .st-partial{{color:#e65100}} .st-failed,.st-key_missing{{color:#b71c1c}} .st-not_implemented,.st-restricted{{color:#777}}
details{{font-size:12px;color:#333}} .watch{{background:#e8f4ff}} small{{color:#666}}
</style></head><body>
<header><h1>포드림 사업공고 모니터링 — 관리 페이지</h1><div>{_e(d['company'])} · 마지막 갱신 {_e(d['generated_at'])} (KST)</div></header>
{banner}<main>
<section><h2>저장 결과</h2><span class="pub">{_e(CHATGPT_RESULT)}</span> <small>{_e(CHATGPT_REASON)}</small>
<div style="margin-top:8px">오늘 보고 PDF: {pdf_html} · Markdown: <a href="reports/{_e(d['date'])}/{_e(Path(d['md_path']).name)}">{_e(Path(d['md_path']).name)}</a>
 · <a href="상태.html">실행 상태 화면</a></div></section>
<section><h2>최신 일일 핵심 요약 ({_e(d['day'])})</h2><ol>{exec_html}</ol>
<details><summary>공유용 요약 (메신저·메일에 붙여넣기)</summary><textarea id="kakao" style="width:100%;height:160px">{_e(d['kakao'])}</textarea>
<button onclick="navigator.clipboard.writeText(document.getElementById('kakao').value);this.textContent='복사됨'">복사</button></details></section>
<section><h2>누적 공고 관리대장</h2>
<div class="filters">검색 <input id="q" placeholder="사업명·기관·과업"> 분야 <select id="f"><option value="">전체</option></select>
우선순위 <select id="p"><option value="">전체</option><option>P1</option><option>P2</option><option>P3</option><option>보류</option><option>제외</option></select>
마감 <select id="d"><option value="">전체</option><option value="3">3일 이내</option><option value="7">7일 이내</option><option value="open" selected>진행·계획만</option><option value="closed">마감·취소</option></select>
단계 <select id="s"><option value="">전체</option><option>발주계획</option><option>사전규격</option><option>입찰공고</option><option>정부지원사업</option><option>R&amp;D공고</option></select>
<span id="cnt"></span></div>
<div style="max-height:70vh;overflow:auto"><table><thead><tr><th>우선</th><th>사업명 / 근거</th><th>기관</th><th>단계·분야</th><th>기한</th><th>사업비</th><th>적합도·자격</th><th>상태</th><th>담당·메모·결정</th></tr></thead><tbody id="tb"></tbody></table></div>
<small>담당자·메모·참여 결정은 <b>사용자입력.csv</b>(output 폴더)에서 입력하면 다음 실행 때 반영됩니다. 자동 수집은 이 값을 덮어쓰지 않습니다.</small></section>
<section><h2>기관별 조회 결과 (이번 실행)</h2><table><tr><th>출처</th><th>연동 상태</th><th>결과</th><th>조회 범위</th><th>조회 시각</th><th>저장/수신</th><th>마지막 완전 수집</th><th>오류</th></tr>{src_rows}</table>
<small>'구현 대기'·'접근 제한'·'인증키 없음' 출처는 조회 성공으로 집계하지 않습니다.</small></section>
<section><h2>일일 보고 이력</h2><ul>{hist}</ul></section>
</main>
<script>
const ITEMS={items}; const FIELDS={fields};
const fsel=document.getElementById('f'); FIELDS.forEach(x=>{{const o=document.createElement('option');o.textContent=x;fsel.appendChild(o)}});
function esc(s){{return String(s??'').replace(/[&<>"]/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}}[c]))}}
function render(){{
 const q=document.getElementById('q').value.trim().toLowerCase(), f=fsel.value, p=document.getElementById('p').value,
       d=document.getElementById('d').value, s=document.getElementById('s').value;
 let n=0; const rows=[];
 for(const x of ITEMS){{
  const hay=(x.title+' '+x.org+' '+x.tasks+' '+x.notice_no).toLowerCase();
  if(q && !hay.includes(q)) continue; if(f && !x.fields.includes(f)) continue; if(p && x.priority!==p) continue; if(s && x.stage!==s) continue;
  const open=(x.status==='진행'||x.status==='계획');
  if(d==='open' && !open) continue; if(d==='closed' && open) continue;
  if((d==='3'||d==='7') && !(open && x.days_left!==null && x.days_left>=0 && x.days_left<=Number(d))) continue;
  n++;
  const link=x.url?`<a href="${{esc(x.url)}}" target="_blank" rel="noopener">${{esc(x.title)}}</a>`:esc(x.title)+' <small>(원문 링크 확인 필요)</small>';
  const acts=(x.actions||[]).map(a=>`${{esc(a.action)}}(~${{esc(a.due)}})`).join('<br>');
  rows.push(`<tr class="${{x.is_watch?'watch':''}}"><td><span class="${{esc(x.priority)}}">${{esc(x.priority)}}</span></td>
  <td>${{x.is_watch?'<b>[관심사업]</b> ':''}}${{link}}<details><summary>근거·다음 행동</summary>우선순위: ${{esc(x.priority_reason)}}<br>다음 행동: ${{acts||'-'}}<br>과업: ${{esc(x.tasks)}}<br>공고번호: ${{esc(x.notice_no)}} ${{esc(x.notice_ord)}} · 게시 ${{esc(x.posted)}} · 최초 발견 ${{esc(x.first_seen)}} · 최종 확인 ${{esc(x.last_checked)}}<br>원문 검증: ${{esc(x.verify)}} ${{esc(x.verify_note)}}<br>참여 자격 조건: ${{esc(Object.entries(x.eligibility).map(e=>e.join(': ')).join(' / '))}}</details></td>
  <td>${{esc(x.org)}}</td><td>${{esc(x.stage)}}<br><small>${{esc(x.fields.join(', '))}}</small></td><td>${{esc(x.deadline)}}${{x.days_left!==null&&open?`<br><small>D-${{Math.max(0,Math.floor(x.days_left))}}</small>`:''}}</td>
  <td><small>${{esc(x.budget)}}</small></td><td>기술: ${{esc(x.fit)}}<br>자격: ${{esc(x.elig)}}<details><summary>근거</summary>${{esc(x.fit_reason)}}<br>${{esc(x.elig_reason)}}</details></td>
  <td>${{esc(x.status)}}<br><small>${{esc(x.notice_kind)}}</small></td><td><small>담당: ${{esc(x.owner||'미정')}}<br>결정: ${{esc(x.decision||'미정')}}<br>${{esc(x.memo)}}</small></td></tr>`);
 }}
 document.getElementById('tb').innerHTML=rows.join(''); document.getElementById('cnt').textContent=n+'건';
}}
['q','f','p','d','s'].forEach(id=>document.getElementById(id).addEventListener('input',render)); render();
</script></body></html>"""


def publish_pages(cfg, con, d, pdf_ok=None) -> str:
    md = build_markdown(cfg, d, pdf_ok)
    Path(d["md_path"]).write_text(md, encoding="utf-8-sig")
    Path(d["kakao_path"]).write_text(d["kakao"], encoding="utf-8-sig")
    con.execute("INSERT INTO reports(report_date,last_run_id,md_path,kakao_path,pdf_path,updated_at) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(report_date) DO UPDATE SET last_run_id=excluded.last_run_id, md_path=excluded.md_path, "
                "kakao_path=excluded.kakao_path, updated_at=excluded.updated_at",
                (d["date"], d["run_id"], d["md_path"], d["kakao_path"], d["pdf_path"], iso(now_kst())))
    if pdf_ok is not None:
        con.execute("UPDATE reports SET pdf_ok=? WHERE report_date=?", (1 if pdf_ok else 0, d["date"]))
    con.commit()
    d["history"] = [dict(r) for r in con.execute("SELECT * FROM reports ORDER BY report_date DESC LIMIT 60")]
    page = build_management_html(cfg, d, pdf_ok)
    (cfg.output_dir / "관리페이지.html").write_text(page, encoding="utf-8")
    from .usernotes import export_user_csv

    export_user_csv(cfg, con)
    return f"{CHATGPT_RESULT} (관리페이지.html, 일일보고_{d['date']}.md, 공유요약_{d['date']}.txt)"


def publish_pdf(cfg, con, d) -> tuple[bool, str]:
    from .report_pdf import build_pdf, verify_pdf

    pdf = Path(d["pdf_path"])
    try:
        build_pdf(cfg, d, pdf)
        ok, detail = verify_pdf(pdf, d)
    except Exception as e:  # noqa: BLE001
        ok, detail = False, f"{type(e).__name__}: {e}"
    if not ok:
        full = build_markdown(cfg, d, False)
        Path(d["fulltext_path"]).write_text(f"[PDF 생성 실패]\n오류: {detail}\n\n{full}", encoding="utf-8-sig")
        con.execute("UPDATE reports SET pdf_ok=0, pdf_error=?, fulltext_path=? WHERE report_date=?", (detail, d["fulltext_path"], d["date"]))
    else:
        con.execute("UPDATE reports SET pdf_ok=1, pdf_error=NULL, pdf_path=? WHERE report_date=?", (str(pdf), d["date"]))
    con.commit()
    return ok, detail

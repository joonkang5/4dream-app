"""'최근 실행 결과 보기' 화면(상태.html)과 콘솔 요약."""
from __future__ import annotations

import html
from datetime import timedelta
from pathlib import Path

from .lock import RunLock
from .runner_labels import SR_LABEL
from .scheduler import TASK_DAILY, TASK_ONCE, query_task, schedule_state
from .timeutil import fmt_kst, now_kst, parse_iso

RUN_STATUS = {"success": "성공", "partial": "부분 성공", "failed": "실패", "running": "실행 중",
              "interrupted": "중단됨", "skipped": "중복 실행 방지로 건너뜀"}
TRIGGER = {"scheduled": "매일 예약", "once-test": "일회성 예약 테스트", "manual": "수동(지금 실행)", "sample": "샘플 테스트"}
GRACE = timedelta(minutes=10)
TS_GUIDE = ("Windows 작업 스케줄러의 마지막 실행 결과 확인: 시작 메뉴에서 '작업 스케줄러' 실행 → 왼쪽 '작업 스케줄러 라이브러리' → "
            f"'{TASK_DAILY}'(또는 '{TASK_ONCE}') 선택 → 가운데 목록의 '마지막 실행 시간'·'마지막 실행 결과' 열 확인. "
            "0x0은 정상, 0x41303은 아직 실행된 적 없음, 0x1은 오류로 종료입니다. 아래쪽 '기록' 탭에서 시작 실패 사유도 볼 수 있습니다. "
            f"명령으로는: schtasks /query /tn {TASK_DAILY} /v /fo list")


def collect_status(cfg, con, now=None, query_scheduler=True) -> dict:
    now = now or now_kst()
    runs = con.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 20").fetchall()
    real = [r for r in runs if r["status"] != "skipped"]
    last = real[0] if real else None
    lock = RunLock(cfg.lock_path)
    running_now = False
    if last and last["status"] == "running":
        if lock.acquire():
            lock.release()
        else:
            running_now = True
    sched = schedule_state(con, now)
    tasks = {}
    if query_scheduler:
        for name in (TASK_DAILY, TASK_ONCE):
            q = query_task(name)
            if q:
                tasks[name] = q
    nxt = sched["next"]
    for q in tasks.values():
        if q.get("registered") and q.get("next_run") and (nxt is None or q["next_run"] < nxt):
            nxt = q["next_run"]
    warnings = []
    for label, exp in sched["expected_recent"]:
        if now < exp + GRACE:
            continue
        started = [r for r in runs if (parse_iso(r["started_at"]) or now) >= exp - timedelta(minutes=1)
                   and r["trigger"] in ("scheduled", "once-test")]
        if not started:
            warnings.append(f"예약 시각 경과 · 시작 기록 없음 ({label} {fmt_kst(exp)})")
    finished = next((r for r in runs if r["finished_at"] and r["status"] in ("success", "partial", "failed")), None)
    rep = con.execute("SELECT * FROM reports WHERE pdf_ok=1 ORDER BY report_date DESC LIMIT 1").fetchone()
    stages = con.execute("SELECT * FROM run_stages WHERE run_id=? ORDER BY rowid", (last["id"],)).fetchall() if last else []
    srcs = con.execute("SELECT * FROM source_runs WHERE run_id=? ORDER BY rowid", (last["id"],)).fetchall() if last else []
    interrupted = [r for r in runs if r["status"] == "interrupted"]
    cur_stage = None
    if running_now:
        cur_stage = last["current_stage"]
    elif last and last["status"] == "running":
        cur_stage = f"{last['current_stage']} (프로세스 없음 — 중단된 것으로 보임, 다음 실행 때 '중단됨'으로 기록)"
    return {
        "now": now, "sample": cfg.sample, "next": nxt, "sched": sched, "tasks": tasks, "warnings": warnings,
        "last": last, "running_now": running_now, "current_stage": cur_stage, "finished": finished, "report": rep,
        "stages": stages, "sources": srcs, "runs": runs, "interrupted": interrupted,
    }


def _e(s):
    return html.escape(str(s if s is not None else ""))


def status_text(s) -> str:
    L = [("[테스트 샘플 모드] " if s["sample"] else "") + "포드림 사업공고 모니터링 상태 (" + fmt_kst(s["now"]) + " KST)"]
    L.append(f"- 다음 예약 시각: {fmt_kst(s['next']) if s['next'] else '예약 없음'}")
    last = s["last"]
    L.append(f"- 마지막 실제 시작: {fmt_kst(last['started_at']) + ' (' + TRIGGER.get(last['trigger'], last['trigger']) + ')' if last else '기록 없음'}")
    L.append(f"- 현재 처리 단계: {s['current_stage'] or '실행 중 아님'}")
    f = s["finished"]
    L.append(f"- 마지막 완료: {fmt_kst(f['finished_at']) + ' · ' + RUN_STATUS.get(f['status'], f['status']) if f else '기록 없음'}")
    L.append(f"- 마지막 성공 보고서: {s['report']['pdf_path'] if s['report'] else '없음'}")
    for w in s["warnings"]:
        L.append(f"! {w}")
        L.append(f"  {TS_GUIDE}")
    for name, q in s["tasks"].items():
        if q.get("registered"):
            L.append(f"- 작업 스케줄러 {name}: 마지막 실행 {fmt_kst(q['last_run']) if q['last_run'] else '없음'}, 결과 {q['last_result_text']}")
    if s["stages"]:
        L.append("- 마지막 실행 단계: " + " / ".join(f"{x['stage']}={x['status']}" for x in s["stages"]))
    return "\n".join(L)


def write_status_page(cfg, con, now=None, query_scheduler=True) -> Path:
    s = collect_status(cfg, con, now, query_scheduler)
    last = s["last"]
    rep = s["report"]
    rep_link = "없음"
    if rep:
        p = Path(rep["pdf_path"])
        try:
            rel = p.relative_to(cfg.output_dir).as_posix()
        except ValueError:
            rel = p.as_uri()
        rep_link = f"<a href='{_e(rel)}'>{_e(p.name)}</a> <small>({_e(rep['report_date'])}, 이 PC의 로컬 파일)</small>"
    warn = "".join(f"<div class='warn'>⚠ {_e(w)}<br><small>{_e(TS_GUIDE)}</small></div>" for w in s["warnings"])
    tasks = "".join(
        f"<tr><td>{_e(n)}</td><td>{'등록됨' if q.get('registered') else '등록 안 됨'}</td><td>{_e(fmt_kst(q.get('next_run')) if q.get('next_run') else '-')}</td>"
        f"<td>{_e(fmt_kst(q.get('last_run')) if q.get('last_run') else '-')}</td><td>{_e(q.get('last_result_text', '-'))}</td></tr>"
        for n, q in s["tasks"].items())
    if not tasks:
        tasks = "<tr><td colspan=5>작업 스케줄러 조회 불가(Windows가 아니거나 조회 실패). 프로그램에 저장된 예약 정보만 표시합니다.</td></tr>"
    stages = "".join(f"<tr><td>{_e(x['stage'])}</td><td class='s-{_e(x['status'])}'>{_e(x['status'])}</td><td>{_e(x['detail'])}</td>"
                     f"<td>{_e(fmt_kst(x['started_at']))}</td><td>{_e(fmt_kst(x['finished_at']) if x['finished_at'] else '-')}</td></tr>" for x in s["stages"])
    srcs = "".join(f"<tr><td>{_e(x['source_id'])}</td><td>{_e(SR_LABEL.get(x['status'], x['status']))}</td>"
                   f"<td>{_e(fmt_kst(x['query_from']) if x['query_from'] else '-')} ~ {_e(fmt_kst(x['query_to']) if x['query_to'] else '-')}</td>"
                   f"<td>{x['kept'] or 0}/{x['fetched'] or 0}</td><td class='err'>{_e(x['error'])}</td></tr>" for x in s["sources"])
    runs = "".join(f"<tr><td>#{r['id']}</td><td>{_e(TRIGGER.get(r['trigger'], r['trigger']))}</td><td>{_e(fmt_kst(r['started_at']))}</td>"
                   f"<td>{_e(fmt_kst(r['finished_at']) if r['finished_at'] else '-')}</td><td>{_e(RUN_STATUS.get(r['status'], r['status']))}</td>"
                   f"<td>{_e(r['note'])}</td></tr>" for r in s["runs"])
    log_path = (cfg.log_dir / "fordream.log")
    refresh = "<meta http-equiv='refresh' content='20'>" if s["running_now"] else ""
    page = f"""<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8">{refresh}<title>포드림 모니터링 실행 상태</title>
<style>body{{font-family:'Malgun Gothic','맑은 고딕',sans-serif;margin:20px;background:#f5f6f8;color:#1d2430}}
section{{background:#fff;border-radius:8px;padding:14px 18px;margin-bottom:12px}} table{{border-collapse:collapse;width:100%;font-size:13px}}
th,td{{border-bottom:1px solid #e3e6ea;padding:5px;text-align:left;vertical-align:top}} th{{background:#f0f2f5}}
.kv td:first-child{{width:200px;font-weight:bold}} .warn{{background:#fff3cd;border:1px solid #e0b000;padding:10px;border-radius:6px;margin-bottom:10px}}
.err{{color:#a00;font-size:12px}} .s-실패{{color:#b71c1c}} .s-부분\\ 성공{{color:#e65100}} .s-성공{{color:#1b5e20}} .sample{{background:#ffe0e0;color:#900;padding:8px;font-weight:bold}}</style></head><body>
<h2>포드림 사업공고 모니터링 — 실행 상태</h2>
{"<div class='sample'>테스트 샘플 모드 화면입니다(실데이터 아님).</div>" if s['sample'] else ""}
<p>확인 시각: {_e(fmt_kst(s['now']))} (한국시간){' · 실행 중이므로 20초마다 새로고침' if s['running_now'] else ''}</p>
{warn}
<section><table class="kv">
<tr><td>다음 예약 시각</td><td>{_e(fmt_kst(s['next']) if s['next'] else '예약 없음')}</td></tr>
<tr><td>마지막 실제 시작 시각</td><td>{_e(fmt_kst(last['started_at']) + ' · ' + TRIGGER.get(last['trigger'], last['trigger']) if last else '기록 없음')}</td></tr>
<tr><td>현재 처리 단계</td><td>{_e(s['current_stage'] or '실행 중 아님')}</td></tr>
<tr><td>마지막 완료 시각</td><td>{_e(fmt_kst(s['finished']['finished_at']) + ' · ' + RUN_STATUS.get(s['finished']['status'], '') if s['finished'] else '기록 없음')}</td></tr>
<tr><td>마지막 성공한 보고서</td><td>{rep_link}</td></tr>
<tr><td>관리 페이지</td><td><a href="관리페이지.html">관리페이지.html</a> · 오류 로그: {_e(log_path)}</td></tr>
</table></section>
<section><h3>Windows 작업 스케줄러</h3><table><tr><th>작업</th><th>상태</th><th>다음 실행</th><th>마지막 실행</th><th>마지막 결과</th></tr>{tasks}</table></section>
<section><h3>마지막 실행 단계별 결과{(' (#' + str(last['id']) + ')') if last else ''}</h3><table><tr><th>단계</th><th>결과</th><th>내용·원인</th><th>시작</th><th>끝</th></tr>{stages}</table></section>
<section><h3>기관별 조회</h3><table><tr><th>출처</th><th>결과</th><th>조회 범위</th><th>저장/수신</th><th>오류</th></tr>{srcs}</table></section>
<section><h3>최근 실행 기록</h3><table><tr><th>번호</th><th>방식</th><th>시작</th><th>끝</th><th>결과</th><th>비고</th></tr>{runs}</table></section>
</body></html>"""
    out = cfg.output_dir / "상태.html"
    out.write_text(page, encoding="utf-8")
    return out

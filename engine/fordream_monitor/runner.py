"""한 번의 실행: 수집 → 원문 검증 → DB 저장 → 페이지 게시 → PDF 생성 → (설정 시) 알리미 앱 게시·알림."""
from __future__ import annotations

import json
import os
import socket
import traceback
from datetime import timedelta

from . import db as dbm
from .config import Config
from .fit import assess_eligibility, assess_fit, assess_priority, load_company_docs, next_actions
from .lock import RunLock
from .logutil import log, mask_secrets, setup_logging
from .sources import CATALOG, all_sources
from .sources.base import KeyMissing, SourceError
from .sources.sample import sample_sources
from .store import is_relevant, link_stages, prune_irrelevant, upsert
from .timeutil import iso, now_kst, parse_iso, ymd

STAGES = ["수집", "원문 검증", "DB 저장", "페이지 게시", "PDF 생성"]
OK, PARTIAL, FAIL, SKIP = "성공", "부분 성공", "실패", "건너뜀"

# source_runs.status 값
SR_SUCCESS, SR_PARTIAL, SR_FAILED = "success", "partial", "failed"
SR_KEY, SR_NOTIMPL, SR_RESTRICTED = "key_missing", "not_implemented", "restricted"
from .runner_labels import SR_LABEL  # noqa: E402


class Run:
    def __init__(self, cfg: Config, con, run_id: int):
        self.cfg, self.con, self.id = cfg, con, run_id

    def stage(self, name, status=None, detail=None, start=False):
        t = iso(now_kst())
        if start:
            self.con.execute("UPDATE runs SET current_stage=? WHERE id=?", (name, self.id))
            self.con.execute(
                "INSERT INTO run_stages(run_id,stage,status,detail,started_at) VALUES(?,?,?,?,?) "
                "ON CONFLICT(run_id,stage) DO UPDATE SET status=excluded.status, started_at=excluded.started_at",
                (self.id, name, "진행 중", None, t))
        else:
            self.con.execute("UPDATE run_stages SET status=?, detail=?, finished_at=? WHERE run_id=? AND stage=?",
                             (status, mask_secrets(detail or ""), t, self.id, name))
        self.con.commit()
        if start and name != "수집":
            log.info(f"  [{name}] 진행 중...")
        if not start:
            log.info(f"  [{name}] {status} {('- ' + detail) if detail else ''}")


def mark_interrupted(con):
    rows = con.execute("SELECT id, current_stage FROM runs WHERE status='running'").fetchall()
    for r in rows:
        con.execute("UPDATE runs SET status='interrupted', note=? WHERE id=?",
                    (f"완료 기록 없이 중단됨(마지막 단계: {r['current_stage'] or '시작 직후'}). 다음 실행에서 확인", r["id"]))
        con.execute("UPDATE run_stages SET status='중단', detail='실행이 중단되어 완료되지 않음' WHERE run_id=? AND status='진행 중'", (r["id"],))
    con.commit()
    return [r["id"] for r in rows]


def _window(con, cfg, source_id, now, is_api):
    st = con.execute("SELECT last_complete_to FROM source_state WHERE source_id=?", (source_id,)).fetchone()
    overlap = timedelta(days=int(cfg.get("overlap_days", 7)))
    if st and st["last_complete_to"]:
        return parse_iso(st["last_complete_to"]) - overlap, now, False
    first = int(cfg.get("first_run_days", 7))
    lookback = int(cfg.get("first_run_open_lookback_days", 30)) if is_api else first
    return now - timedelta(days=max(first, lookback)), now, True


def scheduled_time_for(cfg, when):
    """그날의 예약 시각(KST)."""
    hh, mm = (cfg.get("schedule_time_kst") or "07:00").split(":")
    return when.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)


def run(cfg: Config, trigger: str = "manual", only: list[str] | None = None, now=None, verbose=True,
        sources_override=None, scheduled_at=None) -> int:
    setup_logging(cfg.log_dir, verbose)
    con = dbm.connect(cfg.db_path)
    mode = "sample" if cfg.sample else "real"
    lock = RunLock(cfg.lock_path)
    started = now or now_kst()
    if not lock.acquire():
        con.execute("INSERT INTO runs(trigger,mode,started_at,finished_at,status,pid,host,note) VALUES(?,?,?,?,?,?,?,?)",
                    (trigger, mode, iso(started), iso(now_kst()), "skipped", os.getpid(), socket.gethostname(),
                     "다른 실행이 진행 중이어서 중복 실행을 막았습니다."))
        con.commit()
        log.info("다른 실행이 진행 중입니다. 중복 실행을 막기 위해 이번 실행은 건너뜁니다.")
        return 3
    try:
        interrupted = mark_interrupted(con)
        cur = con.execute(
            "INSERT INTO runs(trigger,mode,started_at,status,current_stage,pid,host,report_date,scheduled_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (trigger, mode, iso(started), "running", "시작", os.getpid(), socket.gethostname(), ymd(started),
             iso(scheduled_at) if scheduled_at else (iso(scheduled_time_for(cfg, started)) if trigger == "scheduled" else None)))
        con.commit()  # 실제 시작 직후 실행 기록 저장
        run_id = cur.lastrowid
        log.info(f"=== 실행 #{run_id} 시작 {iso(started)} ({'테스트 샘플' if cfg.sample else '실데이터'}, {trigger}) ===")
        if interrupted:
            log.info(f"이전 실행 {interrupted}이(가) 완료 기록 없이 중단되어 '중단됨'으로 표시했습니다.")
        r = Run(cfg, con, run_id)
        status = _execute(cfg, con, r, started, only, sources_override, trigger)
        con.execute("UPDATE runs SET status=?, finished_at=?, current_stage=? WHERE id=?",
                    (status, iso(now_kst()), "완료", run_id))
        con.commit()
        log.info(f"=== 실행 #{run_id} 종료: {status} ===")
        return 0 if status == "success" else (1 if status == "failed" else 2)
    except Exception as e:  # noqa: BLE001
        tb = mask_secrets(traceback.format_exc())
        log.error(f"실행 중 예외: {e}\n{tb}")
        con.execute("UPDATE runs SET status='failed', finished_at=?, note=? WHERE status='running' AND pid=?",
                    (iso(now_kst()), mask_secrets(str(e))[:500], os.getpid()))
        con.execute("UPDATE run_stages SET status='실패', detail=? WHERE status='진행 중'", (mask_secrets(str(e))[:500],))
        con.commit()
        return 1
    finally:
        try:
            from .status import write_status_page

            write_status_page(cfg, con)
        except Exception as e:  # noqa: BLE001
            log.error(f"상태 화면 생성 실패: {e}")
        lock.release()
        con.close()


def _execute(cfg, con, r: Run, now, only, sources_override, trigger="manual") -> str:
    # ---- 1. 수집 ---------------------------------------------------------
    r.stage("수집", start=True)
    sources = sources_override if sources_override is not None else (
        sample_sources(cfg) if cfg.sample else all_sources(cfg, only=only))
    collected = []  # (source, record)
    per_source = {}
    for src in sources:
        is_api = src.needs_key and getattr(src, 'open_lookback', True)
        since, until, first = _window(con, cfg, src.id, now, is_api)
        t0 = iso(now_kst())
        log.info(f"  → {src.name} 조회 중... (범위 {since:%m-%d %H:%M} ~ {until:%m-%d %H:%M})")
        st, err, res = None, None, None
        try:
            res = src.collect(since, until)
            st = {"success": SR_SUCCESS, "partial": SR_PARTIAL, "failed": SR_FAILED}[res.status]
            err = "; ".join(res.errors) or None
        except KeyMissing as e:
            st, err = SR_KEY, str(e)
        except (SourceError, Exception) as e:  # noqa: BLE001 - 한 기관 실패가 전체를 멈추지 않게
            st, err = SR_FAILED, f"{type(e).__name__}: {e}"
        recs = res.records if res else []
        if first and is_api:
            # 첫 실행: 최근 7일 게시분 + 현재 접수 중인 건만 남긴다
            cut = now - timedelta(days=int(cfg.get("first_run_days", 7)))
            recs = [x for x in recs if (parse_iso(x.posted_at) or now) >= cut
                    or (parse_iso(x.deadline_at or x.opinion_deadline_at) or cut) >= now]
        per_source[src.id] = {"status": st, "since": since, "until": until, "res": res, "count": len(recs)}
        con.execute(
            "INSERT OR REPLACE INTO source_runs(run_id,source_id,status,query_from,query_to,started_at,finished_at,pages_read,pages_failed,fetched,kept,error) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (r.id, src.id, st, iso(since), iso(until), t0, iso(now_kst()), res.pages_read if res else 0,
             res.pages_failed if res else 0, res.fetched if res else 0, None, mask_secrets(err or "")[:1000] or None))
        con.commit()
        log.info(f"  - {src.name}: {SR_LABEL[st]} ({len(recs)}건){' / ' + mask_secrets(err) if err else ''}")
        collected.extend((src, x) for x in recs)
    _https_evidence(con, per_source, now)
    if not cfg.sample:
        for c in CATALOG:
            con.execute("INSERT OR REPLACE INTO source_runs(run_id,source_id,status,error) VALUES(?,?,?,?)",
                        (r.id, c.id, SR_RESTRICTED if c.status == "접근 제한" else SR_NOTIMPL, c.note))
        con.commit()
    ok_n = sum(1 for v in per_source.values() if v["status"] == SR_SUCCESS)
    part_n = sum(1 for v in per_source.values() if v["status"] == SR_PARTIAL)
    tried = len(per_source)
    if ok_n == tried and tried:
        s1 = OK
    elif ok_n or part_n:
        s1 = PARTIAL
    else:
        s1 = FAIL
    r.stage("수집", s1, f"조회 완료 {ok_n}/{tried}개 출처, 일부 {part_n}개, 수집 {len(collected)}건")

    # ---- 2. 원문 검증 ----------------------------------------------------
    r.stage("원문 검증", start=True)
    vres = _verify(cfg, con, collected)
    r.stage("원문 검증", vres[0], vres[1])

    # ---- 3. DB 저장 ------------------------------------------------------
    r.stage("DB 저장", start=True)
    counts = {"new": 0, "changed": 0, "unchanged": 0, "merged": 0, "skipped": 0}
    kept_by_source = {}
    try:
        pruned = prune_irrelevant(con)
        for src, rec in collected:
            nid, outcome = upsert(con, rec, r.id, now)
            counts[outcome] += 1
            if nid:
                kept_by_source[src.id] = kept_by_source.get(src.id, 0) + 1
                v = rec.raw.get("_verify") if isinstance(rec.raw, dict) else None
                if v:
                    con.execute("UPDATE notices SET verify_status=?, verify_note=?, verified_at=? WHERE id=?",
                                (v[0], v[1], v[2], nid))
        for sid, kept in kept_by_source.items():
            con.execute("UPDATE source_runs SET kept=? WHERE run_id=? AND source_id=?", (kept, r.id, sid))
        # 완전 수집된 기관만 마지막 완전 수집 시각을 앞당긴다(부분 조회·실패는 보존)
        for sid, v in per_source.items():
            if v["status"] == SR_SUCCESS:
                con.execute("INSERT INTO source_state(source_id,last_complete_to,last_complete_run,updated_at) VALUES(?,?,?,?) "
                            "ON CONFLICT(source_id) DO UPDATE SET last_complete_to=excluded.last_complete_to, "
                            "last_complete_run=excluded.last_complete_run, updated_at=excluded.updated_at",
                            (sid, iso(v["until"]), r.id, iso(now_kst())))
        link_stages(con)
        from .usernotes import import_user_csv

        imported = import_user_csv(cfg, con)
        _assess_all(cfg, con, r.id, now)
        con.commit()
        r.stage("DB 저장", OK, f"신규 {counts['new']}, 변경 {counts['changed']}, 동일 {counts['unchanged']}, "
                f"재게시 병합 {counts['merged']}, 분야 외 제외 {counts['skipped']}" + (f", 사용자 입력 반영 {imported}건" if imported else "")
                + (f", 분류 기준 강화로 기존 공고 {pruned}건 정리" if pruned else ""))
    except Exception as e:  # noqa: BLE001
        con.rollback()
        r.stage("DB 저장", FAIL, f"{type(e).__name__}: {e}")
        raise
    con.execute("UPDATE runs SET summary_json=? WHERE id=?", (json.dumps({"counts": counts}, ensure_ascii=False), r.id))
    con.commit()

    # ---- 4. 페이지 게시 / 5. PDF ----------------------------------------
    from .report import build_report_data, publish_pages, publish_pdf

    data = build_report_data(cfg, con, r.id, now)
    r.stage("페이지 게시", start=True)
    try:
        detail = publish_pages(cfg, con, data, pdf_ok=None)
        r.stage("페이지 게시", OK, detail)
        s4 = OK
    except Exception as e:  # noqa: BLE001
        log.error(traceback.format_exc())
        r.stage("페이지 게시", FAIL, f"{type(e).__name__}: {e}")
        s4 = FAIL
    r.stage("PDF 생성", start=True)
    pdf_ok, pdf_detail = publish_pdf(cfg, con, data)
    r.stage("PDF 생성", OK if pdf_ok else FAIL, pdf_detail)
    try:
        publish_pages(cfg, con, data, pdf_ok=pdf_ok)  # PDF 저장 확인 후 링크 반영
    except Exception as e:  # noqa: BLE001
        log.error(f"PDF 링크 반영 실패: {e}")
    con.execute("UPDATE runs SET report_pdf=? WHERE id=?", (data["pdf_path"] if pdf_ok else None, r.id))
    con.commit()

    # ---- 6. 알리미 앱 게시·알림(설정한 경우만) ------------------------------
    s6 = OK
    from .mobile import app_enabled, publish_app

    if app_enabled(cfg):
        r.stage("알리미 앱", start=True)
        try:
            from .notifytime import mark_sent, notify_time, should_defer

            defer = should_defer(cfg, con, trigger, now)
            msg = publish_app(cfg, data, send_notify=not defer)
            if defer:
                msg += f" · 휴대폰 알림은 {notify_time(cfg)}에 서버가 보냄"
            else:
                mark_sent(con, r.id, now)
            r.stage("알리미 앱", OK, msg)
        except Exception as e:  # noqa: BLE001 - 앱 게시 실패가 보고서 생성을 되돌리지 않게
            log.error(mask_secrets(traceback.format_exc()))
            r.stage("알리미 앱", FAIL, f"{type(e).__name__}: {e}")
            s6 = FAIL

    if s1 == FAIL:
        return "failed"
    if s1 == OK and vres[0] in (OK, SKIP) and s4 == OK and pdf_ok and s6 == OK:
        return "success"
    return "partial"


def _https_evidence(con, per_source, now):
    """https 연결 실패가 있었으면 근거(언제, 어디서, 어느 출처, 오류 종류)를 남긴다.
    GitHub 서버(해외)에서만 실패하고 PC(국내)에서는 되면 '국내 수집이 필요하다'는 근거가 된다."""
    from .cloud import in_cloud
    from .sources.base import HTTPS_FAIL

    rows = con.execute("SELECT source_id, error FROM source_runs WHERE run_id=(SELECT MAX(id) FROM runs)").fetchall()
    errs = {sid: (v["res"].errors if v.get("res") else []) for sid, v in per_source.items()}
    hit = sorted({r["source_id"] for r in rows if HTTPS_FAIL in (r["error"] or "")}
                 | {sid for sid, es in errs.items() if any(HTTPS_FAIL in str(e) for e in es)})
    ok = sorted(sid for sid, v in per_source.items() if v["status"] == SR_SUCCESS)
    if not hit:
        return
    ev = {"at": iso(now_kst()), "where": "GitHub 서버(해외)" if in_cloud() else "이 PC(국내)",
          "failed_sources": hit, "ok_sources": ok,
          "note": "인증키가 든 요청은 https로만 보냅니다. 같은 출처가 PC에서는 되고 GitHub 서버에서만 계속 실패하면 국내 PC 수집이 필요합니다."}
    hist = json.loads(dbm.get_setting(con, "https_evidence") or "[]")
    dbm.set_setting(con, "https_evidence", json.dumps((hist + [ev])[-30:], ensure_ascii=False))
    log.info(f"HTTPS 연결 실패 근거 기록: {ev['where']} · {', '.join(hit)}")


def _verify(cfg, con, collected):
    limit = int(cfg.get("verify_max_items", 30))
    done = ok = bad = err = 0
    for src, rec in collected:
        if done >= limit:
            break
        if not rec.url or not hasattr(src, "verify") or not is_relevant(rec)[0]:
            continue
        row = con.execute(
            "SELECT n.verify_status, n.deadline_at, n.title FROM notice_sources s JOIN notices n ON n.id=s.notice_id WHERE s.url=?",
            (rec.url,)).fetchone()
        if row and row["verify_status"] == "일치" and row["deadline_at"] == rec.deadline_at and row["title"] == rec.title:
            continue
        done += 1
        try:
            st, note, _d = src.verify(rec.url, rec.title, rec.deadline_at)
            rec.raw["_verify"] = (st, note, iso(now_kst()))
            ok += st == "일치"
            bad += st != "일치"
        except Exception as e:  # noqa: BLE001
            err += 1
            rec.raw["_verify"] = ("확인 실패", f"원문 접속 실패: {e}", iso(now_kst()))
    for src, rec in collected:
        if isinstance(rec.raw, dict) and "_verify" not in rec.raw and not hasattr(src, "verify"):
            if src.needs_key:
                rec.raw["_verify"] = ("공식 API 원문", "공식 OpenAPI 응답 값(상세 화면 내용 대조는 하지 않음)", iso(now_kst()))
            elif src.sample:
                rec.raw["_verify"] = ("테스트 샘플", "샘플 데이터라 원문 없음", iso(now_kst()))
    if done == 0:
        return SKIP, "새로 확인할 원문 없음(게시판형 출처 신규·변경 건 없음 또는 API 출처만 수집)"
    detail = f"원문 대조 {done}건: 일치 {ok}, 불일치 {bad}, 접속 실패 {err}"
    if err == done:
        return FAIL, detail
    return (OK if (bad == 0 and err == 0) else PARTIAL), detail


def _assess_all(cfg, con, run_id, now):
    docs = load_company_docs(cfg.company_docs_dir(), cfg.get("company_docs"))
    major = {r["notice_id"] for r in con.execute(
        "SELECT notice_id FROM notice_changes WHERE run_id=? AND change_type IN ('정정','취소','마감 연장','마감 단축')", (run_id,))}
    notes = {r["notice_id"]: r for r in con.execute("SELECT * FROM user_notes")}
    for row in con.execute("SELECT * FROM notices").fetchall():
        fit, fit_reason = assess_fit(row, docs)
        un = notes.get(row["id"])
        elig, elig_reason = assess_eligibility(row, un["elig_override"] if un else None)
        pri, pri_reason = assess_priority(row, fit, elig, row["id"] in major, now)
        acts = next_actions(row, now) if pri in ("P1", "P2", "P3") else []
        con.execute("UPDATE notices SET fit_tech=?, fit_reason=?, elig_status=?, elig_reason=?, priority=?, priority_reason=?, next_actions_json=? WHERE id=?",
                    (fit, fit_reason, elig, elig_reason, pri, pri_reason, json.dumps(acts, ensure_ascii=False), row["id"]))

"""SQLite 스키마와 연결."""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = r"""
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS notices (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  dedup_key TEXT UNIQUE NOT NULL,
  source_id TEXT NOT NULL,              -- 최초 수집 출처
  publisher TEXT,                        -- 공고를 발행한 기관(원공고 기준)
  stage TEXT NOT NULL,                   -- 발주계획/사전규격/입찰공고/정부지원사업/R&D공고
  notice_no TEXT, notice_ord TEXT,
  title TEXT NOT NULL, title_norm TEXT NOT NULL,
  org TEXT, demand_org TEXT,
  fields TEXT,                           -- 분야(쉼표 구분)
  posted_at TEXT, first_seen_at TEXT, last_checked_at TEXT,
  budget_total TEXT, budget_annual TEXT, est_price TEXT, gov_grant TEXT,
  vat_included TEXT, vat_amount TEXT, budget_note TEXT,
  deadline_at TEXT,                      -- 입찰/지원사업 접수 마감(KST)
  opinion_deadline_at TEXT,              -- 사전규격 의견제출 기한(KST)
  planned_period TEXT,                   -- 발주계획 예정 시기
  apply_period TEXT,                     -- 원문 표기 접수기간
  eligibility_json TEXT,                 -- 업종·지역·기업규모·면허·실적·공동수급·자부담
  tasks TEXT,                            -- 주요 과업
  url TEXT, notice_kind TEXT, status TEXT,
  related_keys TEXT,                     -- 단계 연결용 번호(JSON)
  group_id INTEGER,                      -- 발주계획→사전규격→입찰 관련사업 묶음
  is_watch INTEGER DEFAULT 0,
  verify_status TEXT, verify_note TEXT, verified_at TEXT,
  fit_tech TEXT, fit_reason TEXT, elig_status TEXT, elig_reason TEXT,
  priority TEXT, priority_reason TEXT, next_actions_json TEXT,
  raw_json TEXT
);
CREATE INDEX IF NOT EXISTS ix_notices_no ON notices(publisher, notice_no);
CREATE INDEX IF NOT EXISTS ix_notices_title ON notices(title_norm);
CREATE TABLE IF NOT EXISTS notice_sources (
  notice_id INTEGER NOT NULL, source_id TEXT NOT NULL, url TEXT, external_id TEXT,
  first_seen_at TEXT, last_seen_at TEXT,
  PRIMARY KEY (notice_id, source_id, url)
);
CREATE INDEX IF NOT EXISTS ix_ns_url ON notice_sources(url);
CREATE TABLE IF NOT EXISTS notice_changes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  notice_id INTEGER NOT NULL, run_id INTEGER, field TEXT, old_value TEXT, new_value TEXT,
  change_type TEXT, checked_at TEXT
);
-- 사용자 입력: 자동 수집이 절대 덮어쓰지 않는 별도 테이블
CREATE TABLE IF NOT EXISTS user_notes (
  notice_id INTEGER PRIMARY KEY, owner TEXT, memo TEXT, decision TEXT, done TEXT,
  elig_override TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  trigger TEXT, mode TEXT, started_at TEXT, finished_at TEXT, status TEXT,
  current_stage TEXT, pid INTEGER, host TEXT, report_date TEXT, report_pdf TEXT,
  summary_json TEXT, note TEXT
);
CREATE TABLE IF NOT EXISTS run_stages (
  run_id INTEGER, stage TEXT, status TEXT, detail TEXT, started_at TEXT, finished_at TEXT,
  PRIMARY KEY (run_id, stage)
);
CREATE TABLE IF NOT EXISTS source_runs (
  run_id INTEGER, source_id TEXT, status TEXT, query_from TEXT, query_to TEXT,
  started_at TEXT, finished_at TEXT, pages_read INTEGER, pages_failed INTEGER,
  fetched INTEGER, kept INTEGER, error TEXT,
  PRIMARY KEY (run_id, source_id)
);
CREATE TABLE IF NOT EXISTS source_state (
  source_id TEXT PRIMARY KEY, last_complete_to TEXT, last_complete_run INTEGER, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS reports (
  report_date TEXT PRIMARY KEY, last_run_id INTEGER, md_path TEXT, pdf_path TEXT,
  pdf_ok INTEGER, pdf_error TEXT, kakao_path TEXT, fulltext_path TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS settings (k TEXT PRIMARY KEY, v TEXT);
"""


def connect(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(path), timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.executescript(SCHEMA)
    cols = {r[1] for r in con.execute("PRAGMA table_info(runs)")}
    if "scheduled_at" not in cols:   # 예약 시각(정해진 시각)과 실제 시작(started_at)을 나눠 기록
        con.execute("ALTER TABLE runs ADD COLUMN scheduled_at TEXT")
        con.commit()
    return con


def get_setting(con, k, default=None):
    r = con.execute("SELECT v FROM settings WHERE k=?", (k,)).fetchone()
    return r[0] if r else default


def set_setting(con, k, v):
    con.execute("INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))
    con.commit()


def del_setting(con, k):
    con.execute("DELETE FROM settings WHERE k=?", (k,))
    con.commit()

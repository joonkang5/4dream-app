"""사용자 입력(담당자·메모·참여 결정·완료·자격 확인)을 CSV로 주고받는다.
자동 수집 필드와 분리된 user_notes 테이블에만 저장하므로 재수집해도 보존된다."""
from __future__ import annotations

import csv
import io
import os

from .logutil import log
from .timeutil import fmt_kst, iso, now_kst

COLS = ["공고ID", "우선순위", "사업명(참고)", "기관(참고)", "기한(참고)", "담당자", "메모", "참여결정", "완료", "자격확인"]
USER_COLS = {"담당자": "owner", "메모": "memo", "참여결정": "decision", "완료": "done", "자격확인": "elig_override"}


def csv_path(cfg):
    return cfg.output_dir / "사용자입력.csv"


def _read_text(p) -> str:
    raw = p.read_bytes()
    for enc in ("utf-8-sig", "cp949"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def set_note(con, notice_id: int, **vals):
    cur = con.execute("SELECT * FROM user_notes WHERE notice_id=?", (notice_id,)).fetchone()
    data = {k: (cur[k] if cur else None) for k in USER_COLS.values()}
    changed = False
    for k, v in vals.items():
        if v is None:
            continue
        v = str(v).strip()
        if (data.get(k) or "") != v:
            data[k] = v
            changed = True
    if not changed:
        return False
    con.execute("INSERT INTO user_notes(notice_id,owner,memo,decision,done,elig_override,updated_at) VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(notice_id) DO UPDATE SET owner=excluded.owner, memo=excluded.memo, decision=excluded.decision, "
                "done=excluded.done, elig_override=excluded.elig_override, updated_at=excluded.updated_at",
                (notice_id, data["owner"], data["memo"], data["decision"], data["done"], data["elig_override"], iso(now_kst())))
    return True


def import_user_csv(cfg, con) -> int:
    from .db import get_setting

    p = csv_path(cfg)
    if not p.exists():
        return 0
    last = get_setting(con, "csv_exported_mtime")
    if last and abs(p.stat().st_mtime - float(last)) < 0.001:
        return 0  # 내보낸 뒤 사용자가 고치지 않음
    n = 0
    for row in csv.DictReader(io.StringIO(_read_text(p))):
        try:
            nid = int((row.get("공고ID") or "").strip())
        except ValueError:
            continue
        if not con.execute("SELECT 1 FROM notices WHERE id=?", (nid,)).fetchone():
            continue
        vals = {db: (row.get(col) or "") for col, db in USER_COLS.items() if col in row}
        if set_note(con, nid, **vals):
            n += 1
    return n


def export_user_csv(cfg, con):
    p = csv_path(cfg)
    rows = con.execute(
        "SELECT n.id, n.priority, n.title, n.org, n.stage, n.deadline_at, n.opinion_deadline_at, n.planned_period, "
        "u.owner, u.memo, u.decision, u.done, u.elig_override FROM notices n LEFT JOIN user_notes u ON u.notice_id=n.id "
        "ORDER BY CASE n.priority WHEN 'P1' THEN 0 WHEN 'P2' THEN 1 WHEN 'P3' THEN 2 ELSE 3 END, n.deadline_at").fetchall()
    tmp = p.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(COLS)
        for r in rows:
            dl = fmt_kst(r["opinion_deadline_at"]) if r["stage"] == "사전규격" else (
                r["planned_period"] if r["stage"] == "발주계획" else fmt_kst(r["deadline_at"]))
            w.writerow([r["id"], r["priority"], r["title"], r["org"], dl, r["owner"] or "", r["memo"] or "",
                        r["decision"] or "", r["done"] or "", r["elig_override"] or ""])
    try:
        os.replace(tmp, p)
        from .db import set_setting

        set_setting(con, "csv_exported_mtime", repr(p.stat().st_mtime))
    except PermissionError:
        log.warning("사용자입력.csv가 Excel 등에서 열려 있어 갱신하지 못했습니다. 입력값은 DB에 안전하게 보존되어 있습니다.")
        tmp.unlink(missing_ok=True)

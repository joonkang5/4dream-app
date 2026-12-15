"""공고 저장: 중복 판정, 정정·취소·연장 변경 이력, 단계 연결."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import timedelta

from .classify import classify, is_watch, relevance
from .normalize import dedup_key, normalize_org, normalize_title
from .timeutil import iso, now_kst, parse_iso

STAGES = ["발주계획", "사전규격", "입찰공고", "정부지원사업", "R&D공고"]

TRACKED = ["title", "org", "deadline_at", "opinion_deadline_at", "planned_period", "apply_period",
           "budget_total", "budget_annual", "est_price", "gov_grant", "vat_included", "vat_amount",
           "notice_kind", "status", "url", "eligibility_json", "tasks"]

ELIG_KEYS = ["업종", "지역", "기업규모", "면허", "실적", "공동수급", "자부담"]


@dataclass
class NoticeRecord:
    source_id: str
    publisher: str
    stage: str
    title: str
    url: str | None = None
    notice_no: str | None = None
    notice_ord: str | None = None
    org: str | None = None
    demand_org: str | None = None
    original_org: str | None = None        # 재게시 출처의 원 공고기관(예: 기업마당의 수행기관)
    posted_at: str | None = None
    budget_total: str | None = None
    budget_annual: str | None = None
    est_price: str | None = None
    gov_grant: str | None = None
    vat_included: str | None = None
    vat_amount: str | None = None
    budget_note: str | None = None
    deadline_at: str | None = None
    opinion_deadline_at: str | None = None
    planned_period: str | None = None
    apply_period: str | None = None
    eligibility: dict = field(default_factory=dict)
    tasks: str | None = None
    notice_kind: str | None = None
    status: str | None = None
    related_keys: dict = field(default_factory=dict)
    summary: str | None = None
    external_id: str | None = None
    raw: dict = field(default_factory=dict)

    def text_for_classify(self) -> str:
        return " ".join(filter(None, [self.title, self.summary, self.tasks]))

    def eligibility_json(self) -> str:
        e = {k: (self.eligibility.get(k) or "확인 필요") for k in ELIG_KEYS}
        return json.dumps(e, ensure_ascii=False, sort_keys=True)

    def base_status(self) -> str:
        t = f"{self.notice_kind or ''} {self.title or ''}"
        if "취소" in t:
            return "취소"
        return self.status or "정상"


def _change_type(fieldname: str, old, new) -> str:
    if fieldname == "deadline_at" and old and new:
        o, n = parse_iso(old), parse_iso(new)
        if o and n:
            return "마감 연장" if n > o else "마감 단축"
    if fieldname == "status" and new == "취소":
        return "취소"
    if fieldname == "notice_kind" and new and ("변경" in new or "정정" in new):
        return "정정"
    if fieldname == "notice_kind" and new and "취소" in new:
        return "취소"
    return "변경"


def _row_values(rec: NoticeRecord) -> dict:
    return {
        "title": rec.title, "org": rec.org, "deadline_at": rec.deadline_at,
        "opinion_deadline_at": rec.opinion_deadline_at, "planned_period": rec.planned_period,
        "apply_period": rec.apply_period, "budget_total": rec.budget_total, "budget_annual": rec.budget_annual,
        "est_price": rec.est_price, "gov_grant": rec.gov_grant, "vat_included": rec.vat_included,
        "vat_amount": rec.vat_amount, "notice_kind": rec.notice_kind, "status": rec.base_status(),
        "url": rec.url, "eligibility_json": rec.eligibility_json(), "tasks": rec.tasks,
    }


def is_relevant(rec: NoticeRecord) -> tuple[bool, dict]:
    return relevance(rec.text_for_classify(), rec.title or "")


RELEVANCE_VER = "2"


def prune_irrelevant(con) -> int:
    """분류 규칙이 바뀌면, 이미 저장된 공고 중 이제 분야 밖인 것을 지운다.
    관심사업과 사용자가 담당자·메모 등을 넣은 공고는 남긴다. 지운 건수를 돌려준다."""
    from .db import get_setting, set_setting

    if get_setting(con, "relevance_ver") == RELEVANCE_VER:
        return 0
    noted = {r[0] for r in con.execute(
        "SELECT notice_id FROM user_notes WHERE COALESCE(owner,'')<>'' OR COALESCE(memo,'')<>'' "
        "OR COALESCE(decision,'')<>'' OR COALESCE(done,'')<>'' OR COALESCE(elig_override,'')<>''")}
    drop, refield = [], []
    for r in con.execute("SELECT id, title, tasks, is_watch, fields, raw_json FROM notices"):
        summary = ""
        try:
            summary = (json.loads(r["raw_json"] or "{}") or {}).get("_summary") or ""
        except Exception:  # noqa: BLE001
            pass
        text = " ".join(filter(None, [r["title"], summary, r["tasks"]]))
        ok, hits = relevance(text, r["title"] or "")
        if not ok and not r["is_watch"] and r["id"] not in noted:
            drop.append((r["id"],))
        elif ok and ",".join(hits) != (r["fields"] or ""):
            refield.append((",".join(hits), r["id"]))
    with con:
        con.executemany("DELETE FROM notice_sources WHERE notice_id=?", drop)
        con.executemany("DELETE FROM notice_changes WHERE notice_id=?", drop)
        con.executemany("DELETE FROM user_notes WHERE notice_id=?", drop)
        con.executemany("DELETE FROM notices WHERE id=?", drop)
        con.executemany("UPDATE notices SET fields=? WHERE id=?", refield)
    set_setting(con, "relevance_ver", RELEVANCE_VER)
    return len(drop)


def _find_cross_source(con, rec: NoticeRecord, tnorm: str):
    """기관 간 재게시: 정규화한 사업명이 '완전히 같고' 기관·게시일·마감이 맞을 때만 같은 공고로 본다.
    이름만 비슷한 다른 사업은 병합하지 않는다."""
    rows = con.execute(
        "SELECT * FROM notices WHERE title_norm=? AND stage=? AND source_id<>?", (tnorm, rec.stage, rec.source_id)
    ).fetchall()
    cands = []
    rec_orgs = {normalize_org(x) for x in (rec.org, rec.original_org, rec.publisher) if x}
    rp = parse_iso(rec.posted_at)
    for r in rows:
        r_orgs = {normalize_org(x) for x in (r["org"], r["publisher"], r["demand_org"]) if x}
        org_ok = any(a and b and (a in b or b in a) for a in rec_orgs for b in r_orgs)
        if not org_ok:
            continue
        pp = parse_iso(r["posted_at"])
        if rp and pp and abs((rp - pp).days) > 3:
            continue
        if rec.deadline_at and r["deadline_at"] and rec.deadline_at[:16] != r["deadline_at"][:16]:
            continue
        cands.append(r)
    return cands[0] if len(cands) == 1 else None


def upsert(con, rec: NoticeRecord, run_id: int | None, checked_at=None) -> tuple[int | None, str]:
    """반환: (notice_id, 'new'|'changed'|'unchanged'|'merged'|'skipped')"""
    checked_at = iso(checked_at or now_kst())
    relevant, hits = is_relevant(rec)
    tnorm = normalize_title(rec.title)
    key = dedup_key(rec.publisher, rec.stage, rec.notice_no, rec.notice_ord, rec.title, rec.posted_at)
    row = con.execute("SELECT * FROM notices WHERE dedup_key=?", (key,)).fetchone()
    if row is None and not rec.notice_no and rec.url:
        r2 = con.execute(
            "SELECT n.* FROM notice_sources s JOIN notices n ON n.id=s.notice_id WHERE s.url=?", (rec.url,)
        ).fetchone()
        row = r2
    merged = False
    if row is None:
        r3 = _find_cross_source(con, rec, tnorm)
        if r3 is not None:
            row, merged = r3, True
    if row is None and not relevant:
        return None, "skipped"

    vals = _row_values(rec)
    fields_s = ",".join(hits.keys())
    watch = 1 if is_watch(rec.text_for_classify()) else 0
    if row is None:
        cols = dict(vals)
        cols.update({
            "dedup_key": key, "source_id": rec.source_id, "publisher": rec.publisher, "stage": rec.stage,
            "notice_no": rec.notice_no, "notice_ord": rec.notice_ord, "title_norm": tnorm,
            "demand_org": rec.demand_org, "fields": fields_s, "posted_at": rec.posted_at,
            "first_seen_at": checked_at, "last_checked_at": checked_at, "budget_note": rec.budget_note,
            "related_keys": json.dumps(rec.related_keys, ensure_ascii=False), "is_watch": watch,
            "raw_json": json.dumps(rec.raw, ensure_ascii=False)[:20000], "verify_status": "미확인",
        })
        q = f"INSERT INTO notices({','.join(cols)}) VALUES({','.join('?' * len(cols))})"
        cur = con.execute(q, list(cols.values()))
        nid = cur.lastrowid
        _add_source(con, nid, rec, checked_at)
        return nid, "new"

    nid = row["id"]
    _add_source(con, nid, rec, checked_at)
    if merged and row["source_id"] != rec.source_id:
        # 다른 출처의 재게시: 원래 공고의 값은 유지하고 비어 있는 값만 보완한다.
        fills = {k: v for k, v in vals.items() if v and not row[k] and k in ("deadline_at", "apply_period", "tasks", "budget_total", "gov_grant")}
        if fills:
            con.execute(f"UPDATE notices SET {','.join(f'{k}=?' for k in fills)} WHERE id=?", [*fills.values(), nid])
        con.execute("UPDATE notices SET last_checked_at=? WHERE id=?", (checked_at, nid))
        return nid, "merged"

    changes = []
    for k in TRACKED:
        old, new = row[k], vals.get(k)
        if new in (None, "") and old not in (None, ""):
            # 이번 응답에 값이 없을 뿐인 경우 기존 값을 지우지 않는다
            continue
        if (old or "") != (new or ""):
            changes.append((k, old, new))
    sets = {"last_checked_at": checked_at, "fields": fields_s or row["fields"], "title_norm": tnorm,
            "is_watch": max(watch, row["is_watch"] or 0)}
    for k, _o, n in changes:
        sets[k] = n
    if changes:
        sets["raw_json"] = json.dumps(rec.raw, ensure_ascii=False)[:20000]
        sets["verify_status"] = "미확인"
    con.execute(f"UPDATE notices SET {','.join(f'{k}=?' for k in sets)} WHERE id=?", [*sets.values(), nid])
    for k, o, n in changes:
        if k == "raw_json":
            continue
        con.execute(
            "INSERT INTO notice_changes(notice_id,run_id,field,old_value,new_value,change_type,checked_at) VALUES(?,?,?,?,?,?,?)",
            (nid, run_id, k, o, n, _change_type(k, o, n), checked_at),
        )
    return nid, ("changed" if changes else "unchanged")


def _add_source(con, nid, rec: NoticeRecord, checked_at):
    url = rec.url or ""
    con.execute(
        "INSERT INTO notice_sources(notice_id,source_id,url,external_id,first_seen_at,last_seen_at) VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(notice_id,source_id,url) DO UPDATE SET last_seen_at=excluded.last_seen_at",
        (nid, rec.source_id, url, rec.external_id, checked_at, checked_at),
    )


def link_stages(con) -> int:
    """발주계획→사전규격→입찰공고를 관련 사업으로 묶는다(각 단계 기한은 각 행에 그대로 보존)."""
    rows = con.execute("SELECT id, notice_no, stage, related_keys, group_id FROM notices").fetchall()
    by_no = {}
    for r in rows:
        if r["notice_no"]:
            by_no.setdefault(r["notice_no"], []).append(r["id"])
    parent = {r["id"]: r["id"] for r in rows}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    for r in rows:
        try:
            rk = json.loads(r["related_keys"] or "{}")
        except ValueError:
            rk = {}
        nums = []
        for v in rk.values():
            nums.extend(v if isinstance(v, list) else [v])
        for n in nums:
            for other in by_no.get(str(n).strip(), []):
                union(r["id"], other)
    linked = 0
    for r in rows:
        g = find(r["id"])
        members = [x for x in parent if find(x) == g]
        gid = g if len(members) > 1 else None
        if (r["group_id"] or None) != gid:
            con.execute("UPDATE notices SET group_id=? WHERE id=?", (gid, r["id"]))
            linked += 1
    return linked


def effective_status(row, now=None) -> str:
    now = now or now_kst()
    if (row["status"] or "") == "취소":
        return "취소"
    dl = parse_iso(row["deadline_at"]) or parse_iso(row["opinion_deadline_at"])
    if row["stage"] == "발주계획":
        return "계획"
    if dl and dl < now:
        return "마감"
    return "진행"


def days_left(row, now=None):
    now = now or now_kst()
    dl = parse_iso(row["deadline_at"]) or parse_iso(row["opinion_deadline_at"])
    if not dl:
        return None
    return (dl - now).total_seconds() / 86400.0


def within_days(dt_s, days, now=None):
    now = now or now_kst()
    dt = parse_iso(dt_s)
    return bool(dt and now <= dt <= now + timedelta(days=days))

"""공고 알리미 앱 알림(웹 푸시).

흐름
  1) 설정 때 이 PC가 VAPID 키 한 쌍을 만든다(개인키는 data/push_vapid.pem, 공개키는 암호화된 앱 자료 안에).
  2) 휴대폰 알리미 앱에서 '알림 켜기'를 누르면 앱이 브라우저 푸시 구독 정보를 앱 비밀번호로 암호화해
     등록 우편함(ntfy.sh의 추측하기 어려운 주제)에 넣는다.
  3) PC(웹사이트가 켜져 있으면 1분마다, 아니면 매일 수집 때)가 우편함을 읽어 비밀번호로 풀리는 요청만 등록한다.
  4) 매일 수집이 끝나면 등록된 휴대폰 모두에 "새 공고 N건" 알림을 보낸다. 알림 내용은 휴대폰까지 암호화되어 간다.
  5) 휴대폰이 앱을 지우거나 알림을 끄면 푸시 서비스가 404/410을 돌려주고, 그 휴대폰은 자동으로 목록에서 빠진다.
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
from urllib.parse import urlparse

import requests

from .config import ENV_APP_PASSWORD, env_secret, viewer_key
from .logutil import log, mask_secrets
from .timeutil import iso, now_kst

# 브라우저 회사들의 공식 푸시 서버만 받는다(아무 주소로나 요청을 보내지 않게)
PUSH_HOSTS = ("fcm.googleapis.com", "web.push.apple.com", "push.services.mozilla.com", "notify.windows.com",
              "push.apple.com")


def _new_session():
    return requests.Session()


# ------------------------------------------------------------------ 키·주소
def vapid_path(cfg):
    return cfg.data_dir / "push_vapid.pem"


def ensure_vapid(cfg) -> str:
    """키가 없으면 만든다. 공개키(브라우저용 base64url)를 돌려준다."""
    from py_vapid import Vapid02

    p = vapid_path(cfg)
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        v = Vapid02()
        v.generate_keys()
        v.save_key(str(p))
    return vapid_public_key(cfg)


def vapid_public_key(cfg) -> str:
    from cryptography.hazmat.primitives import serialization
    from py_vapid import Vapid02

    v = Vapid02.from_file(str(vapid_path(cfg)))
    raw = v.public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def ensure_reg_topic(cfg) -> str:
    from .setuputil import _update_config

    t = (cfg.get("push_reg_topic") or "").strip()
    if not t:
        t = f"fdreg-{secrets.token_hex(12)}"
        _update_config(cfg, push_reg_topic=t)
    return t


def reg_url(cfg) -> str:
    return f"{(cfg.get('push_relay') or 'https://ntfy.sh').rstrip('/')}/{cfg.get('push_reg_topic')}"


def push_ready(cfg) -> bool:
    return bool((cfg.get("push_reg_topic") or "").strip()) and vapid_path(cfg).exists() and not cfg.sample


# ------------------------------------------------------------------ 등록 목록(DB)
def ensure_table(con):
    con.execute("""CREATE TABLE IF NOT EXISTS push_subs (
      endpoint TEXT PRIMARY KEY, sub_json TEXT NOT NULL, name TEXT, created_at TEXT,
      last_ok_at TEXT, last_error TEXT, fails INTEGER DEFAULT 0)""")
    # 이미 알린 것(공고별 한 번만): 'n:<공고ID>' 새 공고, 'd:<공고ID>' 중요 마감임박, 'c:<공고ID>:<날짜>' 변경, 'e:<날짜>' 새 소식 없음
    con.execute("CREATE TABLE IF NOT EXISTS push_sent (key TEXT PRIMARY KEY, sent_at TEXT)")
    # 보낸 알림 기록(앱의 '최근 알림'에 보여 줌 → 휴대폰이 꺼져 푸시가 만료돼도 앱에서 확인 가능)
    con.execute("""CREATE TABLE IF NOT EXISTS push_log (
      id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, title TEXT, body TEXT, url TEXT, kind TEXT,
      notice_ids TEXT, ok INTEGER, bad INTEGER)""")
    # 앱 사용자(관리자 모니터링용): 앱이 열릴 때 보내는 '사용 기록'. 이름·기기 종류·접속 시각·알림 상태만 둔다.
    con.execute("""CREATE TABLE IF NOT EXISTS app_users (
      dev TEXT PRIMARY KEY, name TEXT, kind TEXT, model TEXT, notif TEXT, endpoint TEXT,
      first_seen TEXT, last_seen TEXT, opens INTEGER DEFAULT 0, ver TEXT)""")
    # 알림 요청(관리자 승인 대기): 승인하면 push_subs로 옮기고 '알림 등록 완료'를 보낸다
    con.execute("""CREATE TABLE IF NOT EXISTS push_pending (
      endpoint TEXT PRIMARY KEY, sub_json TEXT NOT NULL, name TEXT, dev TEXT, requested_at TEXT)""")


def _clip(v, n=40) -> str:
    return str(v or "").replace("\n", " ").strip()[:n]


def record_seen(con, req: dict) -> bool:
    """앱이 보낸 사용 기록을 반영한다. 반영했으면 True."""
    dev = _clip(req.get("dev"), 40)
    if not dev or not all(ch.isalnum() or ch in "-_" for ch in dev):
        return False
    ensure_table(con)
    now_s = iso(now_kst())
    row = con.execute("SELECT opens FROM app_users WHERE dev=?", (dev,)).fetchone()
    vals = {"name": _clip(req.get("name")) or "이름 없음", "kind": _clip(req.get("kind"), 20), "model": _clip(req.get("model"), 60),
            "notif": _clip(req.get("notif"), 20), "ver": _clip(req.get("ver"), 20)}
    if row:
        con.execute("UPDATE app_users SET name=?, kind=?, model=?, notif=?, ver=?, last_seen=?, opens=opens+? WHERE dev=?",
                    (vals["name"], vals["kind"], vals["model"], vals["notif"], vals["ver"], now_s, max(1, min(int(req.get("opens") or 1), 500)), dev))
    else:
        con.execute("INSERT INTO app_users(dev,name,kind,model,notif,first_seen,last_seen,opens,ver) VALUES(?,?,?,?,?,?,?,?,?)",
                    (dev, vals["name"], vals["kind"], vals["model"], vals["notif"], now_s, now_s,
                     max(1, min(int(req.get("opens") or 1), 500)), vals["ver"]))
    return True


def list_users(con) -> list[dict]:
    """관리자 화면용 앱 사용자 목록(최근 접속순). 알림 주소(endpoint)는 내보내지 않고 '알림 받는 중' 여부만 붙인다."""
    ensure_table(con)
    subs = {r["endpoint"]: dict(r) for r in con.execute("SELECT endpoint, last_ok_at, last_error, fails FROM push_subs")}
    pend = {r[0] for r in con.execute("SELECT endpoint FROM push_pending")}
    out = []
    for r in con.execute("SELECT * FROM app_users ORDER BY last_seen DESC"):
        u = dict(r)
        ep = u.pop("endpoint") or ""
        sub = subs.get(ep)
        u["push"] = "받는 중" if sub else ("꺼짐" if u.get("notif") != "on" else "승인 대기" if ep in pend else "등록 대기")
        u["push_ok_at"] = (sub or {}).get("last_ok_at")
        out.append(u)
    return out


def pending_id(endpoint: str) -> str:
    """관리자 화면에 보여 줄 요청 번호(알림 주소는 내보내지 않음)."""
    return hashlib.sha256(endpoint.encode("utf-8")).hexdigest()[:12]


def needs_approval(cfg) -> bool:
    return cfg.get("push_approval", True) is not False


def list_pending(con) -> list[dict]:
    """관리자 화면용 알림 요청(승인 대기) 목록. 알림 주소 대신 요청 번호만 내보낸다."""
    ensure_table(con)
    out = []
    for r in con.execute("SELECT p.endpoint, p.name, p.dev, p.requested_at, u.model, u.kind FROM push_pending p "
                         "LEFT JOIN app_users u ON u.dev = p.dev ORDER BY p.requested_at DESC"):
        out.append({"id": pending_id(r["endpoint"]), "name": r["name"], "model": r["model"] or "", "kind": r["kind"] or "",
                    "requested_at": r["requested_at"]})
    return out


def _find_pending(con, pid: str):
    for r in con.execute("SELECT * FROM push_pending"):
        if pending_id(r["endpoint"]) == pid:
            return r
    return None


def approve_pending(cfg, pid: str, session=None) -> str:
    """승인: 알림 받는 기기로 등록하고 그 휴대폰에 '알림 등록 완료'를 보낸다."""
    from . import db as dbm

    con = dbm.connect(cfg.db_path)
    try:
        ensure_table(con)
        r = _find_pending(con, str(pid or ""))
        if not r:
            return "이미 처리된 요청"
        con.execute("INSERT INTO push_subs(endpoint,sub_json,name,created_at) VALUES(?,?,?,?) "
                    "ON CONFLICT(endpoint) DO UPDATE SET sub_json=excluded.sub_json, name=excluded.name",
                    (r["endpoint"], r["sub_json"], r["name"], iso(now_kst())))
        con.execute("DELETE FROM push_pending WHERE endpoint=?", (r["endpoint"],))
        dbm.set_setting(con, "app_users_changed", f"{iso(now_kst())}#ap{pid}")
        con.commit()
        sub, name = json.loads(r["sub_json"]), r["name"]
    finally:
        con.close()
    try:
        send_one(cfg, sub, WELCOME, session=session)
    except Exception as e:  # noqa: BLE001
        log.error(f"등록 확인 알림 실패: {mask_secrets(str(e))[:150]}")
    return f"알림 승인: {name}"


def deny_pending(cfg, pid: str) -> str:
    from . import db as dbm

    con = dbm.connect(cfg.db_path)
    try:
        ensure_table(con)
        r = _find_pending(con, str(pid or ""))
        if not r:
            return "이미 처리된 요청"
        con.execute("DELETE FROM push_pending WHERE endpoint=?", (r["endpoint"],))
        if r["dev"]:
            con.execute("UPDATE app_users SET notif='off', endpoint=NULL WHERE dev=?", (r["dev"],))
        dbm.set_setting(con, "app_users_changed", f"{iso(now_kst())}#dn{pid}")
        con.commit()
        return f"알림 거절: {r['name']}"
    finally:
        con.close()


WELCOME = {"title": "공고 알리미 알림 등록 완료", "body": "관리자가 승인했습니다. 이제 매일 아침 새 공고 알림을 받습니다.",
           "url": "./#/today", "tag": "welcome"}


def list_subs(con) -> list[dict]:
    ensure_table(con)
    return [dict(r) for r in con.execute("SELECT * FROM push_subs ORDER BY created_at")]


def remove_sub(con, endpoint: str) -> bool:
    ensure_table(con)
    n = con.execute("DELETE FROM push_subs WHERE endpoint=?", (endpoint,)).rowcount
    con.commit()
    return n > 0


def valid_sub(sub) -> bool:
    if not isinstance(sub, dict):
        return False
    ep, keys = sub.get("endpoint"), sub.get("keys") or {}
    if not isinstance(ep, str) or len(ep) > 1000 or not isinstance(keys, dict):
        return False
    u = urlparse(ep)
    host = (u.hostname or "").lower()
    if u.scheme != "https" or not any(host == h or host.endswith("." + h) for h in PUSH_HOSTS):
        return False
    return all(isinstance(keys.get(k), str) and 10 < len(keys[k]) < 200 for k in ("p256dh", "auth"))


# ------------------------------------------------------------------ 보내기
def send_one(cfg, sub: dict, payload: dict, session=None):
    """한 휴대폰에 보낸다. 성공 True, 구독이 사라졌으면 'gone', 그 밖의 실패는 오류 문자열."""
    from py_vapid import Vapid02
    from pywebpush import WebPushException, webpush

    from .mobile import app_url

    vapid = Vapid02.from_file(str(vapid_path(cfg)))
    host = urlparse(app_url(cfg)).hostname
    contact = f"https://{host}" if host else "https://github.com"   # 푸시 서버가 요구하는 '보낸 곳' 표시(주소만)
    try:
        webpush(sub, json.dumps(payload, ensure_ascii=False), vapid_private_key=vapid,
                vapid_claims={"sub": contact}, ttl=int(cfg.get("push_ttl_sec", 43200)), timeout=20,
                requests_session=session)
        return True
    except WebPushException as e:
        code = getattr(e.response, "status_code", None)
        if code in (404, 410):
            return "gone"
        return f"HTTP {code}: {str(e)[:150]}"
    except requests.RequestException as e:
        return f"{type(e).__name__}"


def send_all(cfg, payload: dict, session=None, only_endpoint: str | None = None) -> tuple[int, int, int]:
    """(성공, 실패, 자동 삭제) 수. only_endpoint를 주면 그 휴대폰에만 보낸다."""
    from . import db as dbm

    con = dbm.connect(cfg.db_path)
    ok = bad = gone = 0
    try:
        for s in list_subs(con):
            if only_endpoint and s["endpoint"] != only_endpoint:
                continue
            r = send_one(cfg, json.loads(s["sub_json"]), payload, session=session)
            if r is True:
                ok += 1
                con.execute("UPDATE push_subs SET last_ok_at=?, last_error=NULL, fails=0 WHERE endpoint=?",
                            (iso(now_kst()), s["endpoint"]))
            elif r == "gone":
                gone += 1
                con.execute("DELETE FROM push_subs WHERE endpoint=?", (s["endpoint"],))
            else:
                bad += 1
                con.execute("UPDATE push_subs SET last_error=?, fails=fails+1 WHERE endpoint=?",
                            (mask_secrets(str(r))[:200], s["endpoint"]))
        con.commit()
    finally:
        con.close()
    return ok, bad, gone


def plan_messages(con, data: dict, push_when_empty: bool) -> list[tuple[dict, list[str], str, list[int]]]:
    """아직 알리지 않은 것만 골라 보낼 알림을 만든다. [(payload, 보낸 뒤 기록할 키들, 종류, 공고ID들)]"""
    ensure_table(con)
    sent = {r[0] for r in con.execute("SELECT key FROM push_sent")}
    day = data["day"]
    tag = "[테스트] " if data.get("sample") else ""
    if not data["determinate"]:
        k = f"f:{day}"
        if k in sent:
            return []
        return [({"title": f"{tag}공고 수집 실패 {day}", "body": "오늘은 모든 기관 조회에 실패했습니다. 앱의 설정 → 수집 결과를 확인하세요.",
                  "url": "./#/more", "tag": f"fail-{day}"}, [k], "실패", [])]
    byid = {x["id"]: x for x in data["notices"]}
    order = {"P1": 0, "P2": 1, "P3": 2}
    new = sorted([x for x in data["notices"] if x.get("is_new") and f"n:{x['id']}" not in sent],
                 key=lambda x: (order.get(x.get("priority"), 9), x.get("deadline_at") or "9"))
    imm = [byid[i] for i in data["imminent"] if i in byid and f"d:{i}" not in sent and not byid[i].get("is_new")
           and (byid[i].get("priority") in ("P1", "P2") or byid[i].get("is_watch"))]
    chg = [x for x in data["notices"] if x.get("changes") and f"c:{x['id']}:{day}" not in sent and not x.get("is_new")]
    out = []
    if new and len(new) <= 3 and not imm and not chg:
        # 몇 건 안 되면 공고마다 알림 → 누르면 그 공고 상세가 열림
        for x in new:
            pri = f"[{x['priority']}] " if x.get("priority") else ""
            body = x["title"][:80] + (f"\n{x.get('org') or ''} · 마감 {x.get('deadline') or '-'}" if x.get("org") or x.get("deadline") else "")
            out.append(({"title": f"{tag}{pri}새 공고", "body": body, "url": f"./#/n/{x['id']}", "tag": f"n-{x['id']}"},
                        [f"n:{x['id']}"], "새 공고", [x["id"]]))
        return out
    if new or imm or chg:
        pri = [x for x in new if x.get("priority") in ("P1", "P2")]
        title = f"{tag}새 공고 {len(new)}건" + (f" · 우선검토 {len(pri)}건" if pri else "") + (f" · 중요 마감임박 {len(imm)}건" if imm else "")
        if not new:
            title = f"{tag}" + (f"중요 마감임박 {len(imm)}건" if imm else "") + (" · " if imm and chg else "") + (f"변경 {len(chg)}건" if chg else "")
        lines = [f"• {('[' + x['priority'] + '] ') if x.get('priority') else ''}{x['title'][:45]}" for x in (pri or new)[:4]]
        lines += [f"⏰ {x['title'][:40]} ({x.get('deadline')})" for x in imm[:2]]
        if chg:
            lines.append(f"변경(정정·연장 등) {len(chg)}건")
        ids = [x["id"] for x in new + imm + chg]
        url = f"./#/n/{ids[0]}" if len(ids) == 1 else "./#/today"
        keys = [f"n:{x['id']}" for x in new] + [f"d:{x['id']}" for x in imm] + [f"c:{x['id']}:{day}" for x in chg]
        out.append(({"title": title, "body": "\n".join(lines) or "앱에서 확인하세요.", "url": url, "tag": f"daily-{now_kst():%Y%m%d-%H%M}"},
                    keys, "요약", ids))
        return out
    if push_when_empty and f"e:{day}" not in sent:
        out.append(({"title": f"{tag}새 공고 없음 {day}", "body": "오늘은 새 공고·변경·중요 마감임박이 없습니다.", "url": "./#/today",
                     "tag": f"daily-{now_kst():%Y%m%d-%H%M}"}, [f"e:{day}"], "없음", []))
    return out


def plan_for(cfg, data: dict) -> list | None:
    """보낼 알림 계획. 알림 미설정이면 None, 받을 휴대폰이 없으면 []."""
    from . import db as dbm

    if not push_ready(cfg):
        return None
    con = dbm.connect(cfg.db_path)
    try:
        if not list_subs(con):
            return []
        return plan_messages(con, data, bool(cfg.get("push_when_empty")))
    finally:
        con.close()


def notify_all(cfg, data: dict, session=None, plans=None) -> str:
    """수집 뒤 알림. data는 mobile.build_app_data()의 결과. 같은 공고는 한 번만 알린다."""
    from . import db as dbm

    if plans is None:
        plans = plan_for(cfg, data)
    if plans is None:
        return "앱 알림 미설정"
    con = dbm.connect(cfg.db_path)
    try:
        if not list_subs(con):
            return "알림 받을 휴대폰 없음(앱에서 '알림 켜기' 필요)"
    finally:
        con.close()
    if not plans:
        return "새로 알릴 것 없음 · 앱 알림 안 보냄"
    tot_ok = tot_bad = tot_gone = 0
    for payload, keys, kind, ids in plans:
        ok, bad, gone = send_all(cfg, payload, session=session)
        tot_ok, tot_bad, tot_gone = tot_ok + ok, tot_bad + bad, tot_gone + gone
        if ok:
            con = dbm.connect(cfg.db_path)
            now = iso(now_kst())
            con.executemany("INSERT OR IGNORE INTO push_sent(key, sent_at) VALUES(?,?)", [(k, now) for k in keys])
            con.execute("INSERT INTO push_log(at,title,body,url,kind,notice_ids,ok,bad) VALUES(?,?,?,?,?,?,?,?)",
                        (now, payload["title"], payload["body"], payload["url"], kind, json.dumps(ids), ok, bad))
            con.commit()
            con.close()
    return (f"앱 알림 {len(plans)}개를 {tot_ok}대에 보냄" + (f", 실패 {tot_bad}건" if tot_bad else "")
            + (f", 앱 삭제·알림 끔 {tot_gone}대 정리" if tot_gone else ""))


def recent_alerts(con, days=30) -> list[dict]:
    """앱에 넣을 최근 알림 기록."""
    from datetime import timedelta

    ensure_table(con)
    cut = iso(now_kst() - timedelta(days=days))
    return [{"at": r["at"][:16].replace("T", " "), "title": r["title"], "body": r["body"], "url": r["url"],
             "ids": json.loads(r["notice_ids"] or "[]")}
            for r in con.execute("SELECT * FROM push_log WHERE at>=? ORDER BY id DESC LIMIT 60", (cut,))]


# ------------------------------------------------------------------ 등록 우편함 읽기
def sync_registrations(cfg, session=None, on_cmd=None) -> int:
    """우편함의 등록·해제 요청을 반영한다. 새로 등록한 휴대폰 수를 돌려준다.
    on_cmd를 주면(서버) '지금 수집' 같은 조작 요청을 그 함수로 넘긴다."""
    from . import db as dbm

    if not push_ready(cfg):
        return 0
    admin_pw, view_key = env_secret(ENV_APP_PASSWORD), viewer_key()
    if not (admin_pw or view_key):
        return 0
    con = dbm.connect(cfg.db_path)
    ensure_table(con)
    since = dbm.get_setting(con, "push_reg_since") or "24h"
    s = session or _new_session()
    try:
        r = s.get(reg_url(cfg) + "/json", params={"poll": "1", "since": since}, timeout=20)
    except requests.RequestException as e:
        con.close()
        log.debug(f"알림 등록 우편함 접속 실패: {e}")
        return 0
    if r.status_code != 200:
        con.close()
        log.debug(f"알림 등록 우편함 HTTP {r.status_code}")
        return 0
    added, last_id, welcome, seen = 0, None, [], 0
    for line in r.text.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("event") != "message":
            continue
        last_id = ev.get("id") or last_id
        req, role = _open_msg(ev.get("message"), admin_pw, view_key)
        if req is None:   # 열쇠를 모르는 요청·깨진 요청은 무시
            continue
        if req.get("t") == "seen":
            seen += record_seen(con, req)
            continue
        if req.get("t") == "cmd":
            if role != "admin":   # 보기 전용 앱(설치 앱·초대 링크)은 조작 요청을 보낼 수 없다
                continue
            if on_cmd is not None:
                on_cmd(req)
            else:   # 지금 처리할 곳이 없으면 쌓아 두었다가 다음 처리 때 꺼낸다(요청이 사라지지 않게)
                q = json.loads(dbm.get_setting(con, "cmd_queue") or "[]")
                dbm.set_setting(con, "cmd_queue", json.dumps((q + [req])[-50:], ensure_ascii=False))
            continue
        sub = req.get("sub") if isinstance(req, dict) else None
        if not valid_sub(sub):
            continue
        if req.get("t") == "unsub":
            con.execute("DELETE FROM push_subs WHERE endpoint=?", (sub["endpoint"],))
            con.execute("DELETE FROM push_pending WHERE endpoint=?", (sub["endpoint"],))
            if req.get("dev"):
                con.execute("UPDATE app_users SET notif='off', endpoint=NULL WHERE dev=?", (_clip(req.get("dev")),))
                seen += 1
            continue
        if req.get("dev"):   # 알림 켠 기기를 사용자 목록과 연결
            if not con.execute("SELECT 1 FROM app_users WHERE dev=?", (_clip(req.get("dev")),)).fetchone():
                record_seen(con, {**req, "notif": "on"})
            con.execute("UPDATE app_users SET notif='on', endpoint=? WHERE dev=?", (sub["endpoint"], _clip(req.get("dev"))))
            seen += 1
        name = str(req.get("name") or "이름 없음")[:40]
        exists = con.execute("SELECT 1 FROM push_subs WHERE endpoint=?", (sub["endpoint"],)).fetchone()
        if not exists and needs_approval(cfg):   # 새 기기는 관리자 승인 뒤에 등록
            con.execute("INSERT INTO push_pending(endpoint,sub_json,name,dev,requested_at) VALUES(?,?,?,?,?) "
                        "ON CONFLICT(endpoint) DO UPDATE SET sub_json=excluded.sub_json, name=excluded.name, dev=excluded.dev",
                        (sub["endpoint"], json.dumps({"endpoint": sub["endpoint"], "keys": sub["keys"]}), name,
                         _clip(req.get("dev")) or None, iso(now_kst())))
            seen += 1
            continue
        con.execute("INSERT INTO push_subs(endpoint,sub_json,name,created_at) VALUES(?,?,?,?) "
                    "ON CONFLICT(endpoint) DO UPDATE SET sub_json=excluded.sub_json, name=excluded.name",
                    (sub["endpoint"], json.dumps({"endpoint": sub["endpoint"], "keys": sub["keys"]}), name, iso(now_kst())))
        if not exists:
            added += 1
            welcome.append(sub)
    if seen:
        dbm.set_setting(con, "app_users_changed", f"{iso(now_kst())}#{last_id}")
    if last_id:
        dbm.set_setting(con, "push_reg_since", last_id)
    con.commit()
    con.close()
    for sub in welcome:
        try:
            send_one(cfg, sub, {**WELCOME, "body": "이제 매일 아침 새 공고 알림을 받습니다."}, session=session)
        except Exception as e:  # noqa: BLE001
            log.error(f"등록 확인 알림 실패: {mask_secrets(str(e))[:150]}")
    if added:
        log.info(f"알리미 앱 알림 새 등록 {added}대")
    return added


REG_CODE_PREFIX = "FDREG1:"


def forward_reg_code(cfg, code: str, session=None) -> str:
    """휴대폰이 우편함에 접속하지 못해 보여 준 '등록 코드'를 PC가 대신 우편함에 넣는다.
    코드는 휴대폰이 앱 열쇠로 암호화한 알림 등록 요청 그대로라, 열쇠로 열리는 등록 요청만 받는다.
    넣은 뒤에는 보통 등록과 같다(새 기기면 관리자 화면에서 승인해야 알림이 감)."""
    import base64
    import binascii

    code = "".join(str(code or "").split())
    if code.startswith(REG_CODE_PREFIX):
        code = code[len(REG_CODE_PREFIX):]
    try:
        raw = base64.b64decode(code, validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raise ValueError("등록 코드 형식이 아닙니다. 휴대폰에 나온 코드를 빠짐없이 붙여넣어 주세요.") from None
    req, _role = _open_msg(raw, env_secret(ENV_APP_PASSWORD), viewer_key())
    if req is None or req.get("t") != "sub" or not valid_sub(req.get("sub")):
        raise ValueError("이 프로그램의 앱 열쇠로 열리는 알림 등록 코드가 아닙니다.")
    s = session or _new_session()
    r = s.post(reg_url(cfg), data=raw.encode("utf-8"), timeout=20)
    if not 200 <= r.status_code < 300:
        raise ValueError(f"알림 우편함에 넣지 못했습니다(HTTP {r.status_code}).")
    name = str(req.get("name") or "이름 없음")[:40]
    return name


def _open_msg(raw, admin_pw, view_key):
    """우편함 글을 연다. (내용, 'admin'|'viewer') 또는 (None, None). 관리자 비밀번호로 열리면 관리자 요청."""
    from .mobile import decrypt_json

    try:
        env = json.loads(raw or "")
    except ValueError:
        return None, None
    for role, k in (("admin", admin_pw), ("viewer", view_key)):
        if not k or (role == "viewer" and k == admin_pw):
            continue
        try:
            req = decrypt_json(env, k)
        except Exception:  # noqa: BLE001
            continue
        return (req, role) if isinstance(req, dict) else (None, None)
    return None, None


def take_queued_cmds(cfg) -> list[dict]:
    from . import db as dbm

    con = dbm.connect(cfg.db_path)
    try:
        q = json.loads(dbm.get_setting(con, "cmd_queue") or "[]")
        if q:
            dbm.del_setting(con, "cmd_queue")
        return q
    finally:
        con.close()


def send_test(cfg, endpoint: str | None = None) -> str:
    """시험 알림. endpoint를 주면(휴대폰 앱에서 요청) 그 휴대폰에만, 없으면(PC 화면) 등록된 모든 휴대폰에."""
    if not push_ready(cfg):
        return "알리미 앱 알림이 아직 설정되지 않았습니다."
    # 시험 알림은 알림만 뜨게 한다(누르면 닫히기만 하고 앱은 열지 않음, '최근 알림' 기록에도 남기지 않음)
    ok, bad, gone = send_all(cfg, {"title": "🔔 공고 알리미 시험 알림", "body": "알림이 잘 오는지 확인하는 시험 알림입니다. 따로 하실 일은 없습니다.",
                                   "url": "", "tag": "test", "test": True}, only_endpoint=endpoint)
    if not (ok or bad or gone):
        if endpoint:
            return "요청한 휴대폰이 아직 등록되지 않았습니다(알림 켜기 후 등록 완료 알림을 먼저 받아야 함)."
        return "알림을 받을 휴대폰이 없습니다. 휴대폰 알리미 앱에서 '알림 켜기'를 먼저 누르세요."
    return f"{ok}대에 보냈습니다" + (f", {bad}대 실패" if bad else "") + (f", {gone}대는 앱 삭제·알림 끔으로 목록에서 뺐습니다" if gone else "")

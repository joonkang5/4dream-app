"""PC 웹사이트(메인 모니터링): http://127.0.0.1:8770

- 이 PC 안에서만 열린다(127.0.0.1에만 연결을 받음). 다른 사이트가 몰래 요청을 보내지 못하게 Host와 전용 헤더를 확인한다.
- 공고 검색·필터, 담당자·메모·참여 결정 저장(user_notes, 사용자입력.csv와 같은 자료), 지금 수집, 보고서 PDF,
  알리미 앱 알림 받는 휴대폰 관리, 수집 상태를 한 화면에서 본다.
- 켜져 있는 동안 1분마다 휴대폰의 '알림 켜기' 요청을 받아 온다.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import db as dbm
from .logutil import log, mask_secrets, setup_logging

STATIC = Path(__file__).resolve().parent / "web_static"
_cache = {"key": None, "body": None}
_cache_lock = threading.Lock()
_run_proc = {"p": None}


# ------------------------------------------------------------------ 자료 만들기
def _cache_key(con):
    last = con.execute("SELECT MAX(id) FROM runs WHERE status IN ('success','partial','failed')").fetchone()[0]
    notes = con.execute("SELECT MAX(updated_at), COUNT(*) FROM user_notes").fetchone()
    return (last, notes[0], notes[1])


def build_payload(cfg, con) -> dict:
    from .mobile import _slim, app_enabled, app_url
    from .push import list_subs, list_users, push_ready
    from .report import build_report_data
    from .scheduler import schedule_state

    last = con.execute("SELECT id, started_at FROM runs WHERE status IN ('success','partial','failed') ORDER BY id DESC LIMIT 1").fetchone()
    from .mobile import admin_url, invite_link

    base = {"app": {"url": app_url(cfg), "ready": app_enabled(cfg), "push": push_ready(cfg), "invite": invite_link(cfg),
                    "admin": admin_url(cfg)},
            "users": list_users(con),
            "subs": [{k: s[k] for k in ("endpoint", "name", "created_at", "last_ok_at", "last_error", "fails")} for s in list_subs(con)],
            "company": cfg.get("company_name"), "cloud": _cloud_info(cfg)}
    if not last:
        return {**base, "empty": True, "notices": [], "runs": []}
    from .timeutil import parse_iso

    # 마지막 수집 시점 기준으로 보여 준다(다음 날 아침 수집 전에 열어도 '오늘 새 공고'·PDF가 그 수집 기준으로 나옴)
    d = build_report_data(cfg, con, last["id"], parse_iso(last["started_at"]))
    new_ids = {x["id"] for x in d["new"]}
    changes = {x["id"]: x.get("changes", []) for x in d["changed"]}
    items = []
    for x in d["all"]:
        y = _slim(x)
        for k in ("done", "elig_override", "last_checked", "verify_note", "notice_ord"):
            if x.get(k):
                y[k] = x[k]
        y["is_new"] = x["id"] in new_ids
        if x["id"] in changes:
            y["changes"] = changes[x["id"]]
        items.append(y)
    runs = [dict(r) for r in con.execute(
        "SELECT id, trigger, scheduled_at, started_at, finished_at, status, current_stage, note FROM runs ORDER BY id DESC LIMIT 15")]
    for r in runs:
        r["stages"] = [dict(s) for s in con.execute("SELECT stage, status, detail FROM run_stages WHERE run_id=? ORDER BY rowid", (r["id"],))]
    sch = schedule_state(con)
    pdf = Path(d["pdf_path"])
    return {**base, "empty": False, "day": d["day"], "date": d["date"], "generated_at": d["generated_at"],
            "determinate": d["determinate"], "det_note": d["det_note"], "exec": d["exec"],
            "counts": {"new": len(d["new"]), "changed": len(d["changed"]), "imminent": len(d["imminent"]), "priority": len(d["priority"])},
            "top3": [x["id"] for x in d["top3"]], "sources": d["sources"], "notices": items, "runs": runs,
            "pdf": pdf.name if pdf.exists() else None, "docs_missing": d["company_docs_missing"],
            "https_evidence": (json.loads(dbm.get_setting(con, "https_evidence") or "[]") or [None])[-1],
            "schedule": {"daily": sch["daily_time"], "next": sch["next"].strftime("%Y-%m-%d %H:%M") if sch["next"] else None}}


def _cloud_info(cfg) -> dict:
    from .cloud import cloud_client, requested_at

    if not cloud_client(cfg):
        return {"on": False}
    m = cfg.data_dir / "cloud_state_sha.txt"
    pulled = None
    if m.exists():
        from datetime import datetime

        from .timeutil import KST

        pulled = datetime.fromtimestamp(m.stat().st_mtime, KST).strftime("%Y-%m-%d %H:%M")
    return {"on": True, "repo": cfg.get("app_repo"), "actions": f"https://github.com/{cfg.get('app_repo')}/actions",
            "pulled": pulled, "requested": requested_at(cfg), "schedule": cfg.get("schedule_time_kst")}


def payload_bytes(cfg) -> bytes:
    con = dbm.connect(cfg.db_path)
    try:
        from .push import ensure_table

        ensure_table(con)
        key = (_cache_key(con) + tuple(con.execute("SELECT COUNT(*), MAX(created_at), MAX(last_ok_at) FROM push_subs").fetchone())
               + tuple(con.execute("SELECT COUNT(*), MAX(last_seen), SUM(opens) FROM app_users").fetchone()))
        with _cache_lock:
            if _cache["key"] == key:
                return _cache["body"]
        body = json.dumps(build_payload(cfg, con), ensure_ascii=False, default=str).encode("utf-8")
        with _cache_lock:
            _cache.update(key=key, body=body)
        return body
    finally:
        con.close()


def run_status(cfg) -> dict:
    con = dbm.connect(cfg.db_path)
    try:
        r = con.execute("SELECT id, status, current_stage, started_at, finished_at FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        running = bool(_run_proc["p"] and _run_proc["p"].poll() is None) or bool(r and r["status"] == "running")
        out = {"running": running, "last": dict(r) if r else None}
        from .cloud import cloud_client, requested_at

        if cloud_client(cfg):
            req = requested_at(cfg)
            out["cloud"] = True
            out["requested"] = req if req and (not r or (r["started_at"] or "") < req) else None
        if r:
            out["stages"] = [dict(s) for s in con.execute("SELECT stage, status, detail FROM run_stages WHERE run_id=? ORDER BY rowid", (r["id"],))]
        return out
    finally:
        con.close()


def start_run(cfg) -> str:
    p = _run_proc["p"]
    if p and p.poll() is None:
        return "이미 수집 중입니다."
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    _run_proc["p"] = subprocess.Popen([sys.executable, "-m", "fordream_monitor", "run", "--trigger", "manual"],  # noqa: S603
                                      cwd=str(cfg.root), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                      creationflags=flags)
    return "수집을 시작했습니다."


# ------------------------------------------------------------------ 웹 서버
def _fresh(cfg):
    """설정을 요청마다 다시 읽는다(웹사이트가 켜진 채로 메뉴에서 설정을 바꿔도 바로 반영)."""
    from .config import load_config

    try:
        return load_config(cfg.root, sample=cfg.sample)
    except Exception:  # noqa: BLE001
        return cfg


def make_handler(cfg, port):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class H(BaseHTTPRequestHandler):
        server_version = "FordreamAlimi"

        def log_message(self, fmt, *args):  # noqa: D401 - 콘솔을 조용히
            log.debug("web " + (fmt % args))

        def _send(self, code, body: bytes, ctype="application/json; charset=utf-8", extra=None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"))

        def _host_ok(self):
            if self.headers.get("Host") not in allowed_hosts:  # 다른 이름으로 우회해 들어오는 요청 차단
                self._send(403, b"forbidden", "text/plain")
                return False
            return True

        def do_GET(self):  # noqa: N802
            if not self._host_ok():
                return
            c = _fresh(cfg)
            u = urlparse(self.path)
            try:
                if u.path in ("/", "/index.html"):
                    return self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
                if u.path == "/api/data":
                    return self._send(200, payload_bytes(c))
                if u.path == "/api/run-status":
                    return self._json(run_status(c))
                if u.path == "/files/report":
                    date = (parse_qs(u.query).get("date") or [""])[0]
                    if not re.fullmatch(r"\d{8}", date):
                        return self._send(400, b"bad date", "text/plain")
                    from .report import pdf_name

                    p = c.reports_dir / date / pdf_name(c, date)
                    if not p.exists():
                        return self._send(404, "보고서 PDF가 없습니다.".encode(), "text/plain; charset=utf-8")
                    return self._send(200, p.read_bytes(), "application/pdf")
                return self._send(404, b"not found", "text/plain")
            except Exception as e:  # noqa: BLE001
                log.error(f"웹사이트 오류: {mask_secrets(str(e))}")
                return self._json({"error": mask_secrets(str(e))[:300]}, 500)

        def do_POST(self):  # noqa: N802
            if not self._host_ok():
                return
            # 다른 웹사이트는 이 헤더를 붙여 보낼 수 없다(브라우저 보안 규칙) → 이 화면에서 보낸 요청만 받음
            if self.headers.get("X-FDM") != "1":
                return self._send(403, b"forbidden", "text/plain")
            n = int(self.headers.get("Content-Length") or 0)
            if n > 100_000:
                return self._send(413, b"too large", "text/plain")
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._send(400, b"bad json", "text/plain")
            try:
                return self._json(handle_post(_fresh(cfg), urlparse(self.path).path, body))
            except Exception as e:  # noqa: BLE001
                log.error(f"웹사이트 오류: {mask_secrets(str(e))}")
                return self._json({"ok": False, "msg": mask_secrets(str(e))[:300]}, 500)

    return H


def handle_post(cfg, path: str, body: dict) -> dict:
    from .cloud import CloudError, cloud_client

    if cloud_client(cfg) and path in ("/api/run", "/api/push-test", "/api/push-sync", "/api/app-publish"):
        from .cloud import hybrid, pull_state, request_run, send_cmd

        try:
            if path == "/api/run" and hybrid(cfg):
                return {"ok": True, "msg": start_run(cfg) + " 이 PC에서 수집한 뒤 서버에 올리고 알림을 보냅니다."}
            if path == "/api/run":
                return {"ok": True, "msg": request_run(cfg)}
            if path == "/api/push-test":
                send_cmd(cfg, "test")
                return {"ok": True, "msg": "GitHub 서버에 시험 알림을 요청했습니다. 10~20분 안에 휴대폰에 옵니다."}
            if path == "/api/app-publish":
                send_cmd(cfg, "publish")
                return {"ok": True, "msg": "GitHub 서버에 앱 자료 다시 올리기를 요청했습니다."}
            got = pull_state(cfg, force=True)
            with _cache_lock:
                _cache.update(key=None)
            return {"ok": True, "msg": "서버의 최신 자료를 받았습니다." if got else "서버 자료가 아직 그대로입니다."}
        except CloudError as e:
            return {"ok": False, "msg": str(e)}
    if path == "/api/reg-code":
        from .push import forward_reg_code

        try:
            name = forward_reg_code(cfg, str(body.get("code") or "")[:20000])
        except ValueError as e:
            return {"ok": False, "msg": str(e)}
        return {"ok": True, "msg": f"'{name}' 휴대폰의 알림 등록 요청을 넣었습니다. 1~2분 뒤 관리자 화면의 '승인 대기'에서 승인하세요."}
    if path == "/api/note":
        from .usernotes import export_user_csv, set_note

        nid = int(body.get("id"))
        vals = {k: str(body.get(k) or "")[:500] for k in ("owner", "memo", "decision", "done") if k in body}
        if "elig" in body:
            vals["elig_override"] = str(body.get("elig") or "")[:20]
        con = dbm.connect(cfg.db_path)
        try:
            if not con.execute("SELECT 1 FROM notices WHERE id=?", (nid,)).fetchone():
                return {"ok": False, "msg": "없는 공고입니다."}
            changed = set_note(con, nid, **vals)
            con.commit()
            if changed:
                export_user_csv(cfg, con)
        finally:
            con.close()
        if changed and cloud_client(cfg):
            from .cloud import note_to_server

            try:
                note_to_server(cfg, nid, vals)
            except CloudError as e:
                return {"ok": False, "msg": f"이 PC에는 저장했지만 서버로 보내지 못했습니다: {e}"}
            return {"ok": True, "msg": "저장했습니다(서버에도 10~20분 안에 반영)."}
        return {"ok": True, "msg": "저장했습니다." if changed else "바뀐 내용이 없습니다."}
    if path == "/api/run":
        return {"ok": True, "msg": start_run(cfg)}
    if path == "/api/push-test":
        from .push import send_test, sync_registrations

        sync_registrations(cfg)
        return {"ok": True, "msg": send_test(cfg)}
    if path == "/api/push-sync":
        from .push import sync_registrations

        n = sync_registrations(cfg)
        return {"ok": True, "msg": f"새로 등록된 휴대폰 {n}대"}
    if path == "/api/push-remove":
        from .push import remove_sub

        con = dbm.connect(cfg.db_path)
        try:
            ok = remove_sub(con, str(body.get("endpoint") or ""))
        finally:
            con.close()
        if cloud_client(cfg):
            from .cloud import send_cmd

            try:
                send_cmd(cfg, "remove", endpoint=str(body.get("endpoint") or ""))
            except CloudError as e:
                return {"ok": False, "msg": str(e)}
        return {"ok": ok, "msg": "목록에서 뺐습니다." if ok else "이미 없습니다."}
    if path == "/api/app-publish":
        from .mobile import publish_app
        from .report import build_report_data

        con = dbm.connect(cfg.db_path)
        try:
            last = con.execute("SELECT id, started_at FROM runs WHERE status IN ('success','partial') ORDER BY id DESC LIMIT 1").fetchone()
            if not last:
                return {"ok": False, "msg": "아직 완료된 수집이 없습니다."}
            from .timeutil import parse_iso

            d = build_report_data(cfg, con, last["id"], parse_iso(last["started_at"]))
            msg = publish_app(cfg, d, send_notify=False)
        finally:
            con.close()
        return {"ok": True, "msg": msg}
    return {"ok": False, "msg": "알 수 없는 요청"}


def _pc_mailbox(c):
    """PC가 수집할 때: 알림 등록과 휴대폰 요청(시험 알림·지금 수집·설정·메모)을 처리한다."""
    from .cloud import handle_cmds
    from .push import sync_registrations, take_queued_cmds

    cmds = take_queued_cmds(c)
    sync_registrations(c, on_cmd=cmds.append)
    res = {}
    if cmds:
        res = handle_cmds(c, cmds)
        if res["run"]:
            start_run(c)
        elif res["publish"]:
            handle_post(c, "/api/app-publish", {})
        with _cache_lock:
            _cache.update(key=None)
    from .cloud import admin_due, mark_admin_published

    if res.get("admin") or admin_due(c):   # 앱 사용 기록이 바뀌었으면 관리자 웹 자료도 갱신(10분에 한 번까지, 승인·거절은 바로)
        from .mobile import publish_admin

        try:
            publish_admin(c)
            mark_admin_published(c)
        except Exception as e:  # noqa: BLE001
            log.debug(f"관리자 자료 갱신 실패: {mask_secrets(str(e))}")
    with _cache_lock:
        _cache.update(key=None)


def _poll_registrations(cfg, stop: threading.Event):
    """PC가 수집할 때: 1분마다 알림 등록 요청을 받는다. 서버 사용 중: 3분마다 서버 자료를 받는다."""
    from .cloud import cloud_client, pull_state
    from .config import load_config
    from .push import push_ready, sync_registrations

    first = True
    while first or not stop.wait(60):
        try:
            c = load_config(cfg.root)
            if cloud_client(c):
                from .cloud import hybrid, pc_relay

                if hybrid(c) and not first and not (_run_proc["p"] and _run_proc["p"].poll() is None):
                    r = pc_relay(c)   # PC가 켜져 있으면 알림 승인·요청을 1~2분 안에 처리
                    if r["did"]:
                        with _cache_lock:
                            _cache.update(key=None)
                    if r["run"]:
                        start_run(c)
                if first or int(time.time() // 60) % 3 == 0:
                    if pull_state(c):
                        with _cache_lock:
                            _cache.update(key=None)
                        from .cloud import hybrid, pc_run_wanted, sync_schedule

                        if hybrid(c):
                            c = load_config(cfg.root)
                            sync_schedule(c, progress=log.info)
                            if pc_run_wanted(c) and not first:
                                start_run(c)   # 관리자 화면·휴대폰의 '지금 수집' 요청
            elif push_ready(c) and not first:
                _pc_mailbox(c)
        except Exception as e:  # noqa: BLE001
            log.debug(f"알림 등록·서버 자료 확인 실패: {mask_secrets(str(e))}")
        first = False


def serve(cfg, open_browser=True) -> int:
    setup_logging(cfg.log_dir, False)
    port = int(cfg.get("web_port", 8770))
    url = f"http://127.0.0.1:{port}/"
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(cfg, port))
    except OSError:
        # 이미 켜져 있음(PC 켤 때 자동 시작 등) → 브라우저만 연다
        print(f"웹사이트가 이미 켜져 있습니다: {url}")
        if open_browser:
            webbrowser.open(url)
        return 0
    try:
        from . import db as _db
        from .store import prune_irrelevant

        _c = _db.connect(cfg.db_path)
        try:
            prune_irrelevant(_c)
        finally:
            _c.close()
    except Exception:  # noqa: BLE001
        pass
    stop = threading.Event()
    threading.Thread(target=_poll_registrations, args=(cfg, stop), daemon=True).start()
    print("=" * 56)
    print(f" 공고 알리미 PC 웹사이트가 켜졌습니다: {url}")
    print(" 이 창을 닫으면 웹사이트도 꺼집니다(자동 시작을 등록했다면 창 없이 계속 켜져 있음).")
    print("=" * 56)
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        httpd.server_close()
    return 0


def wait_until_up(port, timeout=5.0) -> bool:  # 시험용
    import socket

    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.1)
    return False

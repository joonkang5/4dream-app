"""휴대폰 앱(홈 화면 앱) 게시와 휴대폰 알림.

흐름: 수집이 끝나면
  1) 앱에 보여 줄 공고 데이터를 만든다(build_app_data)
  2) 앱 비밀번호로 암호화한다(AES-256-GCM, 비밀번호→키는 PBKDF2-SHA512) → data.enc.json
  3) 앱 화면 파일과 함께 GitHub 저장소(GitHub Pages)에 올린다(publish_github)
  4) 알리미 앱에서 '알림 켜기'한 휴대폰들에 웹 푸시 알림을 보낸다(push.notify_all)

앱 저장소는 공개 저장소여도 공고 내용은 암호화되어 있어 비밀번호 없이는 읽을 수 없다.
비밀번호·토큰은 환경변수(FORDREAM_APP_PASSWORD, FORDREAM_GITHUB_TOKEN)로만 읽는다.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
from pathlib import Path

import requests

from .config import ENV_APP_PASSWORD, ENV_GITHUB_TOKEN, env_secret, viewer_key
from .logutil import log, mask_secrets
from .timeutil import now_kst

APP_STATIC = Path(__file__).resolve().parent / "app_static"
DATA_FILE = "data.enc.json"
KDF_ITER = 210_000
GH_API = "https://api.github.com"

# 앱으로 보내는 공고 항목(관리 페이지의 notice_dict에서 필요한 것만)
NOTICE_KEYS = ["id", "title", "org", "stage", "fields", "notice_no", "posted", "first_seen", "deadline", "deadline_at",
               "opinion_deadline_at", "planned_period", "apply_period", "days_left", "budget", "budget_note",
               "eligibility", "tasks", "url", "status", "notice_kind", "priority", "priority_reason", "fit",
               "fit_reason", "elig", "elig_reason", "actions", "verify", "is_watch", "group_id", "source_id",
               "owner", "memo", "decision"]
# 보기 전용 앱에는 PC 관리대장의 내부 메모(담당·결정·메모)를 보내지 않는다
INTERNAL_KEYS = ("owner", "memo", "decision")
ADMIN_FILE = "admin.enc.json"


def _new_session():
    return requests.Session()


class AppPublishError(Exception):
    pass


def app_enabled(cfg) -> bool:
    # 테스트 샘플 실행은 휴대폰 앱에 올리지 않는다(실데이터 앱을 덮어쓰지 않게)
    # app_publish_here=False: 서버가 게시를 맡은 PC(겹쳐 올리지 않게)
    return bool((cfg.get("app_repo") or "").strip()) and not cfg.sample and cfg.get("app_publish_here", True) is not False


def invite_link(cfg) -> str:
    """비밀번호 입력 없이 열리는 초대 링크. '#' 뒤(비밀번호)는 GitHub 서버로 전송되지 않고 휴대폰 안에서만 쓰인다.
    이 링크를 받은 사람은 누구나 앱을 열 수 있으므로 팀원에게만 보낸다."""
    from urllib.parse import quote

    pw, url = viewer_key(), app_url(cfg)
    return f"{url}#k={quote(pw, safe='')}" if pw and url else ""


def admin_url(cfg) -> str:
    """관리자 모니터링 웹(어디서나 열림, 앱 비밀번호로 잠김)."""
    u = app_url(cfg)
    return (u.rstrip("/") + "/admin.html") if u else ""


def app_url(cfg) -> str:
    u = (cfg.get("app_url") or "").strip()
    if u:
        return u
    repo = (cfg.get("app_repo") or "").strip()
    if "/" not in repo:
        return ""
    owner, name = repo.split("/", 1)
    return f"https://{owner.lower()}.github.io/{name}/"


# ------------------------------------------------------------------ 데이터
def _slim(x: dict) -> dict:
    """빈 값과 '확인 필요' 자격 항목은 빼서 휴대폰으로 보내는 양을 줄인다(앱은 없는 값을 빈칸으로 표시)."""
    y = {}
    for k in NOTICE_KEYS:
        v = x.get(k)
        if k == "eligibility" and isinstance(v, dict):
            v = {a: b for a, b in v.items() if b and b != "확인 필요"}
        if v in (None, "", [], {}) or v is False:
            continue
        y[k] = v
    return y


def build_app_data(cfg, d: dict) -> dict:
    """report.build_report_data()의 결과(d)를 앱용으로 줄인다."""
    from datetime import timedelta

    from .timeutil import parse_iso

    keep_days = int(cfg.get("app_keep_days", 90))
    cut = now_kst() - timedelta(days=keep_days)
    new_ids = {x["id"] for x in d["new"]}
    changes = {x["id"]: x.get("changes", []) for x in d["changed"]}
    items = []
    for x in d["all"]:
        first = parse_iso(_iso_from_label(x.get("first_seen")))
        recent = first is None or first >= cut
        if x["status"] in ("진행", "계획") or recent or x["id"] in new_ids or x["id"] in changes:
            y = {k: v for k, v in _slim(x).items() if k not in INTERNAL_KEYS}
            y["is_new"] = x["id"] in new_ids
            y["changes"] = changes.get(x["id"], [])
            items.append(y)
    srcs = [{"name": s["name"], "label": s["label"], "status": s["status"], "kept": s["kept"], "error": s["error"][:200],
             "last_complete": s["last_complete"]}
            for s in d["sources"] if s["status"] in ("success", "partial", "failed", "key_missing")]
    return {
        "v": 1, "day": d["day"], "generated_at": d["generated_at"], "sample": d["sample"], "company": d["company"],
        "determinate": d["determinate"], "det_note": d["det_note"], "exec": d["exec"], "kakao": d["kakao"],
        "counts": {"new": len(d["new"]), "changed": len(d["changed"]), "imminent": len(d["imminent"]),
                   "priority": len(d["priority"])},
        "top3": [x["id"] for x in d["top3"]], "imminent": [x["id"] for x in d["imminent"]],
        "sources": srcs, "notices": items, "keep_days": keep_days, "push": push_info(cfg),
        "server": server_info(cfg),
    }


def server_info(cfg) -> dict:
    """앱의 '원격 조작' 카드에 쓰는 값. cloud=True면 GitHub 서버가 수집하고 휴대폰 요청을 받는다."""
    from .cloud import in_cloud

    from . import db as dbm

    last_auto = None
    try:
        con = dbm.connect(cfg.db_path)
        r = con.execute("SELECT scheduled_at, started_at, status FROM runs WHERE trigger='scheduled' AND scheduled_at IS NOT NULL "
                        "ORDER BY id DESC LIMIT 1").fetchone()
        con.close()
        if r:
            last_auto = {"scheduled": r["scheduled_at"][:16].replace("T", " "), "started": r["started_at"][:16].replace("T", " "),
                         "status": r["status"]}
    except Exception:  # noqa: BLE001
        pass
    from .cloud import SCHEDULE_CHOICES
    from .notifytime import notify_time

    return {"cloud": in_cloud() or bool(cfg.get("cloud_mode")), "schedule": cfg.get("schedule_time_kst") or "07:00",
            "last_auto": last_auto, "pc_collect": bool(cfg.get("pc_collect")),
            "push_when_empty": bool(cfg.get("push_when_empty")),
            "notify": notify_time(cfg), "choices": list(SCHEDULE_CHOICES)}


def push_info(cfg) -> dict | None:
    """앱이 '알림 켜기'에 쓰는 값(암호화된 자료 안에만 들어감): 공개키, 등록 요청을 보낼 우편함 주소."""
    from .push import push_ready, reg_url, vapid_public_key

    if not push_ready(cfg):
        return None
    return {"key": vapid_public_key(cfg), "reg": reg_url(cfg)}


def _iso_from_label(s):
    """fmt_kst 표기('2026-12-09 07:00')를 ISO로 바꾼다. 실패하면 None."""
    if not s or len(s) < 10 or not s[:4].isdigit():
        return None
    return s[:10] + "T" + (s[11:16] if len(s) >= 16 else "00:00") + ":00+09:00"


# ------------------------------------------------------------------ 암호화
def encrypt_json(obj, password: str) -> dict:
    """브라우저 WebCrypto(PBKDF2 + AES-GCM)로 풀 수 있는 형식으로 암호화한다."""
    # 공고가 수천 건이면 수 MB가 되므로 gzip으로 줄인 뒤 암호화한다(브라우저 DecompressionStream으로 풂)
    raw = gzip.compress(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), mtime=0)
    return encrypt_bytes(raw, password, z="gzip")


def encrypt_bytes(raw: bytes, password: str, z: str | None = None) -> dict:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not password:
        raise AppPublishError("앱 비밀번호가 설정되지 않았습니다(휴대폰앱_설정.bat).")
    salt, iv = os.urandom(16), os.urandom(12)
    key = hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), salt, KDF_ITER, dklen=32)
    ct = AESGCM(key).encrypt(iv, raw, None)  # 암호문 뒤에 16바이트 인증 태그(WebCrypto와 같은 배치)
    b = lambda v: base64.b64encode(v).decode("ascii")  # noqa: E731
    env = {"v": 1, "alg": "AES-256-GCM", "kdf": "PBKDF2-SHA512", "iter": KDF_ITER, "salt": b(salt), "iv": b(iv), "ct": b(ct)}
    if z:
        env["z"] = z
    return env


def decrypt_json(env: dict, password: str):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    d = lambda v: base64.b64decode(v)  # noqa: E731
    key = hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), d(env["salt"]), int(env["iter"]), dklen=32)
    raw = AESGCM(key).decrypt(d(env["iv"]), d(env["ct"]), None)
    if env.get("z") == "gzip":
        raw = gzip.decompress(raw)
    return json.loads(raw.decode("utf-8"))


# ------------------------------------------------------------------ 파일 만들기
def site_files(cfg, data: dict, view_key: str, admin: dict | None = None, admin_pw: str | None = None) -> dict[str, bytes]:
    files = {}
    for p in sorted(APP_STATIC.rglob("*")):
        if p.is_file():
            files[p.relative_to(APP_STATIC).as_posix()] = p.read_bytes()
    files[DATA_FILE] = json.dumps(encrypt_json(data, view_key), separators=(",", ":")).encode("ascii")
    if admin is not None and admin_pw:
        files[ADMIN_FILE] = json.dumps(encrypt_json(admin, admin_pw), separators=(",", ":")).encode("ascii")
    files[".nojekyll"] = b""
    return files


def write_local(cfg, files: dict[str, bytes]) -> Path:
    out = cfg.output_dir / "app"
    for name, content in files.items():
        p = out / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
    return out


# ------------------------------------------------------------------ GitHub 게시
def _blob_sha(content: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(content) + content).hexdigest()  # noqa: S324 - git 형식 비교용


def publish_github(cfg, files: dict[str, bytes], token: str, session=None, repo=None, branch=None,
                   delete_missing_under: str | None = None) -> tuple[int, int]:
    """바뀐 파일만 저장소에 올린다. (올린 수, 그대로인 수)를 돌려준다.
    delete_missing_under를 주면 그 폴더 아래에서 files에 없는 원격 파일은 지운다."""
    repo = (repo or cfg.get("app_repo") or "").strip()
    branch = branch or cfg.get("app_branch") or "main"
    if not token:
        raise AppPublishError("GitHub 토큰이 설정되지 않았습니다(휴대폰앱_설정.bat).")
    s = session or _new_session()
    h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
         "User-Agent": "fordream-monitor"}
    timeout = int(cfg.get("http_timeout_sec", 30))
    r = s.get(f"{GH_API}/repos/{repo}/git/trees/{branch}?recursive=1", headers=h, timeout=timeout)
    if r.status_code == 404:
        # 빈 저장소이거나(첫 파일 전) 저장소 이름·권한이 잘못됨
        rr = s.get(f"{GH_API}/repos/{repo}", headers=h, timeout=timeout)
        if rr.status_code != 200:
            raise AppPublishError(f"저장소 '{repo}'를 찾을 수 없거나 토큰에 권한이 없습니다(HTTP {rr.status_code}).")
        remote = {}
    elif r.status_code == 409:  # 완전히 빈 저장소
        remote = {}
    elif r.status_code in (401, 403):
        raise AppPublishError(f"GitHub 토큰이 거부되었습니다(HTTP {r.status_code}). 토큰 만료나 권한(Contents 읽기/쓰기)을 확인하세요.")
    else:
        r.raise_for_status()
        remote = {t["path"]: t["sha"] for t in r.json().get("tree", []) if t.get("type") == "blob"}
    stamp = now_kst().strftime("%Y-%m-%d %H:%M")
    up = same = 0
    for name, content in files.items():
        if remote.get(name) == _blob_sha(content):
            same += 1
            continue
        body = {"message": f"앱 데이터 갱신 {stamp}", "content": base64.b64encode(content).decode("ascii"), "branch": branch}
        if name in remote:
            body["sha"] = remote[name]
        pr = s.put(f"{GH_API}/repos/{repo}/contents/{name}", headers=h, json=body, timeout=timeout)
        if pr.status_code not in (200, 201):
            raise AppPublishError(f"'{name}' 올리기 실패(HTTP {pr.status_code}): {mask_secrets(pr.text[:300])}")
        up += 1
    if delete_missing_under is not None:
        for name, sha in remote.items():
            if name.startswith(delete_missing_under) and name not in files:
                dr = s.request("DELETE", f"{GH_API}/repos/{repo}/contents/{name}", headers=h,
                               json={"message": f"정리 {stamp}", "sha": sha, "branch": branch}, timeout=timeout)
                if dr.status_code != 200:
                    raise AppPublishError(f"'{name}' 지우기 실패(HTTP {dr.status_code})")
    return up, same


# ------------------------------------------------------------------ 관리자 모니터링
def build_admin_data(cfg, data: dict | None = None) -> dict:
    """관리자 웹(admin.html)에 보여 줄 것: 앱 사용자, 알림 등록 기기, 서버 상태, 최근 알림. 관리자 비밀번호로만 열린다."""
    from . import db as dbm
    from .push import list_subs, list_users, recent_alerts

    con = dbm.connect(cfg.db_path)
    try:
        users = list_users(con)
        from .push import list_pending

        pending = list_pending(con)
        subs = [{"name": s["name"], "created_at": s["created_at"], "last_ok_at": s["last_ok_at"],
                 "fails": s["fails"], "last_error": (s["last_error"] or "")[:120]} for s in list_subs(con)]
        runs = [dict(r) for r in con.execute(
            "SELECT trigger, scheduled_at, started_at, finished_at, status FROM runs ORDER BY id DESC LIMIT 10")]
        alerts = recent_alerts(con)[:20]
    finally:
        con.close()
    srv = {**server_info(cfg), "push": push_info(cfg)}
    if data is not None:
        srv.update(generated_at=data.get("generated_at"), counts=data.get("counts"))
    return {"v": 1, "at": now_kst().strftime("%Y-%m-%d %H:%M"), "company": cfg.get("company_name"), "users": users,
            "pending": pending, "subs": subs, "runs": runs, "alerts": alerts, "server": srv, "app_url": app_url(cfg)}


def publish_admin(cfg, session=None) -> str:
    """관리자 자료(admin.enc.json)만 다시 올린다(앱 사용 기록이 바뀌었을 때)."""
    admin_pw = env_secret(ENV_APP_PASSWORD)
    if not (admin_pw and app_enabled(cfg)):
        return ""
    files = {ADMIN_FILE: json.dumps(encrypt_json(build_admin_data(cfg), admin_pw), separators=(",", ":")).encode("ascii")}
    write_local(cfg, files)
    up, _same = publish_github(cfg, files, env_secret(ENV_GITHUB_TOKEN), session=session)
    return f"관리자 자료 {up}개 갱신"


# ------------------------------------------------------------------ 한 번에
def publish_app(cfg, d: dict, send_notify=True, session=None) -> str:
    """앱 게시 + 알리미 앱 알림(웹 푸시). 결과 설명 문자열을 돌려준다. 게시 실패는 AppPublishError."""
    from .push import notify_all, sync_registrations

    from . import db as dbm
    from .push import plan_for, recent_alerts

    data = build_app_data(cfg, d)
    password = env_secret(ENV_APP_PASSWORD)
    if send_notify and app_enabled(cfg) and password:
        try:
            sync_registrations(cfg, session=session)   # 그사이 '알림 켜기'한 휴대폰 반영
        except Exception as e:  # noqa: BLE001
            log.error(f"알림 등록 확인 실패: {mask_secrets(str(e))}")
    plans = plan_for(cfg, data) if send_notify and app_enabled(cfg) else None
    # 앱 안 '최근 알림': 이번에 보낼 알림 + 지난 30일 기록(휴대폰이 꺼져 푸시가 만료돼도 앱에서 확인)
    con = dbm.connect(cfg.db_path)
    try:
        now_s = now_kst().strftime("%Y-%m-%d %H:%M")
        data["alerts"] = [{"at": now_s, "title": p["title"], "body": p["body"], "url": p["url"], "ids": ids}
                          for p, _k, _kind, ids in (plans or [])] + recent_alerts(con)
    finally:
        con.close()
    parts = []
    if not password:
        if app_enabled(cfg):
            raise AppPublishError("앱 비밀번호가 설정되지 않았습니다(설정 메뉴의 '알리미 앱').")
        return "알리미 앱 미설정"
    files = site_files(cfg, data, viewer_key() or password, build_admin_data(cfg, data), password)
    out = write_local(cfg, files)
    parts.append(f"공고 {len(data['notices'])}건 암호화")
    if app_enabled(cfg):
        up, same = publish_github(cfg, files, env_secret(ENV_GITHUB_TOKEN), session=session)
        parts.append(f"앱 저장소에 {up}개 파일 갱신({same}개 동일)")
        from .cloud import mark_admin_published

        mark_admin_published(cfg)
        from .cloud import in_cloud

        if in_cloud():   # 서버가 올린 변경도 GitHub Pages에 바로 반영되도록 요청
            from .cloud import GH

            try:
                GH(env_secret(ENV_GITHUB_TOKEN), cfg.get("app_repo"), session=session).request_pages_build()
            except Exception:  # noqa: BLE001
                pass
    else:
        parts.append(f"앱 저장소 미설정 · 이 PC에만 저장({out})")
    if send_notify and app_enabled(cfg):
        try:
            parts.append(notify_all(cfg, data, session=session, plans=plans))
        except Exception as e:  # noqa: BLE001 - 알림 실패가 게시를 실패로 만들지 않게
            log.error(f"앱 알림 실패: {mask_secrets(str(e))}")
            parts.append(f"앱 알림 실패: {mask_secrets(str(e))[:120]}")
    return " · ".join(parts)

"""GitHub 무료 서버(GitHub Actions)에서 수집·알림을 돌린다. PC와 휴대폰이 모두 꺼져 있어도 된다.

구성(앱 저장소 하나에 모두 들어감)
  main 브랜치
    .github/workflows/fordream.yml   10분마다 깨어나는 자동 실행 설정
    engine/                          이 프로그램(공개되어도 되는 코드뿐, 비밀값 없음)
    index.html, data.enc.json ...    휴대폰 앱 화면과 암호화된 공고 자료(GitHub Pages)
  fordream-state 브랜치
    state.bin                        수집 기록(DB)·설정·회사 자료·최근 보고서를 '서버 열쇠'로 암호화한 묶음
                                     (매번 한 커밋으로 덮어써 저장소가 커지지 않음)
  저장소 Secrets(GitHub가 암호화 보관, 로그에도 가려짐)
    DATA_GO_KR_SERVICE_KEY, FORDREAM_APP_PASSWORD, FORDREAM_STATE_KEY, FORDREAM_VAPID_PEM

10분마다 서버가 하는 일(cloud_job)
  1) state.bin을 받아 푼다
  2) 우편함(ntfy)의 휴대폰 요청을 처리한다: 알림 켜기·끄기, 지금 수집, 시험 알림, 설정 바꾸기, PC의 메모 입력
  3) 오늘 정해진 시각(기본 07:00)이 지났는데 아직 오늘 수집을 안 했으면 수집 → 앱 올리기 → 알림
  4) 바뀐 것이 있으면 state.bin을 다시 암호화해 올린다
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path

import requests

from .config import ENV_APP_PASSWORD, ENV_DATA_GO_KR_KEY, ENV_GITHUB_TOKEN, env_secret
from .logutil import log, mask_secrets
from .timeutil import iso, now_kst, parse_iso

STATE_BRANCH = "fordream-state"
STATE_FILE = "state.bin"
WORKFLOW = "fordream.yml"
ENV_STATE_KEY = "FORDREAM_STATE_KEY"
ENV_VAPID_PEM = "FORDREAM_VAPID_PEM"
ENV_IN_CLOUD = "FORDREAM_IN_CLOUD"
GH_API = "https://api.github.com"
PKG_DIR = Path(__file__).resolve().parent
MAGIC = b"FDS1"
REPORT_KEEP = 14
FONT_CANDIDATES = [os.path.expanduser("~/fdm-font/NanumGothic.ttf"), "/usr/share/fonts/truetype/nanum/NanumGothic.ttf"]
SETTABLE = {"push_when_empty": bool, "schedule_time_kst": str}
SCHEDULE_CHOICES = ["06:00", "06:30", "07:00", "07:30", "08:00", "08:30", "09:00",
                    "16:00", "16:30", "17:00", "17:30", "18:00"]

WORKFLOW_YML = """# 포드림 공고 알리미 - GitHub 무료 서버 자동 실행 (PC 프로그램이 자동으로 만든 파일)
# 10분마다 깨어나 휴대폰 요청을 처리하고, 매일 정해진 시각(기본 07:00 KST)이 지나면 그날 수집·알림을 합니다.
name: fordream
on:
  schedule:
    - cron: "*/10 * * * *"
  workflow_dispatch: {}
permissions:
  contents: write
  pages: write
concurrency:
  group: fordream
  cancel-in-progress: false
jobs:
  run:
    runs-on: ubuntu-latest
    timeout-minutes: 50
    steps:
      - uses: actions/checkout@v5
        with:
          sparse-checkout: engine
      - uses: actions/setup-python@v6
        with:
          python-version: "3.12"
          cache: pip
          cache-dependency-path: engine/requirements.txt
      - uses: actions/cache@v4
        id: font
        with:
          path: ~/fdm-font
          key: nanum-font-v1
      - name: Korean font for PDF
        if: steps.font.outputs.cache-hit != 'true'
        run: |
          sudo apt-get update -q > /dev/null && sudo apt-get install -y -q fonts-nanum > /dev/null
          mkdir -p ~/fdm-font && cp /usr/share/fonts/truetype/nanum/NanumGothic*.ttf ~/fdm-font/
      - run: pip install -q -r engine/requirements.txt
      - name: Fordream job
        working-directory: engine
        env:
          FORDREAM_IN_CLOUD: "1"
          PYTHONUTF8: "1"
          FORDREAM_REPO: ${{ github.repository }}
          FORDREAM_GITHUB_TOKEN: ${{ github.token }}
          DATA_GO_KR_SERVICE_KEY: ${{ secrets.DATA_GO_KR_SERVICE_KEY }}
          FORDREAM_APP_PASSWORD: ${{ secrets.FORDREAM_APP_PASSWORD }}
          FORDREAM_VIEWER_KEY: ${{ secrets.FORDREAM_VIEWER_KEY }}
          FORDREAM_STATE_KEY: ${{ secrets.FORDREAM_STATE_KEY }}
          FORDREAM_VAPID_PEM: ${{ secrets.FORDREAM_VAPID_PEM }}
        run: python -m fordream_monitor cloud-job
"""


class CloudError(Exception):
    pass


def in_cloud() -> bool:
    return os.environ.get(ENV_IN_CLOUD) == "1"


def cloud_client(cfg) -> bool:
    """이 PC가 '서버 사용 중' 모드인가(수집은 서버가 하고 PC는 보기·요청만)."""
    return bool(cfg.get("cloud_mode")) and not in_cloud() and not cfg.sample


def hybrid(cfg) -> bool:
    """'PC 수집 + 서버 알림' 모드인가. 국내 공공 API가 해외(GitHub) 서버의 접속을 막아서,
    수집은 국내 PC가 하고 서버는 휴대폰 요청·알림 등록·관리자 화면만 맡는다."""
    return bool(cfg.get("pc_collect"))


def _new_session():
    return requests.Session()


# ------------------------------------------------------------------ GitHub API
class GH:
    def __init__(self, token: str, repo: str, session=None, timeout=30):
        if not token:
            raise CloudError("GitHub 토큰이 없습니다.")
        self.repo, self.s, self.timeout = repo, session or _new_session(), timeout
        self.h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                  "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "fordream-alimi"}

    def _u(self, path):
        return f"{GH_API}/repos/{self.repo}{path}"

    def req(self, method, path, ok=(200, 201, 204), **kw):
        r = self.s.request(method, self._u(path), headers=kw.pop("headers", self.h), timeout=self.timeout, **kw)
        if r.status_code not in ok:
            raise CloudError(f"GitHub {method} {path.split('?')[0]} 실패(HTTP {r.status_code}): {mask_secrets(r.text[:200])}")
        return r

    def branch_sha(self, branch) -> str | None:
        r = self.req("GET", f"/git/ref/heads/{branch}", ok=(200, 404, 409))
        return r.json()["object"]["sha"] if r.status_code == 200 else None

    def get_file(self, branch, path) -> bytes | None:
        h = dict(self.h, Accept="application/vnd.github.raw")
        r = self.req("GET", f"/contents/{path}?ref={branch}", ok=(200, 404), headers=h)
        return r.content if r.status_code == 200 else None

    def put_files(self, branch, files: dict[str, bytes], message: str, orphan=False) -> str:
        """여러 파일을 커밋 하나로 올린다. orphan=True면 이전 기록 없이 이 파일들만 남긴다(덮어쓰기)."""
        head = self.branch_sha(branch)
        tree = []
        for name, content in files.items():
            b = self.req("POST", "/git/blobs", json={"content": base64.b64encode(content).decode("ascii"),
                                                     "encoding": "base64"}).json()["sha"]
            tree.append({"path": name, "mode": "100644", "type": "blob", "sha": b})
        body = {"tree": tree}
        if head and not orphan:
            body["base_tree"] = self.req("GET", f"/git/commits/{head}").json()["tree"]["sha"]
        t = self.req("POST", "/git/trees", json=body).json()["sha"]
        parents = [head] if head and not orphan else []
        c = self.req("POST", "/git/commits", json={"message": message, "tree": t, "parents": parents}).json()["sha"]
        if head:
            self.req("PATCH", f"/git/refs/heads/{branch}", json={"sha": c, "force": bool(orphan)})
        else:
            self.req("POST", "/git/refs", json={"ref": f"refs/heads/{branch}", "sha": c})
        return c

    def delete_file(self, branch, path, message="remove"):
        r = self.req("GET", f"/contents/{path}?ref={branch}", ok=(200, 404))
        if r.status_code == 200:
            self.req("DELETE", f"/contents/{path}", ok=(200, 404, 409, 422),
                     json={"message": message, "sha": r.json()["sha"], "branch": branch})

    def set_secret(self, name: str, value: str, _key=[]):  # noqa: B006 - 저장소 공개키 재사용
        from nacl import encoding, public

        if not _key or _key[0][0] != self.repo:
            k = self.req("GET", "/actions/secrets/public-key").json()
            _key[:] = [(self.repo, k)]
        k = _key[0][1]
        box = public.SealedBox(public.PublicKey(k["key"].encode("ascii"), encoding.Base64Encoder()))
        enc = base64.b64encode(box.encrypt(value.encode("utf-8"))).decode("ascii")
        self.req("PUT", f"/actions/secrets/{name}", json={"encrypted_value": enc, "key_id": k["key_id"]})

    def dispatch(self, tries=8, wait=5):
        """방금 올린 자동 실행 설정은 GitHub가 알아보는 데 몇 초 걸리므로 몇 번 다시 시도한다."""
        for i in range(tries):
            r = self.req("POST", f"/actions/workflows/{WORKFLOW}/dispatches", json={"ref": "main"}, ok=(204, 404, 422))
            if r.status_code == 204:
                return
            if i < tries - 1:
                time.sleep(wait)
        raise CloudError(f"서버 첫 실행 요청 실패(HTTP {r.status_code}). Actions 권한·Workflows 권한을 확인하세요.")

    def runs(self, n=5) -> list[dict]:
        r = self.req("GET", f"/actions/workflows/{WORKFLOW}/runs?per_page={n}", ok=(200, 404))
        return r.json().get("workflow_runs", []) if r.status_code == 200 else []

    def request_pages_build(self):
        try:
            self.req("POST", "/pages/builds", ok=(200, 201, 202, 403, 404, 409, 422))
        except Exception as e:  # noqa: BLE001
            log.debug(f"Pages 빌드 요청 실패: {e}")


# ------------------------------------------------------------------ 상태 묶음(암호화)
def new_state_key() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")


def _key_bytes(key: str) -> bytes:
    k = base64.urlsafe_b64decode(key.encode("ascii") + b"=" * (-len(key) % 4))
    if len(k) != 32:
        raise CloudError("서버 열쇠(FORDREAM_STATE_KEY) 형식이 맞지 않습니다.")
    return k


def encrypt_state(raw: bytes, key: str) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(12)
    return MAGIC + nonce + AESGCM(_key_bytes(key)).encrypt(nonce, raw, MAGIC)


def decrypt_state(blob: bytes, key: str) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not blob.startswith(MAGIC):
        raise CloudError("서버 상태 파일 형식이 맞지 않습니다.")
    return AESGCM(_key_bytes(key)).decrypt(blob[4:16], blob[16:], MAGIC)


def _db_bytes(db_path: Path) -> bytes:
    """사용 중인 DB도 안전하게 한 파일로 복사한다(sqlite 백업)."""
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "copy.sqlite3"
        src = sqlite3.connect(str(db_path), timeout=30)
        dst = sqlite3.connect(str(out))
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        return out.read_bytes()


def make_bundle(cfg, include_company=True) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        if cfg.db_path.exists():
            z.writestr("db/fordream.sqlite3", _db_bytes(cfg.db_path))
        cj = cfg.root / "config.json"
        if cj.exists():
            vals = json.loads(cj.read_text(encoding="utf-8-sig"))
            for k in ("company_docs_dir", "pdf_font_path", "data_dir", "output_dir", "cloud_mode"):
                vals.pop(k, None)   # PC 경로·PC 전용 값은 서버로 보내지 않는다
            z.writestr("config.json", json.dumps(vals, ensure_ascii=False, indent=2))
        docs = cfg.company_docs_dir() if include_company else None
        if docs and docs.is_dir():
            for p in sorted(docs.iterdir()):
                if p.is_file() and p.suffix.lower() in (".md", ".txt") and p.stat().st_size < 2_000_000:
                    z.write(p, f"company/{p.name}")
        rd = cfg.reports_dir
        if rd.is_dir():
            days = sorted([d for d in rd.iterdir() if d.is_dir() and re.fullmatch(r"\d{8}", d.name)])[-REPORT_KEEP:]
            for d in days:
                for p in d.iterdir():
                    if p.is_file() and p.suffix.lower() in (".pdf", ".md", ".txt"):
                        z.write(p, f"reports/{d.name}/{p.name}")
    return buf.getvalue()


def restore_bundle(cfg, raw: bytes, full: bool, settings: bool = False) -> None:
    """full=True(서버): DB·설정·회사 자료·보고서 모두 / full=False(PC 보기용): DB와 보고서만."""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        for name in z.namelist():
            if ".." in name or name.startswith("/"):
                continue
            data = z.read(name)
            if name == "db/fordream.sqlite3":
                # 파일을 바꿔치기하지 않고 sqlite 백업으로 덮어쓴다(웹사이트가 DB를 열고 있어도 안전, Windows 파일 잠금 회피)
                tmp = cfg.db_path.with_suffix(".incoming")
                tmp.write_bytes(data)
                src = sqlite3.connect(str(tmp))
                dst = sqlite3.connect(str(cfg.db_path), timeout=60)
                try:
                    src.backup(dst)
                finally:
                    dst.close()
                    src.close()
                    tmp.unlink(missing_ok=True)
            elif name.startswith("reports/"):
                p = cfg.reports_dir / name[len("reports/"):]
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
            elif full and name == "config.json":
                (cfg.root / "config.json").write_bytes(data)
            elif settings and name == "config.json":
                # 관리자 화면에서 바꾼 설정(수집 시각 등)만 PC 설정에 반영
                from .setuputil import _update_config

                try:
                    srv = json.loads(data.decode("utf-8-sig"))
                except ValueError:
                    continue
                vals = {k: srv[k] for k in SETTABLE if k in srv and isinstance(srv[k], SETTABLE[k])}
                vals = {k: v for k, v in vals.items() if cfg.get(k) != v}
                if vals:
                    _update_config(cfg, **vals)
            elif full and name.startswith("company/"):
                p = cfg.root / "회사자료" / Path(name).name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)


# ------------------------------------------------------------------ 요청 보내기(PC → 서버)
def send_cmd(cfg, c: str, session=None, **kw) -> str:
    """우편함에 암호화한 요청을 넣는다. 서버가 10분 안에 가져가 처리한다."""
    from .mobile import encrypt_json
    from .push import reg_url

    pw = env_secret(ENV_APP_PASSWORD)
    if not pw or not (cfg.get("push_reg_topic") or "").strip():
        raise CloudError("앱 비밀번호나 우편함이 설정되지 않았습니다.")
    msg = {"t": "cmd", "c": c, "id": secrets.token_hex(8), "ts": iso(now_kst()), "from": "PC", **kw}
    s = session or _new_session()
    r = s.post(reg_url(cfg), data=json.dumps(encrypt_json(msg, pw), separators=(",", ":")).encode("ascii"), timeout=20)
    if r.status_code != 200:
        raise CloudError(f"요청 보내기 실패(HTTP {r.status_code})")
    return msg["id"]


# ------------------------------------------------------------------ 서버에서 하는 일
def _font():
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            return p
    return ""


def daily_due(con, cfg, now) -> bool:
    from . import db as dbm

    hh, mm = (cfg.get("schedule_time_kst") or "07:00").split(":")
    at = now.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
    if now < at:
        return False
    day = now.strftime("%Y-%m-%d")
    if dbm.get_setting(con, "cloud_daily_date") == day:
        return False
    fails = dbm.get_setting(con, "cloud_daily_fail") or ""
    return not (fails.startswith(day + ":") and int(fails.split(":")[1]) >= 3)


def _seen(con, cid: str) -> bool:
    from . import db as dbm

    ids = json.loads(dbm.get_setting(con, "cmd_seen") or "[]")
    if cid in ids:
        return True
    dbm.set_setting(con, "cmd_seen", json.dumps((ids + [cid])[-300:]))
    return False


def handle_cmds(cfg, cmds: list[dict], session=None, now=None) -> dict:
    """요청을 처리한다. {'run': bool, 'publish': bool, 'msgs': [...]}"""
    from . import db as dbm
    from .push import send_test, valid_sub
    from .setuputil import _update_config
    from .usernotes import set_note

    out = {"run": False, "publish": False, "msgs": []}
    now = now or now_kst()
    con = dbm.connect(cfg.db_path)
    try:
        for m in cmds:
            cid = str(m.get("id") or "")[:40]
            ts = parse_iso(m.get("ts"))
            if not cid or (ts and (now - ts).total_seconds() > 2 * 86400) or _seen(con, cid):
                continue
            c = m.get("c")
            if c == "run":
                out["run"] = True
                out["msgs"].append("지금 수집 요청")
            elif c == "publish":
                out["publish"] = True
            elif c == "test":
                # 휴대폰에서 요청한 시험 알림은 그 휴대폰에만(등록된 기기일 때만). PC 화면에서 요청하면 모든 휴대폰에.
                sub = m.get("sub")
                con.commit()
                if valid_sub(sub):
                    out["msgs"].append("시험 알림(요청 기기): " + send_test(cfg, endpoint=sub["endpoint"]))
                elif m.get("from") in ("PC", "admin"):
                    out["msgs"].append("시험 알림(전체): " + send_test(cfg))
            elif c == "set":
                k, v = m.get("k"), m.get("v")
                if k in SETTABLE and isinstance(v, SETTABLE[k]) and (k != "schedule_time_kst" or v in SCHEDULE_CHOICES):
                    _update_config(cfg, **{k: v})
                    cfg.values[k] = v
                    out["publish"] = True     # 앱 화면에도 바뀐 설정이 보이게
                    out["msgs"].append(f"설정 변경: {k}")
            elif c == "note":
                try:
                    nid = int(m.get("nid"))
                except (TypeError, ValueError):
                    continue
                vals = {k: str(m[k])[:500] for k in ("owner", "memo", "decision", "done", "elig_override")
                        if isinstance(m.get(k), str)}
                if vals and con.execute("SELECT 1 FROM notices WHERE id=?", (nid,)).fetchone():
                    set_note(con, nid, **vals)
            elif c in ("approve", "deny"):
                from .push import approve_pending, deny_pending

                con.commit()
                pid = str(m.get("pid") or "")[:20]
                out["msgs"].append(approve_pending(cfg, pid, session=session) if c == "approve" else deny_pending(cfg, pid))
                out["admin"] = True   # 관리자 화면에 바로 반영
            elif c == "remove":
                con.execute("DELETE FROM push_subs WHERE endpoint=?", (str(m.get("endpoint") or ""),))
        con.commit()
    finally:
        con.close()
    return out


ADMIN_EVERY_MIN = 10


def admin_due(cfg, now=None) -> bool:
    """앱 사용 기록이 바뀌었고 관리자 자료를 올린 지 20분이 지났으면 True(GitHub Pages를 너무 자주 바꾸지 않게)."""
    from . import db as dbm

    now = now or now_kst()
    con = dbm.connect(cfg.db_path)
    try:
        ch, pub = dbm.get_setting(con, "app_users_changed"), dbm.get_setting(con, "admin_published")
        done = dbm.get_setting(con, "admin_published_for")
    finally:
        con.close()
    if not ch or ch == done:
        return False
    t = parse_iso(pub) if pub else None
    return t is None or (now - t).total_seconds() >= ADMIN_EVERY_MIN * 60


def mark_admin_published(cfg, now=None):
    from . import db as dbm

    con = dbm.connect(cfg.db_path)
    try:
        dbm.set_setting(con, "admin_published", iso(now or now_kst()))
        dbm.set_setting(con, "admin_published_for", dbm.get_setting(con, "app_users_changed") or "")
        con.commit()
    finally:
        con.close()


def _publish_only(cfg, gh: GH | None):
    from . import db as dbm
    from .mobile import publish_app
    from .report import build_report_data

    con = dbm.connect(cfg.db_path)
    try:
        last = con.execute("SELECT id, started_at FROM runs WHERE status IN ('success','partial') ORDER BY id DESC LIMIT 1").fetchone()
        if last:
            d = build_report_data(cfg, con, last["id"], parse_iso(last["started_at"]))
            publish_app(cfg, d, send_notify=False)
    finally:
        con.close()


def send_deferred_notify(cfg, now=None) -> str | None:
    """미뤄 둔 수집 알림을 보낸다(알림 시각이 지났고 아직 안 보냈을 때만). 보냈으면 결과 설명.
    PC가 며칠 수집하고 서버 알림이 밀렸으면 날마다 차례로 보낸다(같은 공고는 한 번만 알림)."""
    from . import db as dbm
    from .mobile import publish_app
    from .notifytime import mark_sent, pending_runs
    from .report import build_report_data

    now = now or now_kst()
    con = dbm.connect(cfg.db_path)
    try:
        runs = pending_runs(cfg, con, now)
        out = []
        for r in runs:
            d = build_report_data(cfg, con, r["id"], parse_iso(r["started_at"]))
            out.append(f"수집 #{r['id']}: " + publish_app(cfg, d, send_notify=True))
            mark_sent(con, r["id"], now)
        return ("미뤄 둔 알림 · " + " / ".join(out)) if out else None
    finally:
        con.close()


def cloud_job(root: Path | None = None, session=None, now=None) -> int:
    """GitHub 서버에서 10분마다 실행되는 일."""
    from . import db as dbm
    from .config import load_config
    from .logutil import setup_logging
    from .push import sync_registrations, vapid_path

    root = Path(root or tempfile.mkdtemp(prefix="fdm-"))
    key, repo = env_secret(ENV_STATE_KEY), os.environ.get("FORDREAM_REPO", "")
    if not key or not repo:
        print("서버 설정이 빠졌습니다(FORDREAM_STATE_KEY / 저장소). PC에서 'GitHub 서버로 옮기기'를 다시 하세요.")
        return 1
    gh = GH(env_secret(ENV_GITHUB_TOKEN), repo, session=session)
    if pc_lock_active(gh, now or now_kst()):
        print("PC가 수집해서 올리는 중이라 이번 차례는 쉽니다(휴대폰 요청은 다음 차례에 처리).")
        return 0
    blob = gh.get_file(STATE_BRANCH, STATE_FILE)
    if blob is None:
        print("서버 상태 파일이 없습니다. PC에서 'GitHub 서버로 옮기기'를 먼저 하세요.")
        return 1
    cfg0 = load_config(root)
    restore_bundle(cfg0, decrypt_state(blob, key), full=True)
    pem = env_secret(ENV_VAPID_PEM)
    over = {"pdf_font_path": _font(), "company_docs_dir": str(root / "회사자료"), "app_publish_here": True,
            "cloud_mode": False}
    cfg = load_config(root, overrides=over)
    if pem:
        vapid_path(cfg).write_text(pem, encoding="ascii")
    setup_logging(cfg.log_dir, False)

    now = now or now_kst()
    con = dbm.connect(cfg.db_path)
    before = dbm.get_setting(con, "push_reg_since")
    con.close()
    from .push import take_queued_cmds

    cmds: list[dict] = take_queued_cmds(cfg)
    added = sync_registrations(cfg, session=session, on_cmd=cmds.append)
    res = handle_cmds(cfg, cmds, session=session, now=now)
    con = dbm.connect(cfg.db_path)
    changed = bool(added or cmds) or dbm.get_setting(con, "push_reg_since") != before
    hyb = hybrid(cfg)
    due = False if hyb else daily_due(con, cfg, now)
    if hyb and res["run"]:
        dbm.set_setting(con, "pc_run_wanted", iso(now))   # PC가 켜져 있으면 3분 안에 받아서 수집
        con.commit()
        changed = True
    con.close()
    summary = [f"새 알림 등록 {added}", f"요청 {len(cmds)}"] + res["msgs"]
    if hyb and res["run"]:
        summary.append("수집 요청을 PC에 전달")
    if hyb:
        try:
            sent = send_deferred_notify(cfg, now)
        except Exception as e:  # noqa: BLE001
            sent = f"미뤄 둔 알림 실패: {mask_secrets(str(e))[:80]}"
        if sent:
            summary.append(sent)
            changed = True

    if not hyb and (due or res["run"]):
        from .runner import run

        cfg = load_config(root, overrides=over)
        from .runner import scheduled_time_for

        code = run(cfg, trigger="scheduled" if due else "manual", verbose=False,
                   scheduled_at=scheduled_time_for(cfg, now) if due else None)
        con = dbm.connect(cfg.db_path)
        day = now.strftime("%Y-%m-%d")
        if due:
            if code == 1:
                prev = dbm.get_setting(con, "cloud_daily_fail") or ""
                n = int(prev.split(":")[1]) + 1 if prev.startswith(day + ":") else 1
                dbm.set_setting(con, "cloud_daily_fail", f"{day}:{n}")
            else:
                dbm.set_setting(con, "cloud_daily_date", day)
        last = con.execute("SELECT status FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        con.close()
        summary.append(f"수집 실행: {last['status'] if last else code}")
        changed = True
    elif res["publish"]:
        _publish_only(cfg, gh)
        summary.append("앱 자료 다시 올림")
    elif res.get("admin") or admin_due(cfg, now):
        try:
            from .mobile import publish_admin

            publish_admin(cfg, session=session)
            mark_admin_published(cfg, now)
            summary.append("관리자 자료 갱신")
            changed = True
        except Exception as e:  # noqa: BLE001
            summary.append(f"관리자 자료 갱신 실패: {mask_secrets(str(e))[:80]}")

    if changed:
        gh.put_files(STATE_BRANCH, {STATE_FILE: encrypt_state(make_bundle(cfg), key)},
                     f"state {now.strftime('%Y-%m-%d %H:%M')}", orphan=True)
        summary.append("상태 저장")
    print(" · ".join(summary))   # 공개 로그에는 건수만 남긴다(공고 내용·비밀값 없음)
    return 0


# ------------------------------------------------------------------ PC: 서버 자료 받아 보기
def pull_state(cfg, session=None, force=False, settings=None) -> bool:
    """서버 상태가 바뀌었으면 받아서 이 PC의 DB·보고서를 바꾼다. 바뀌었으면 True."""
    from . import db as dbm

    key = env_secret(ENV_STATE_KEY)
    if not key:
        return False
    gh = GH(env_secret(ENV_GITHUB_TOKEN), cfg.get("app_repo"), session=session)
    sha = gh.branch_sha(STATE_BRANCH)
    marker = cfg.data_dir / "cloud_state_sha.txt"
    if not sha or (not force and marker.exists() and marker.read_text().strip() == sha):
        return False
    blob = gh.get_file(STATE_BRANCH, STATE_FILE)
    if blob is None:
        return False
    restore_bundle(cfg, decrypt_state(blob, key), full=False, settings=hybrid(cfg) if settings is None else settings)
    marker.write_text(sha)
    # 서버에 아직 반영되지 않은 PC의 메모 입력은 다시 적용(서버가 처리하면 저절로 빠짐)
    pend = _pending(cfg)
    if pend:
        con = dbm.connect(cfg.db_path)
        try:
            from .usernotes import set_note

            keep = []
            for p in pend:
                row = con.execute("SELECT updated_at FROM user_notes WHERE notice_id=?", (p["nid"],)).fetchone()
                if row and row["updated_at"] and row["updated_at"] >= p["ts"]:
                    continue
                if time.time() - p.get("t", 0) > 86400:
                    continue
                if con.execute("SELECT 1 FROM notices WHERE id=?", (p["nid"],)).fetchone():
                    set_note(con, p["nid"], **p["vals"])
                    keep.append(p)
            con.commit()
            _save_pending(cfg, keep)
        finally:
            con.close()
    return True


def _pending_path(cfg):
    return cfg.data_dir / "cloud_pending_notes.json"


def _pending(cfg) -> list:
    try:
        return json.loads(_pending_path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def _save_pending(cfg, items):
    _pending_path(cfg).write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")


def note_to_server(cfg, nid: int, vals: dict, session=None):
    send_cmd(cfg, "note", session=session, nid=nid, **vals)
    items = [p for p in _pending(cfg) if p["nid"] != nid] + [{"nid": nid, "vals": vals, "ts": iso(now_kst()), "t": time.time()}]
    _save_pending(cfg, items)


def request_run(cfg, session=None) -> str:
    send_cmd(cfg, "run", session=session)
    (cfg.data_dir / "cloud_run_requested.txt").write_text(iso(now_kst()))
    return "GitHub 서버에 '지금 수집'을 요청했습니다. 보통 10~20분 안에 시작하고, 끝나면 이 화면에 나타납니다."


def requested_at(cfg) -> str | None:
    p = cfg.data_dir / "cloud_run_requested.txt"
    return p.read_text().strip() if p.exists() else None


# ------------------------------------------------------------------ PC 수집 + 서버 알림
LOCK_FILE = "pc_lock.json"
LOCK_MIN = 90


def pc_lock_active(gh: GH, now) -> bool:
    raw = gh.get_file(STATE_BRANCH, LOCK_FILE)
    if not raw:
        return False
    try:
        t = parse_iso(json.loads(raw.decode("utf-8")).get("ts"))
    except (ValueError, AttributeError):
        return False
    return bool(t) and 0 <= (now - t).total_seconds() < LOCK_MIN * 60


def pc_run_wanted(cfg) -> bool:
    """관리자 화면·휴대폰에서 '지금 수집'을 눌렀고 이 PC가 아직 처리하지 않았으면 True."""
    from . import db as dbm

    con = dbm.connect(cfg.db_path)
    try:
        want = dbm.get_setting(con, "pc_run_wanted") or ""
    finally:
        con.close()
    p = cfg.data_dir / "pc_run_handled.txt"
    done = p.read_text().strip() if p.exists() else ""
    if want and want != done:
        p.write_text(want)
        return True
    return False


def pc_collect(cfg, trigger="scheduled", session=None, progress=print) -> int:
    """이 PC(국내)에서 수집하고, 알림을 보내고, 결과를 서버에 올린다.
    올리는 동안 서버가 기록을 덮어쓰지 않도록 잠금 파일을 둔다(90분 지나면 저절로 풀림)."""
    from . import db as dbm
    from .config import load_config
    from .runner import run

    key = env_secret(ENV_STATE_KEY)
    if not key:
        progress("[오류] 서버 열쇠가 없습니다. 메뉴에서 'GitHub 서버'를 다시 설정하세요.")
        return 1
    gh = GH(env_secret(ENV_GITHUB_TOKEN), cfg.get("app_repo"), session=session)
    now = now_kst()
    gh.put_files(STATE_BRANCH, {LOCK_FILE: json.dumps({"ts": iso(now)}).encode("ascii")}, "PC 수집 시작")
    uploaded = False
    try:
        try:
            pull_state(cfg, session=session, force=True, settings=True)
        except CloudError as e:
            progress(f"[오류] 서버의 최신 기록을 받지 못해 수집을 멈춥니다: {e}")
            return 1
        sync_schedule(cfg, progress)
        local = load_config(cfg.root, overrides={"cloud_mode": False})
        code = run(local, trigger=trigger, verbose=False)
        con = dbm.connect(cfg.db_path)
        last = con.execute("SELECT status FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        con.close()
        progress(f"수집 결과: {last['status'] if last else code}")
        sha = gh.put_files(STATE_BRANCH, {STATE_FILE: encrypt_state(make_bundle(cfg), key)},
                           f"state PC {now_kst().strftime('%Y-%m-%d %H:%M')}", orphan=True)   # 잠금 파일도 함께 지워짐
        uploaded = True
        (cfg.data_dir / "cloud_state_sha.txt").write_text(sha)
        progress("서버에 결과를 올렸습니다. 알림과 앱은 서버가 이어서 맡습니다.")
        return code
    finally:
        if not uploaded:
            try:
                gh.delete_file(STATE_BRANCH, LOCK_FILE, "PC 수집 잠금 풀기")
            except Exception:  # noqa: BLE001
                pass


def mailbox_has_new(cfg, session=None) -> bool:
    """우편함에 아직 처리하지 않은 글(알림 요청·사용 기록·관리자 요청)이 있는가. 가볍게 확인만 한다."""
    from . import db as dbm
    from .push import reg_url

    con = dbm.connect(cfg.db_path)
    try:
        since = dbm.get_setting(con, "push_reg_since") or "24h"
        queued = dbm.get_setting(con, "cmd_queue") not in (None, "", "[]")
    finally:
        con.close()
    if queued:
        return True
    s = session or _new_session()
    try:
        r = s.get(reg_url(cfg) + "/json", params={"poll": "1", "since": since}, timeout=20)
    except requests.RequestException:
        return False
    return r.status_code == 200 and any('"event":"message"' in ln.replace(" ", "") for ln in r.text.splitlines())


def pc_relay(cfg, session=None, now=None) -> dict:
    """'PC 수집 + 서버 알림'에서 PC가 켜져 있을 때 서버 일을 대신 한다(1분마다):
    알림 요청·사용 기록 받기, 관리자 요청(승인·거절·시험 알림·설정·지금 수집) 처리, 관리자 화면 갱신.
    GitHub 예약 실행이 늦거나 멈춰도 PC가 켜져 있으면 1~2분 안에 처리된다. {'run': bool, 'did': bool}"""
    from .push import push_ready, sync_registrations, take_queued_cmds

    out = {"run": False, "did": False}
    if not (hybrid(cfg) and push_ready(cfg)):
        return out
    now = now or now_kst()
    if not (mailbox_has_new(cfg, session) or admin_due(cfg, now)):
        return out
    key = env_secret(ENV_STATE_KEY)
    if not key:
        return out
    gh = GH(env_secret(ENV_GITHUB_TOKEN), cfg.get("app_repo"), session=session)
    if pc_lock_active(gh, now):
        return out
    gh.put_files(STATE_BRANCH, {LOCK_FILE: json.dumps({"ts": iso(now)}).encode("ascii")}, "PC 요청 처리 시작")
    uploaded = False
    try:
        pull_state(cfg, session=session, force=True, settings=True)
        cmds: list[dict] = take_queued_cmds(cfg)
        sync_registrations(cfg, session=session, on_cmd=cmds.append)
        res = handle_cmds(cfg, cmds, session=session, now=now)
        if res["publish"]:
            _publish_only(cfg, gh)
        elif res.get("admin") or admin_due(cfg, now):
            from .mobile import publish_admin

            publish_admin(cfg, session=session)
            mark_admin_published(cfg, now)
        sha = gh.put_files(STATE_BRANCH, {STATE_FILE: encrypt_state(make_bundle(cfg), key)},
                           f"state PC 요청 처리 {now.strftime('%Y-%m-%d %H:%M')}", orphan=True)
        uploaded = True
        (cfg.data_dir / "cloud_state_sha.txt").write_text(sha)
        if res["msgs"]:
            log.info("PC가 처리한 요청: " + " · ".join(res["msgs"]))
        out.update(run=res["run"], did=True)
        return out
    finally:
        if not uploaded:
            try:
                gh.delete_file(STATE_BRANCH, LOCK_FILE, "PC 요청 처리 잠금 풀기")
            except Exception:  # noqa: BLE001
                pass


def sync_schedule(cfg, progress=print) -> None:
    """관리자 화면에서 수집 시각을 바꿨으면 이 PC의 매일 예약도 그 시각으로 바꾼다."""
    from . import db as dbm

    if os.name != "nt":
        return
    want = cfg.get("schedule_time_kst") or "07:00"
    con = dbm.connect(cfg.db_path)
    try:
        cur = dbm.get_setting(con, "schedule_daily_time")
    finally:
        con.close()
    if cur and cur != want:
        from .scheduler import register_daily

        ok, _, first = register_daily(cfg, want, wake=True)
        progress(f"매일 수집 시각을 {want}(으)로 바꿨습니다." if ok else "[주의] 매일 예약 시각을 바꾸지 못했습니다.")


def hybrid_on(cfg, progress=print) -> int:
    """'PC 수집 + 서버 알림'으로 바꾼다: 새 프로그램 올리기 → 매일 예약 → 웹사이트 자동 시작."""
    from .cli import main
    from .setuputil import _update_config

    _update_config(cfg, pc_collect=True)
    tok = env_secret(ENV_GITHUB_TOKEN)
    try:
        pull_state(cfg, force=True)
    except Exception:  # noqa: BLE001
        progress("  [주의] 서버의 최신 기록을 받지 못했습니다. 이 PC의 기록으로 올립니다.")
    progress("1) 새 프로그램을 GitHub 서버에 올립니다.")
    upload_setup(cfg, tok, progress=progress)
    progress("2) 이 PC에 매일 수집 예약을 등록합니다(절전 중이면 깨워서 실행).")
    main(["schedule-daily", "--wake"])
    progress("3) PC를 켜면 웹사이트가 자동으로 켜지게 합니다(관리자 화면의 '지금 수집' 요청을 받기 위해).")
    main(["web-autostart"])
    return 0


# ------------------------------------------------------------------ PC: 처음 옮기기
def engine_files() -> dict[str, bytes]:
    files = {}
    for p in sorted(PKG_DIR.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts and p.suffix not in (".pyc",):
            files["engine/fordream_monitor/" + p.relative_to(PKG_DIR).as_posix()] = p.read_bytes()
    req = PKG_DIR.parent / "requirements.txt"
    files["engine/requirements.txt"] = req.read_bytes()
    files[f".github/workflows/{WORKFLOW}"] = WORKFLOW_YML.encode("utf-8")
    return files


def upload_setup(cfg, token: str, session=None, progress=print) -> GH:
    """비밀값 등록 → 프로그램·자동 실행 설정 올리기 → 현재 수집 기록 올리기 → 첫 실행."""
    from .push import vapid_path

    repo = cfg.get("app_repo")
    gh = GH(token, repo, session=session)
    key = env_secret(ENV_STATE_KEY)
    if not key:
        raise CloudError("서버 열쇠가 없습니다.")
    progress("  · 비밀값을 GitHub에 암호화해 등록하는 중...")
    vals = {"FORDREAM_APP_PASSWORD": env_secret(ENV_APP_PASSWORD), ENV_STATE_KEY: key,
            ENV_VAPID_PEM: vapid_path(cfg).read_text(encoding="ascii")}
    dk = env_secret(ENV_DATA_GO_KR_KEY)
    if dk:
        vals[ENV_DATA_GO_KR_KEY] = dk
    from .config import ENV_VIEWER_KEY

    vk = env_secret(ENV_VIEWER_KEY)
    if vk:
        vals[ENV_VIEWER_KEY] = vk
    for k, v in vals.items():
        gh.set_secret(k, v)
    progress("  · 프로그램과 자동 실행 설정을 올리는 중...")
    gh.put_files("main", engine_files(), "GitHub 서버 자동 실행 설정")
    progress("  · 지금까지의 수집 기록을 암호화해 올리는 중...")
    gh.put_files(STATE_BRANCH, {STATE_FILE: encrypt_state(make_bundle(cfg), key)}, "state (PC에서 처음 올림)", orphan=True)
    return gh


def wait_first_run(gh: GH, started_after: float, timeout=900, progress=print) -> dict | None:
    """방금 시작한 서버 실행이 끝날 때까지 기다린다."""
    end = time.time() + timeout
    shown = None
    while time.time() < end:
        for r in gh.runs(5):
            t = parse_iso((r.get("created_at") or "").replace("Z", "+00:00"))
            if t and t.timestamp() >= started_after - 60:
                st = r.get("status")
                if st != shown:
                    progress(f"  · 서버 실행 상태: {'대기 중' if st in ('queued', 'pending', 'waiting') else '실행 중' if st == 'in_progress' else st}")
                    shown = st
                if st == "completed":
                    return r
                break
        time.sleep(10)
    return None


def remove_local(path: Path):
    shutil.rmtree(path, ignore_errors=True)

"""포드림 공고 알리미 - 하나의 메뉴 프로그램.

포드림_공고알리미.bat 하나로 PC 웹사이트 열기, 설정(빠진 것만 차례로), 지금 수집, 시험을 모두 한다.
매일 7시 예약 실행은 한 번에 수집 → 원문 검증 → DB 저장 → 보고서 PDF → 알리미 앱 게시·알림을 끝까지 한다.
"""
from __future__ import annotations

import os
import re
import subprocess

from .config import ENV_APP_PASSWORD, ENV_DATA_GO_KR_KEY, ENV_GITHUB_TOKEN, env_secret, load_config

LINE = "=" * 58


def _cli(*args) -> int:
    from .cli import main

    try:
        return main(list(args))
    except SystemExit as e:  # argparse 오류 등
        return int(e.code or 0)
    except KeyboardInterrupt:
        print("\n취소했습니다.")
        return 1
    except Exception as e:  # noqa: BLE001 - 메뉴는 계속 살아 있게
        from .logutil import mask_secrets

        print(f"[오류] {mask_secrets(str(e))[:300]}")
        return 1


def _yes(prompt: str, default=True) -> bool:
    try:
        v = input(f"{prompt} ({'Y/n' if default else 'y/N'}): ").strip().lower()
    except EOFError:
        return default
    if not v:
        return default
    return v in ("y", "yes", "예", "네", "ㅇ")


def _pause():
    try:
        input("\n(Enter를 누르면 메뉴로 돌아갑니다)")
    except EOFError:
        pass


# ------------------------------------------------------------------ 설정 상태
def _schedule_registered(cfg) -> bool | None:
    """매일 예약이 작업 스케줄러에 있으면 True. 확인할 수 없으면(Windows 아님) DB 기록으로 판단."""
    from . import db as dbm
    from .scheduler import TASK_DAILY, query_task

    q = query_task(TASK_DAILY)
    if q is not None:
        return bool(q.get("registered"))
    con = dbm.connect(cfg.db_path)
    try:
        return bool(dbm.get_setting(con, "schedule_daily_time"))
    finally:
        con.close()


def check_items(cfg, with_schedule=True) -> list[dict]:
    """설정 항목별 상태. key, name, ok, note, need(필수 여부)"""
    from .report import _docs_missing

    items = []
    k = env_secret(ENV_DATA_GO_KR_KEY)
    items.append({"key": "data", "name": "공공데이터포털 인증키(나라장터·국방전자조달·기업마당)", "ok": bool(k),
                  "note": "설정됨" if k else "없으면 NIPA 게시판만 수집"})
    from .mobile import app_enabled, app_url
    from .push import push_ready

    app_ok = app_enabled(cfg) and bool(env_secret(ENV_APP_PASSWORD)) and bool(env_secret(ENV_GITHUB_TOKEN)) and push_ready(cfg)
    items.append({"key": "app", "name": "공고 알리미 앱(휴대폰 알림)", "ok": app_ok,
                  "note": f"{app_url(cfg)} · 알림 받는 휴대폰 {_sub_count(cfg)}대" if app_ok else "안 됨"})
    cloud_on = bool(cfg.get("cloud_mode"))
    items.append({"key": "cloud", "name": "GitHub 무료 서버(PC가 꺼져도 매일 수집·알림)", "ok": cloud_on,
                  "note": (f"알림·앱 담당 · 수집은 이 PC · 저장소 {cfg.get('app_repo')}" if cfg.get("pc_collect")
                           else f"사용 중 · 저장소 {cfg.get('app_repo')}") if cloud_on else "안 씀(이 PC가 수집)"})
    miss = _docs_missing(cfg)
    items.append({"key": "docs", "name": "회사 역량 자료(적합도 판단)", "ok": not miss,
                  "note": "등록됨" if not miss else "회사자료\\포드림_사업.md 양식 미작성"})
    if with_schedule and cloud_on and not cfg.get("pc_collect"):
        items.append({"key": "schedule", "name": f"매일 {cfg.get('schedule_time_kst', '07:00')} 자동 수집", "ok": True,
                      "note": "GitHub 서버가 함(PC 예약 필요 없음)"})
        web = _task_registered("FordreamMonitor_Web")
        items.append({"key": "web", "name": "PC 켜면 웹사이트 자동 시작(서버 자료 보기)", "ok": bool(web),
                      "note": "등록됨" if web else "등록 안 됨"})
    elif with_schedule:
        reg = _schedule_registered(cfg)
        items.append({"key": "schedule", "name": f"매일 {cfg.get('schedule_time_kst', '07:00')} 자동 수집", "ok": bool(reg),
                      "note": "등록됨" if reg else "등록 안 됨"})
        web = _task_registered("FordreamMonitor_Web")
        items.append({"key": "web", "name": "PC 켜면 웹사이트 자동 시작(휴대폰 알림 등록 받기)", "ok": bool(web),
                      "note": "등록됨" if web else "등록 안 됨"})
    return items


def _sub_count(cfg) -> int:
    from . import db as dbm
    from .push import list_subs

    con = dbm.connect(cfg.db_path)
    try:
        return len(list_subs(con))
    finally:
        con.close()


def _task_registered(name) -> bool | None:
    from .scheduler import query_task

    q = query_task(name)
    return bool(q and q.get("registered"))


def last_run_line(cfg) -> str:
    from . import db as dbm

    if not cfg.db_path.exists():
        return "아직 실행한 적 없음"
    con = dbm.connect(cfg.db_path)
    try:
        r = con.execute("SELECT * FROM runs WHERE status != 'skipped' ORDER BY id DESC LIMIT 1").fetchone()
    finally:
        con.close()
    if not r:
        return "아직 실행한 적 없음"
    st = {"success": "성공", "partial": "부분 성공", "failed": "실패", "running": "실행 중", "interrupted": "중단됨"}.get(r["status"], r["status"])
    return f"{(r['started_at'] or '')[:16].replace('T', ' ')} · {st}"


def print_status(cfg, items=None):
    items = items or check_items(cfg)
    print(" [설정 상태]")
    for it in items:
        print(f"  {'○' if it['ok'] else '×'} {it['name']}: {it['note']}")
    print(f"  · 마지막 실행: {last_run_line(cfg)}")


# ------------------------------------------------------------------ 개별 설정
def setup_data_key(cfg) -> int:
    import getpass

    from .setuputil import _save_env

    print("\n공공데이터포털(data.go.kr) '일반 인증키(Decoding)'를 붙여넣고 Enter")
    print("(마이페이지 → 데이터활용 → Open API → 활용신청 현황 → 해당 API → 일반 인증키 Decoding)")
    print("입력해도 화면에 보이지 않습니다. 오른쪽 클릭 한 번이 붙여넣기입니다.")
    key = re.sub(r"\s+", "", getpass.getpass("인증키: "))
    if len(key) < 20:
        print("입력이 없거나 너무 짧아 저장하지 않았습니다.")
        return 1
    _save_env(ENV_DATA_GO_KR_KEY, key)
    print("저장했습니다(이 PC 사용자 환경변수에만 저장).")
    return 0


def open_company_docs(cfg) -> int:
    folder = cfg.company_docs_dir() or (cfg.root / "회사자료")
    p = folder / "포드림_사업.md"
    if not p.exists():
        print(f"양식 파일이 없습니다: {p}")
        return 1
    print(f"\n메모장으로 엽니다: {p}")
    print("첫 줄('작성 전: ...')을 지우고 칸을 채운 뒤 저장하면 다음 실행부터 반영됩니다.")
    if os.name == "nt":
        subprocess.Popen(["notepad.exe", str(p)])  # noqa: S603,S607
    return 0


def setup_schedule(cfg) -> int:
    if cfg.get("cloud_mode") and not cfg.get("pc_collect"):
        print("\nGitHub 서버가 매일 수집하고 있어 이 PC에는 예약하지 않습니다.")
        print("수집 시각은 휴대폰 알리미 앱의 설정 → '원격 조작'에서 바꿀 수 있습니다.")
        return 0
    print(f"\n매일 {cfg.get('schedule_time_kst', '07:00')}(한국시간)에 자동 실행되도록 등록합니다.")
    print("PC가 꺼져 있었으면 켜고 로그인한 뒤 바로 놓친 실행을 합니다.")
    return _cli("schedule-daily")


def setup_web(cfg) -> int:
    print("\nPC에 로그인하면 웹사이트가 창 없이 자동으로 켜지게 합니다.")
    print("켜져 있는 동안 휴대폰의 '알림 켜기' 요청을 1분마다 받아 등록합니다.")
    return _cli("web-autostart")


SETUPS = {
    "data": ("공공데이터포털 인증키", setup_data_key),
    "app": ("공고 알리미 앱(휴대폰 알림)", lambda cfg: _cli("app-setup")),
    "cloud": ("GitHub 무료 서버로 옮기기(PC 꺼져도 수집·알림)", lambda cfg: _cli("cloud-setup")),
    "docs": ("회사 역량 자료", open_company_docs),
    "schedule": ("매일 자동 수집 예약", setup_schedule),
    "web": ("PC 켜면 웹사이트 자동 시작", setup_web),
}
GUIDES = {"app": "알리미앱_설치안내.md", "cloud": "알리미앱_설치안내.md"}


def wizard(cfg) -> int:
    """빠진 설정만 차례로 묻는다. 이미 된 것은 건너뛴다."""
    print(f"\n{LINE}\n 설정 마법사: 빠진 설정만 순서대로 진행합니다\n{LINE}")
    items = check_items(cfg)
    todo = [it for it in items if not it["ok"]]
    if not todo:
        print("모든 설정이 끝나 있습니다.")
        return 0
    for it in todo:
        cfg = load_config()
        name, fn = SETUPS[it["key"]]
        print(f"\n▶ {name}  ({it['note']})")
        if it["key"] in GUIDES:
            print(f"  먼저 '{GUIDES[it['key']]}'의 준비 단계를 끝내 두면 쉽습니다.")
        if not _yes("  지금 설정할까요? (나중에 하려면 n)"):
            continue
        code = fn(cfg)
        print("  → " + ("완료" if code == 0 else "끝나지 않았습니다. 나중에 메뉴 6에서 다시 할 수 있습니다."))
    cfg = load_config()
    print()
    print_status(cfg)
    if _yes("\n지금 수집을 한 번 실행해 볼까요?"):
        run_all()
    if _yes("\nPC 웹사이트를 열어 볼까요?"):
        open_web()
    return 0


def open_web() -> int:
    """웹사이트가 켜져 있으면 브라우저만 열고, 꺼져 있으면 창 없이 켠 뒤 연다."""
    import sys
    import time
    import webbrowser

    from .webapp import wait_until_up

    cfg = load_config()
    port = int(cfg.get("web_port", 8770))
    url = f"http://127.0.0.1:{port}/"
    if not wait_until_up(port, 0.5):
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        exe = sys.executable
        if os.name == "nt":
            from pathlib import Path

            pw = Path(exe).with_name("pythonw.exe")
            exe = str(pw) if pw.exists() else exe
        subprocess.Popen([exe, "-m", "fordream_monitor", "web", "--no-browser"], cwd=str(cfg.root),  # noqa: S603
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
        if not wait_until_up(port, 10):
            print("웹사이트를 켜지 못했습니다. 메뉴 8(오류 로그)을 확인하세요.")
            return 1
        time.sleep(0.3)
    print(f"PC 웹사이트: {url}")
    webbrowser.open(url)
    return 0


def run_all() -> int:
    print(f"\n{LINE}\n 지금 실행: 수집 → 원문 검증 → DB 저장 → 관리 페이지 → 보고서 PDF\n"
          f" 공고가 많으면 5~20분 걸릴 수 있습니다. 창을 닫지 마세요.\n{LINE}")
    code = _cli("run", "--open")
    print("\n" + {0: "모두 성공했습니다.", 2: "일부 단계만 성공했습니다. 상태 화면에서 어느 단계인지 확인하세요.",
                  3: "다른 실행이 진행 중이라 이번에는 건너뛰었습니다."}.get(code, "실패했습니다. 메뉴 8(오류 로그)을 확인하세요."))
    return code


def settings_menu(cfg):
    keys = list(SETUPS)
    while True:
        cfg = load_config()
        items = {it["key"]: it for it in check_items(cfg, with_schedule=False)}
        print(f"\n{LINE}\n 개별 설정 다시 하기\n{LINE}")
        for i, k in enumerate(keys, 1):
            st = items.get(k)
            mark = "" if st is None else (" ○" if st["ok"] else " ×")
            print(f"  {i}. {SETUPS[k][0]}{mark}")
        print(f"  {len(keys) + 1}. 매일 자동 실행 예약 해제")
        print("  0. 뒤로")
        ch = input("번호: ").strip()
        if ch == "0" or not ch:
            return
        if ch == str(len(keys) + 1):
            _cli("unschedule", "--which", "all")
        elif ch.isdigit() and 1 <= int(ch) <= len(keys):
            SETUPS[keys[int(ch) - 1]][1](cfg)
        _pause()


def test_menu(cfg):
    while True:
        print(f"\n{LINE}\n 시험하기\n{LINE}")
        print("  1. 인증키 확인(값은 보이지 않음)")
        print("  2. 출처 목록과 연동 상태")
        print("  3. 테스트 샘플로 실행(가짜 공고, 실제 자료와 분리)")
        print("  4. 한 번만 예약 실행 시험(날짜·시각 입력)")
        print("  5. 휴대폰 시험 알림 보내기")
        print("  6. 알리미 앱에 지금 자료 다시 올리기(알림 없음)")
        print("  7. 휴대폰 초대 링크 보기(보기 전용 앱, 비밀번호 없이 열림)")
        print("  8. 관리자 모니터링 웹 주소 보기(앱 사용자 확인)")
        print("  0. 뒤로")
        ch = input("번호: ").strip()
        if ch == "0" or not ch:
            return
        if ch == "1":
            _cli("check-key")
        elif ch == "2":
            _cli("sources")
        elif ch == "3":
            _cli("--sample", "run", "--open")
        elif ch == "5":
            _cli("push-test")
        elif ch == "6":
            _cli("app-publish", "--no-notify")
        elif ch == "7":
            from .mobile import invite_link

            link = invite_link(load_config())
            print("\n" + (link or "알리미 앱 설정(저장소·비밀번호)을 먼저 해 주세요."))
            if link:
                print("이 링크를 받은 사람은 누구나 공고를 볼 수 있습니다(조작은 불가). 팀원에게만 메신저로 보내세요.")
        elif ch == "8":
            from .mobile import admin_url

            u = admin_url(load_config())
            print("\n" + (u or "알리미 앱 설정(저장소)을 먼저 해 주세요."))
            if u:
                print("앱 비밀번호(관리자용)로 열립니다. 휴대폰에서도 열 수 있습니다.")
        elif ch == "4":
            when = input("날짜와 시각(한국시간, 예: 2026-12-16 14:30): ").strip()
            if when:
                _cli("schedule-once", "--at", when)
        _pause()


def main_menu() -> int:
    note = ""
    try:
        from .viewerkey import import_viewer_key

        note = import_viewer_key(load_config())
    except Exception as e:  # noqa: BLE001
        note = f"갤럭시 설치 앱 열쇠 등록 실패: {e.__class__.__name__}"
    while True:
        cfg = load_config()
        items = check_items(cfg)
        # 화면 지우기: 고정 문자열만 쓰므로 외부 입력이 들어가지 않는다
        os.system("cls" if os.name == "nt" else "clear")  # noqa: S605
        print(LINE)
        print(f" {cfg.get('company_name') or '포드림'} 공고 알리미")
        print(" 매일 7시: 공고 수집 → PC 웹사이트·보고서 PDF → 휴대폰 알리미 앱 알림")
        print(LINE)
        print_status(cfg, items)
        if note:
            print(LINE + "\n " + note)
            note = ""
        missing = sum(1 for it in items if not it["ok"])
        print(LINE)
        print("  1. PC 웹사이트 열기(메인 모니터링)")
        print("  2. 지금 수집 실행")
        print("  3. 보고서 폴더 열기(일일 보고 PDF)")
        print("  4. 최근 실행 결과·예약 상태")
        print(f"  5. 설정 마법사(빠진 설정 {missing}개 차례로)" if missing else "  5. 설정 마법사(모두 설정됨)")
        print("  6. 개별 설정 다시 하기")
        print("  7. 확인·시험(인증키, 출처, 샘플 실행, 휴대폰 시험 알림)")
        print("  8. 오류 로그 열기")
        print("  0. 끝내기")
        try:
            ch = input("\n번호를 고르세요: ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        if ch == "0":
            return 0
        if ch == "1":
            open_web()
            continue
        elif ch == "2":
            run_all()
        elif ch == "3":
            _cli("open-reports")
        elif ch == "4":
            _cli("status", "--open")
        elif ch == "5":
            wizard(cfg)
        elif ch == "6":
            settings_menu(cfg)
            continue
        elif ch == "7":
            test_menu(cfg)
            continue
        elif ch == "8":
            _cli("open-log")
        else:
            continue
        _pause()

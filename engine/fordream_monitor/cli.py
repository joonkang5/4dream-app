"""명령줄 진입점: python -m fordream_monitor <명령>"""
from __future__ import annotations

import argparse
import os
import sys
import webbrowser

from .config import ENV_DATA_GO_KR_KEY, data_go_kr_key, load_config


def _open(path):
    try:
        if os.name == "nt":
            os.startfile(str(path))  # noqa: S606
        else:
            webbrowser.open(path.as_uri())
    except Exception as e:  # noqa: BLE001
        print(f"파일을 자동으로 열지 못했습니다: {path} ({e})")


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        if s is not None and hasattr(s, "reconfigure"):
            try:
                s.reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                pass
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv == ["menu"]:
        from .menu import main_menu

        return main_menu()
    ap = argparse.ArgumentParser(prog="fordream_monitor", description="포드림 사업공고 모니터링")
    ap.add_argument("--sample", action="store_true", help="테스트용 샘플 데이터로 실행(실데이터와 분리된 폴더 사용)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("run", help="지금 실행")
    p.add_argument("--trigger", default="manual", choices=["manual", "scheduled", "once-test", "sample"])
    p.add_argument("--sources", help="쉼표로 구분한 출처 ID만 실행(예: nipa_board)")
    p.add_argument("--open", action="store_true", help="끝나면 상태 화면 열기")

    p = sub.add_parser("status", help="최근 실행 결과 보기")
    p.add_argument("--open", action="store_true")

    sub.add_parser("menu", help="메뉴 프로그램(설정·실행·결과 보기를 한곳에서)")
    sub.add_parser("open-page", help="관리 페이지 열기")
    sub.add_parser("open-log", help="오류 로그 열기")
    sub.add_parser("open-reports", help="보고서 폴더 열기")

    p = sub.add_parser("schedule-daily", help="매일 정기 실행 등록(기본 한국시간 07:00)")
    p.add_argument("--time", default=None, help="HH:MM (한국시간)")
    p.add_argument("--wake", action="store_true", help="절전 상태에서 깨워 실행(전원 설정 허용 필요)")
    p.add_argument("--dry-run", action="store_true", help="등록하지 않고 작업 정의(XML)만 출력")

    p = sub.add_parser("schedule-once", help="특정 날짜·시각에 한 번 테스트 실행 예약")
    p.add_argument("--at", required=True, help="'YYYY-MM-DD HH:MM' (한국시간)")
    p.add_argument("--dry-run", action="store_true")

    p = sub.add_parser("unschedule", help="예약 해제")
    p.add_argument("--which", default="all", choices=["all", "daily", "once", "web"])

    sub.add_parser("sources", help="출처 목록과 연동 상태")
    sub.add_parser("check-key", help="인증키 설정 여부 확인(값은 표시하지 않음)")


    p = sub.add_parser("app-publish", help="알리미 앱에 지금 자료 다시 올리기(수집 없이)")
    p.add_argument("--no-notify", action="store_true", help="앱 알림은 보내지 않기")
    sub.add_parser("app-setup", help="알리미 앱 처음 설정(저장소·토큰·비밀번호·알림 키)")
    sub.add_parser("app-check", help="알리미 앱 설정 확인(비밀값은 표시하지 않음)")
    sub.add_parser("push-test", help="알림 켜기 한 휴대폰들에 시험 알림 보내기")
    sub.add_parser("push-sync", help="휴대폰의 '알림 켜기' 요청 지금 받아 오기")
    p = sub.add_parser("web", help="PC 웹사이트(메인 모니터링) 켜기")
    p.add_argument("--no-browser", action="store_true", help="브라우저를 열지 않기(PC 켤 때 자동 시작용)")
    sub.add_parser("web-autostart", help="PC에 로그인하면 웹사이트가 자동으로 켜지게 등록")
    sub.add_parser("cloud-setup", help="GitHub 무료 서버로 옮기기(PC가 꺼져 있어도 수집·알림)")
    sub.add_parser("cloud-job", help="(GitHub 서버 전용) 10분마다 하는 일")
    sub.add_parser("cloud-pull", help="GitHub 서버의 최신 자료를 이 PC로 받기")
    sub.add_parser("cloud-off", help="GitHub 서버 사용을 멈추고 다시 이 PC에서 수집")

    p = sub.add_parser("note", help="공고에 담당자·메모·참여 결정 입력")
    p.add_argument("--id", type=int, required=True)
    p.add_argument("--owner")
    p.add_argument("--memo")
    p.add_argument("--decision")
    p.add_argument("--done")
    p.add_argument("--elig", choices=["충족 확인", "추가 확인", "불충족"])

    a = ap.parse_args(argv)
    cfg = load_config(sample=a.sample)

    if a.cmd == "run":
        from .awake import allow_sleep, keep_awake

        keep_awake()
        try:
            return _main(cfg, a)
        finally:
            allow_sleep()
    return _main(cfg, a)


def _main(cfg, a) -> int:

    if a.cmd in ("cloud-setup", "cloud-job", "cloud-pull", "cloud-off"):
        return _cloud_cmd(cfg, a)
    from .cloud import cloud_client

    if cloud_client(cfg) and a.cmd in ("run", "app-publish", "push-test", "push-sync"):
        from .cloud import CloudError, hybrid, pc_collect, pull_state, request_run, send_cmd

        try:
            if a.cmd == "run" and hybrid(cfg):
                return pc_collect(cfg, trigger=a.trigger)
            if a.cmd == "run":
                print(request_run(cfg))
            elif a.cmd == "app-publish":
                send_cmd(cfg, "publish")
                print("GitHub 서버에 앱 자료 다시 올리기를 요청했습니다(10~20분 안에 처리).")
            elif a.cmd == "push-test":
                send_cmd(cfg, "test")
                print("GitHub 서버에 시험 알림을 요청했습니다. 10~20분 안에 휴대폰에 옵니다.")
            else:
                print("서버 자료 받기: " + ("새 자료 받음" if pull_state(cfg, force=True) else "바뀐 것 없음"))
        except CloudError as e:
            print(f"[오류] {e}")
            return 1
        return 0

    if a.cmd == "run":
        from .runner import run

        trig = "sample" if a.sample and a.trigger == "manual" else a.trigger
        only = [x.strip() for x in a.sources.split(",")] if a.sources else None
        code = run(cfg, trigger=trig, only=only)
        print(f"\n관리 페이지: {cfg.output_dir / '관리페이지.html'}\n상태 화면: {cfg.output_dir / '상태.html'}")
        if a.open:
            _open(cfg.output_dir / "상태.html")
        return code

    if a.cmd == "status":
        from . import db as dbm
        from .status import collect_status, status_text, write_status_page

        con = dbm.connect(cfg.db_path)
        out = write_status_page(cfg, con)
        print(status_text(collect_status(cfg, con)))
        print(f"\n상태 화면: {out}")
        if a.open:
            _open(out)
        return 0

    if a.cmd == "open-page":
        p = cfg.output_dir / "관리페이지.html"
        if not p.exists():
            print("아직 관리 페이지가 없습니다. 먼저 '지금 실행'을 하세요.")
            return 1
        _open(p)
        return 0
    if a.cmd == "open-log":
        _open(cfg.log_dir / "fordream.log")
        return 0
    if a.cmd == "open-reports":
        _open(cfg.reports_dir)
        return 0

    if a.cmd == "schedule-daily":
        from .scheduler import register_daily

        ok, out, first = register_daily(cfg, a.time, a.wake, a.dry_run)
        if a.dry_run:
            print(out)
            return 0
        print(("등록 완료" if ok else "등록 실패") + f": 매일 {a.time or cfg.get('schedule_time_kst')} (한국시간), 첫 실행 {first:%Y-%m-%d %H:%M}\n{out}")
        return 0 if ok else 1

    if a.cmd == "schedule-once":
        from .scheduler import PastTimeError, register_once
        from .timeutil import parse_user_datetime

        try:
            when = parse_user_datetime(a.at)
            ok, out = register_once(cfg, when, a.dry_run)
        except PastTimeError as e:
            print(f"[알림] {e}")
            return 2
        except ValueError as e:
            print(f"[오류] {e}")
            return 2
        if a.dry_run:
            print(out)
            return 0
        print(("등록 완료" if ok else "등록 실패") + f": {when:%Y-%m-%d %H:%M} (한국시간) 1회 실행\n{out}")
        return 0 if ok else 1

    if a.cmd == "unschedule":
        from .scheduler import unregister

        for m in unregister(cfg, a.which):
            print(m)
        return 0

    if a.cmd == "sources":
        from .sources import CATALOG, IMPLEMENTED

        print("출처 | 연동 상태 | 비고")
        for c in IMPLEMENTED:
            print(f"{c.name} | {c.status} | {c.note} ({c.doc_url})")
        for c in CATALOG:
            print(f"{c.name} | {c.status} | {c.note}")
        return 0

    if a.cmd == "check-key":
        k = data_go_kr_key()
        print(f"{ENV_DATA_GO_KR_KEY}: {'설정됨(길이 ' + str(len(k)) + '자)' if k else '설정 안 됨'}")
        return 0 if k else 1

    if a.cmd == "web":
        from .webapp import serve

        return serve(cfg, open_browser=not a.no_browser)
    if a.cmd == "web-autostart":
        from .scheduler import register_web

        ok, out = register_web(cfg)
        print(("등록 완료: PC에 로그인하면 웹사이트가 자동으로 켜집니다." if ok else "등록 실패") + (f"\n{out}" if out else ""))
        return 0 if ok else 1
    if a.cmd in ("app-setup", "app-check", "app-publish", "push-test", "push-sync"):
        return _app_cmd(cfg, a)

    if a.cmd == "note":
        from . import db as dbm
        from .usernotes import export_user_csv, set_note

        con = dbm.connect(cfg.db_path)
        if not con.execute("SELECT 1 FROM notices WHERE id=?", (a.id,)).fetchone():
            print("해당 공고ID가 없습니다.")
            return 1
        set_note(con, a.id, owner=a.owner, memo=a.memo, decision=a.decision, done=a.done, elig_override=a.elig)
        con.commit()
        export_user_csv(cfg, con)
        print("저장했습니다. 다음 실행부터 보고서에 반영됩니다.")
        return 0
    return 0


def _cloud_cmd(cfg, a) -> int:
    if a.cmd == "cloud-job":
        from .cloud import cloud_job
        from .logutil import mask_secrets

        try:
            return cloud_job()
        except Exception as e:  # noqa: BLE001 - 공개 실행 기록(로그)에 비밀값·구독 주소가 남지 않게 줄여서 출력
            print(f"서버 작업 실패: {type(e).__name__}: {mask_secrets(str(e))[:300]}")
            return 1
    if a.cmd == "cloud-setup":
        from .cloudsetup import setup_cloud

        return setup_cloud(cfg)
    if a.cmd == "cloud-off":
        from .cloudsetup import cloud_off

        return cloud_off(cfg)
    from .cloud import CloudError, pull_state

    try:
        print("새 자료를 받았습니다." if pull_state(cfg, force=True) else "받을 자료가 없습니다(서버 설정 전이거나 바뀐 것 없음).")
    except CloudError as e:
        print(f"[오류] {e}")
        return 1
    return 0


def _app_cmd(cfg, a) -> int:
    from .config import ENV_APP_PASSWORD, ENV_GITHUB_TOKEN, env_secret
    from .mobile import AppPublishError, app_enabled, app_url, publish_app
    from .push import push_ready, send_test, sync_registrations

    if a.cmd == "app-setup":
        from .appsetup import setup_app

        return setup_app(cfg)
    if a.cmd == "app-check":
        print(f"앱 저장소(app_repo): {cfg.get('app_repo') or '설정 안 됨'}")
        print(f"앱 주소: {app_url(cfg) or '설정 안 됨'}")
        print(f"앱 비밀번호: {'설정됨' if env_secret(ENV_APP_PASSWORD) else '설정 안 됨'}")
        print(f"GitHub 토큰: {'설정됨' if env_secret(ENV_GITHUB_TOKEN) else '설정 안 됨'}")
        print(f"앱 알림 준비: {'됨' if push_ready(cfg) else '안 됨'}")
        return 0 if app_enabled(cfg) and push_ready(cfg) else 1
    if a.cmd == "push-sync":
        print(f"새로 등록된 휴대폰: {sync_registrations(cfg)}대")
        return 0
    if a.cmd == "push-test":
        sync_registrations(cfg)
        print(send_test(cfg))
        return 0

    from . import db as dbm
    from .logutil import setup_logging
    from .report import build_report_data

    setup_logging(cfg.log_dir, True)
    con = dbm.connect(cfg.db_path)
    last = con.execute("SELECT id, started_at FROM runs WHERE status IN ('success','partial') ORDER BY id DESC LIMIT 1").fetchone()
    if not last:
        print("아직 완료된 수집이 없습니다. 먼저 '지금 수집 실행'을 하세요.")
        return 1
    from .timeutil import parse_iso

    d = build_report_data(cfg, con, last["id"], parse_iso(last["started_at"]))
    try:
        print(publish_app(cfg, d, send_notify=not a.no_notify))
    except AppPublishError as e:
        print(f"[오류] {e}")
        return 1
    if app_url(cfg):
        print(f"앱 주소: {app_url(cfg)}")
    return 0

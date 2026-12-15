"""GitHub 무료 서버로 옮기기(대화형). 메뉴의 설정 마법사 · 개별 설정에서 실행한다."""
from __future__ import annotations

import getpass
import re
import time

from .config import ENV_APP_PASSWORD, ENV_GITHUB_TOKEN, env_secret
from .setuputil import _save_env, _update_config

TOKEN_HELP = """  새 토큰 만들기(1분): github.com → 오른쪽 위 프로필 → Settings → Developer settings
    → Personal access tokens → Fine-grained tokens → Generate new token
    - Repository access: Only select repositories → {repo}
    - Repository permissions 에서 아래 5가지를 'Read and write'로:
        Contents · Actions · Secrets · Workflows · Pages
    - Generate token → github_pat_ 로 시작하는 토큰 복사(화면 캡처 금지)"""


def check_cloud_token(repo: str, tok: str, session=None) -> str:
    """서버 설정에 필요한 권한이 있는지 읽기로 확인한다. 'ok' 또는 설명."""
    from .cloud import GH, CloudError

    try:
        gh = GH(tok, repo, session=session)
        r = gh.req("GET", "", ok=(200, 401, 403, 404))
        if r.status_code == 401:
            return "GitHub가 이 토큰을 거부했습니다(틀렸거나 만료됨)."
        if r.status_code != 200:
            return f"토큰으로 '{repo}' 저장소를 열 수 없습니다. 토큰에서 이 저장소를 선택했는지 확인하세요."
        missing = []
        if gh.req("GET", "/actions/secrets/public-key", ok=(200, 403, 404)).status_code != 200:
            missing.append("Secrets")
        if gh.req("GET", "/actions/workflows", ok=(200, 403, 404)).status_code != 200:
            missing.append("Actions")
        if missing:
            return f"토큰에 {', '.join(missing)} 권한이 없습니다. 아래 안내대로 새 토큰을 만들어 주세요."
        return "ok"
    except CloudError as e:
        return str(e)
    except Exception as e:  # noqa: BLE001
        return f"GitHub에 연결하지 못했습니다({type(e).__name__})."


def setup_cloud(cfg, session=None) -> int:
    from . import cloud
    from .mobile import app_enabled, app_url
    from .push import push_ready

    print("=" * 56)
    print(" GitHub 무료 서버로 옮기기 (PC가 꺼져 있어도 매일 수집·알림)")
    print("=" * 56)
    if not (app_enabled(cfg) and push_ready(cfg) and env_secret(ENV_APP_PASSWORD)):
        print("먼저 '공고 알리미 앱' 설정을 끝내 주세요(설정 마법사 또는 개별 설정).")
        return 1
    repo = cfg.get("app_repo")
    if cfg.get("cloud_mode"):
        print(f"이미 GitHub 서버를 쓰고 있습니다(저장소 {repo}).")
        print("  1. 프로그램·비밀값을 다시 올리기(새 버전으로 바꿨거나 인증키·비밀번호를 바꿨을 때)")
        print("  2. 서버 사용 멈추고 다시 이 PC에서 수집하기")
        print("  3. PC가 수집하고 서버는 알림·앱만 맡기(국내 공공 API가 해외 서버 접속을 막을 때)"
              + ("  ← 지금 사용 중" if cfg.get("pc_collect") else ""))
        print("  0. 뒤로")
        ch = input("번호: ").strip()
        if ch == "2":
            return cloud_off(cfg)
        if ch == "3":
            return hybrid_setup(cfg)
        if ch != "1":
            return 0
    print("서버는 GitHub Actions(공개 저장소 무료)를 씁니다. 공고 자료와 수집 기록은 모두 암호화되어 올라갑니다.")
    print("서버는 10분마다 깨어나 휴대폰 요청을 처리하고, 매일 정해진 시각(기본 07:00)이 지나면 수집·알림을 합니다.\n")

    # 1. 권한이 넓은 토큰
    tok = env_secret(ENV_GITHUB_TOKEN)
    res = check_cloud_token(repo, tok, session) if tok else "no"
    if res == "ok":
        print("1) 저장된 GitHub 토큰에 필요한 권한이 있습니다.")
    else:
        if tok:
            print(f"1) 지금 토큰으로는 서버를 설정할 수 없습니다: {res}")
        print(TOKEN_HELP.format(repo=repo))
        for _ in range(5):
            raw = getpass.getpass("   새 토큰 붙여넣기(마우스 오른쪽 클릭, 화면엔 안 보임) 후 Enter: ")
            t = re.sub(r"\s+", "", raw)
            if not t:
                print("   취소했습니다.")
                return 1
            if not re.fullmatch(r"(github_pat_|ghp_)[A-Za-z0-9_]{20,250}", t):
                print(f"   토큰 모양이 아닙니다(붙여넣은 글자 {len(t)}자). github_pat_ 로 시작하는 토큰만 붙여넣으세요.")
                continue
            res = check_cloud_token(repo, t, session)
            if res == "ok":
                _save_env(ENV_GITHUB_TOKEN, t)
                tok = t
                print("   토큰 확인 완료.")
                break
            print("   " + res)
        else:
            return 1

    # 2. 서버 열쇠(수집 기록 암호화용, 이 PC와 GitHub Secrets에만 있음)
    if not env_secret(cloud.ENV_STATE_KEY):
        _save_env(cloud.ENV_STATE_KEY, cloud.new_state_key())
        print("2) 수집 기록을 암호화할 서버 열쇠를 만들었습니다(이 PC 환경변수에만 저장).")
    else:
        print("2) 서버 열쇠가 이미 있습니다.")

    # 3. 올리기
    print("3) GitHub에 올립니다.")
    if cfg.get("cloud_mode"):   # 다시 올리기: 서버의 최신 기록을 먼저 받아서 덮어쓰지 않게
        try:
            cloud.pull_state(cfg, session=session, force=True)
        except Exception:  # noqa: BLE001
            print("  [주의] 서버의 최신 기록을 받지 못했습니다. 이 PC의 기록으로 올립니다.")
    try:
        gh = cloud.upload_setup(cfg, tok, session=session)
        gh.req("PUT", f"/actions/workflows/{cloud.WORKFLOW}/enable", ok=(200, 204, 404, 422))
        t0 = time.time()
        gh.dispatch()
    except cloud.CloudError as e:
        print(f"[오류] {e}")
        if "workflows" in str(e).lower() or "403" in str(e) or "404" in str(e):
            print("  토큰 권한(Contents·Actions·Secrets·Workflows·Pages 모두 Read and write)을 확인하고 다시 해 주세요.")
        return 1

    # 4. 첫 실행 확인
    print("4) 서버 첫 실행을 기다립니다(보통 1~5분, 수집이 있으면 더 걸릴 수 있음)...")
    run = cloud.wait_first_run(gh, t0)
    actions_url = f"https://github.com/{repo}/actions"
    if not run:
        print(f"  아직 끝나지 않았습니다. 잠시 뒤 {actions_url} 에서 결과를 볼 수 있습니다.")
    elif run.get("conclusion") != "success":
        print(f"  [주의] 서버 실행이 실패했습니다({run.get('conclusion')}). {actions_url} 에서 빨간 표시를 눌러 내용을 확인하세요.")
        print("  이 PC의 7시 예약은 그대로 둡니다. 문제를 고친 뒤 이 메뉴를 다시 실행하세요.")
        return 1
    else:
        print("  서버 첫 실행 성공.")
        try:
            cloud.pull_state(cfg, session=session, force=True)
        except Exception:  # noqa: BLE001
            pass

    # 5. 이 PC는 보기 전용으로
    from .scheduler import unregister

    if not cfg.get("pc_collect"):   # 'PC 수집 + 서버 알림'이면 PC 예약은 그대로 둔다
        for m in unregister(cfg, "daily"):
            print("  " + m)
    _update_config(cfg, cloud_mode=True)
    print("\n완료했습니다. 이제 PC와 휴대폰이 꺼져 있어도 GitHub 서버가 매일 수집하고 알림을 보냅니다.")
    print(f"  · 관리자 모니터링 웹: {app_url(cfg).rstrip('/')}/admin.html  (지금 수집, 시험 알림, 수집 시각 변경, 앱 사용자 확인)")
    print("  · PC 웹사이트는 서버 자료를 받아 보여 줍니다(몇 분마다 자동으로 새로 받음).")
    print(f"  · 서버 실행 기록: {actions_url}")
    return 0


def hybrid_setup(cfg) -> int:
    from .cloud import CloudError, hybrid_on, pc_collect

    print("\n'PC 수집 + 서버 알림'으로 바꿉니다.")
    print("  · 매일 정한 시각에 이 PC가 공고를 수집해서 서버에 올리고 휴대폰에 알림을 보냅니다.")
    print("  · PC가 꺼져 있었으면 켜고 로그인한 뒤 바로 놓친 수집을 합니다.")
    print("  · PC가 꺼져 있어도 앱 보기, 알림 등록, 관리자 화면은 서버가 계속 맡습니다.\n")
    try:
        hybrid_on(cfg)
    except CloudError as e:
        print(f"[오류] {e}")
        return 1
    print("\n설정을 마쳤습니다.")
    if input("지금 한 번 수집해서 서버에 올려 볼까요? (Y/n): ").strip().lower() in ("", "y", "yes", "ㅛ"):
        print("수집 중입니다. 10~25분쯤 걸려요. 창을 닫지 마세요...")
        try:
            pc_collect(cfg, trigger="manual")
        except CloudError as e:
            print(f"[오류] {e}")
            return 1
    return 0


def cloud_off(cfg) -> int:
    print("\nGitHub 서버 사용을 멈추고 이 PC가 다시 수집하게 합니다.")
    if input("계속할까요? (y/N): ").strip().lower() not in ("y", "yes", "ㅛ"):
        return 0
    from .cloud import CloudError, pull_state

    try:
        pull_state(cfg, force=True)   # 서버의 최신 기록을 받아 이어 쓴다
        print("서버의 최신 기록을 받았습니다.")
    except CloudError as e:
        print(f"[주의] 서버 기록을 받지 못했습니다: {e}")
    _update_config(cfg, cloud_mode=False, pc_collect=False)
    from .cli import main

    main(["schedule-daily"])
    repo = cfg.get("app_repo")
    from .cloud import GH, WORKFLOW

    try:
        GH(env_secret(ENV_GITHUB_TOKEN), repo).req("PUT", f"/actions/workflows/{WORKFLOW}/disable")
        print("GitHub 서버 자동 실행을 껐습니다.")
    except Exception:  # noqa: BLE001
        print("\nGitHub 서버 자동 실행을 직접 꺼 주세요(두 곳에서 알림이 가지 않게):")
        print(f"  https://github.com/{repo}/actions → 왼쪽 'fordream' → 오른쪽 위 '...' → Disable workflow")
    return 0

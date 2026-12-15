"""공고 알리미 앱 처음 설정(대화형). 메뉴의 설정 마법사에서 실행한다.

- 앱 저장소 이름, 알림 등록 우편함 이름 → config.json / 알림용 키 → data/push_vapid.pem
- GitHub 토큰과 앱 비밀번호 → Windows 사용자 환경변수(setx). 파일·로그에는 남기지 않는다.
"""
from __future__ import annotations

import getpass
import re

from .config import ENV_APP_PASSWORD, ENV_GITHUB_TOKEN, env_secret
from .setuputil import _ask, _save_env, _update_config  # noqa: F401


def check_token(repo: str, tok: str) -> str:
    """토큰으로 저장소를 열어 본다. 'ok' 또는 사람이 읽을 설명을 돌려준다."""
    from .mobile import _new_session

    try:
        r = _new_session().get(f"https://api.github.com/repos/{repo}", timeout=30,
                               headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json",
                                        "User-Agent": "fordream-monitor"})
    except Exception as e:  # noqa: BLE001
        return f"GitHub에 연결하지 못했습니다({type(e).__name__}). 인터넷 연결을 확인하세요."
    if r.status_code == 200:
        return "ok"
    if r.status_code == 401:
        return "GitHub가 이 토큰을 거부했습니다(틀렸거나 만료됨). 토큰을 다시 복사해 붙여넣으세요."
    if r.status_code in (403, 404):
        return f"토큰은 맞지만 '{repo}' 저장소를 열 수 없습니다. 토큰 설정에서 이 저장소를 선택했는지 확인하세요."
    return f"확인 실패(HTTP {r.status_code})."


def setup_app(cfg) -> int:
    print("=" * 50)
    print(" 공고 알리미 앱 설정 (처음 한 번)")
    print("=" * 50)
    print("준비물: 알리미앱_설치안내.md 1단계(GitHub 저장소·토큰 만들기)를 먼저 끝내 주세요.\n")

    # 1. 저장소
    while True:
        repo = _ask("1) 앱 저장소 이름 (예: 내아이디/4dream-app)", cfg.get("app_repo") or "")
        repo = re.sub(r"^https?://github\.com/", "", repo).strip("/ ")
        if re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", repo):
            break
        print("   '아이디/저장소이름' 모양으로 입력하세요.")

    # 2. 토큰 (붙여넣은 값을 바로 GitHub에 확인한 뒤 저장)
    old_tok = env_secret(ENV_GITHUB_TOKEN)
    if old_tok and check_token(repo, old_tok) == "ok":
        print("2) 저장된 GitHub 토큰이 정상입니다. 바꾸려면 새 토큰을 붙여넣고, 그대로 두려면 Enter.")
    else:
        if old_tok:
            print("2) 저장된 GitHub 토큰이 맞지 않아 새로 받습니다.")
        old_tok = None
    for _ in range(5):
        raw = getpass.getpass("   GitHub 토큰 붙여넣기 (마우스 오른쪽 클릭, 화면에는 안 보입니다) 후 Enter: ")
        tok = re.sub(r"\s+", "", raw)
        if not tok and old_tok:
            break
        if not re.fullmatch(r"(github_pat_|ghp_)[A-Za-z0-9_]{20,250}", tok):
            print(f"   토큰 모양이 아닙니다(붙여넣은 글자 {len(tok)}자, 앞부분 '{tok[:6]}…'). "
                  "github_pat_ 로 시작하는 토큰만 복사해 다시 붙여넣으세요.")
            continue
        res = check_token(repo, tok)
        if res == "ok":
            _save_env(ENV_GITHUB_TOKEN, tok)
            print(f"   토큰 확인 완료({tok[:15]}…, {len(tok)}자).")
            break
        print("   " + res)
    else:
        print("   토큰 확인에 실패해 취소했습니다. 설치안내서 1단계 4번으로 토큰을 다시 만들어 보세요.")
        return 1

    # 3. 앱 비밀번호
    has_pw = bool(env_secret(ENV_APP_PASSWORD))
    while True:
        pw = getpass.getpass("3) 휴대폰 앱 비밀번호 정하기 (8자 이상, 화면에 안 보입니다" + (", 그대로 두려면 Enter" if has_pw else "") + "): ")
        if not pw and has_pw:
            break
        if len(pw) < 8:
            print("   8자 이상으로 정해 주세요.")
            continue
        if getpass.getpass("   한 번 더 입력: ") != pw:
            print("   두 번 입력한 비밀번호가 다릅니다.")
            continue
        _save_env(ENV_APP_PASSWORD, pw)
        break

    # 4. 앱 알림(웹 푸시) 준비: 이 PC 전용 키와 '알림 켜기' 우편함 이름을 자동으로 만든다
    _update_config(cfg, app_repo=repo)
    from .push import ensure_reg_topic, ensure_vapid

    ensure_vapid(cfg)
    ensure_reg_topic(cfg)

    from .mobile import app_url

    print("\n저장했습니다.")
    from .mobile import invite_link

    print(f"  알리미 앱 주소: {app_url(cfg)}")
    print(f"  초대 링크(보기 전용, 비밀번호 입력 없이 열림, 팀원에게만 보내세요):\n    {invite_link(cfg)}")
    from .mobile import admin_url

    print(f"  관리자 모니터링 웹(앱 비밀번호로 열림): {admin_url(cfg)}")
    print("  휴대폰에서 초대 링크를 열고 → 홈 화면에 추가 → 앱의 설정 → '알림 켜기'를 누르세요.")
    print("\n지금 앱에 자료를 올려 봅니다...")
    from .cli import main

    return main(["app-publish", "--no-notify"])

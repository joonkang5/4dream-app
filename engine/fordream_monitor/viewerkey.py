"""갤럭시 설치 앱(APK)에 들어 있는 '보기 전용 열쇠'를 이 PC에 등록한다.

설치 앱은 이 열쇠로 공고 자료를 열고(비밀번호 입력 없음), 앱 비밀번호(FORDREAM_APP_PASSWORD)는
관리자용(관리자 모니터링 웹, 원격 조작)으로만 쓰인다. 열쇠는 설치 파일과 함께 받은
'갤럭시앱_열쇠.txt'에서 한 번 읽어 환경변수(FORDREAM_VIEWER_KEY)에 저장하고 파일은 지운다.
"""
from __future__ import annotations

import re

from .config import ENV_VIEWER_KEY, env_secret

KEY_FILE = "갤럭시앱_열쇠.txt"
KEY_RE = re.compile(r"[A-Za-z0-9_-]{24,80}")


def import_viewer_key(cfg) -> str:
    """열쇠 파일이 있으면 등록한다. 화면에 보여 줄 안내(없으면 빈 문자열)를 돌려준다. 열쇠 값은 출력하지 않는다."""
    from .setuputil import _save_env

    path = cfg.root / KEY_FILE
    if not path.exists():
        return ""
    raw = path.read_text(encoding="utf-8-sig", errors="ignore")
    m = KEY_RE.search(raw.split("열쇠:")[-1])
    if not m:
        return f"'{KEY_FILE}' 파일 내용이 올바르지 않아 등록하지 않았습니다."
    key = m.group(0)
    same = env_secret(ENV_VIEWER_KEY) == key
    if not same:
        _save_env(ENV_VIEWER_KEY, key)
    try:
        path.unlink()
    except OSError:
        pass
    if same:
        return ""
    msg = "갤럭시 설치 앱 열쇠를 이 PC에 등록했습니다(파일은 지웠습니다)."
    if cfg.get("cloud_mode"):
        msg += "\n  GitHub 서버에도 알려야 합니다: 6. 개별 설정 → GitHub 서버 → 1. 프로그램·비밀값을 다시 올리기"
    else:
        msg += "\n  다음 수집부터(또는 7 → 6 '앱에 지금 자료 다시 올리기') 설치 앱이 열립니다."
    return msg

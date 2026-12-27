"""설정 파일(config.json)과 경로 관리. 인증키는 환경변수로만 읽는다."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent.parent

# 공공데이터포털(data.go.kr) 일반 인증키. 반드시 환경변수로 설정한다.
ENV_DATA_GO_KR_KEY = "DATA_GO_KR_SERVICE_KEY"

DEFAULTS = {
    "company_docs_dir": "",
    "company_docs": ["포드림_사업.md", "포드림_프로그램_개발운영현황_20261126.md"],
    "report_author": "최준강",
    "company_name": "주식회사 포드림",
    "first_run_days": 7,
    "overlap_days": 7,
    "schedule_time_kst": "07:00",
    "notify_time_kst": "",     # 비우면 수집 직후 알림. "07:00"처럼 쓰면 예약 수집 알림을 그 시각에 서버가 보냄
    "http_timeout_sec": 30,
    "max_pages_per_window": 100,
    "pdf_items_per_section": 15,
    "rows_per_page": 100,
    "board_max_pages": 5,
    "verify_max_items": 30,
    "pdf_font_path": "",
    "enabled_sources": [],
    # 공고 알리미 앱(휴대폰 홈 화면 앱). app_repo가 비어 있으면 앱 게시·알림을 하지 않는다.
    "app_repo": "",            # 예: "내깃허브아이디/4dream-app" (공개 저장소, GitHub Pages). 자료는 암호화되어 올라감
    "app_branch": "main",
    "app_url": "",             # 비워 두면 https://<아이디>.github.io/<저장소>/ 로 계산
    "app_keep_days": 90,       # 알리미 앱 '보관함'에 남길 기간(처음 받은 날 기준, 진행 중 공고는 항상 남김)
    "push_relay": "https://ntfy.sh",  # 휴대폰의 '알림 켜기' 요청을 PC가 받아 오는 우편함 서버
    "push_reg_topic": "",      # 우편함 이름(설정 때 자동 생성, 남이 추측하기 어려운 이름)
    "push_when_empty": False,  # 새 공고가 없어도 알림을 보낼지
    "push_ttl_sec": 43200,     # 휴대폰이 꺼져 있을 때 알림을 보관하는 시간(12시간)
    "web_port": 8770,          # PC 웹사이트 주소 http://127.0.0.1:8770
    "chatgpt_space_url": "https://chatgpt.com/space/page_6b18dddcf50081918a69d0c5d43c3f18",
}


@dataclass
class Config:
    values: dict
    root: Path
    sample: bool = False
    data_dir: Path = field(init=False)
    output_dir: Path = field(init=False)

    def __post_init__(self):
        suffix = "_sample" if self.sample else ""
        self.data_dir = Path(self.values.get("data_dir") or (self.root / f"data{suffix}"))
        self.output_dir = Path(self.values.get("output_dir") or (self.root / f"output{suffix}"))
        if self.sample:
            # 샘플 실행은 실데이터와 절대 섞이지 않도록 항상 별도 폴더를 쓴다.
            self.data_dir = self.root / "data_sample"
            self.output_dir = self.root / "output_sample"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        (self.output_dir / "reports").mkdir(exist_ok=True)
        (self.data_dir / "logs").mkdir(exist_ok=True)

    def __getitem__(self, k):
        return self.values.get(k, DEFAULTS.get(k))

    def get(self, k, default=None):
        v = self.values.get(k, DEFAULTS.get(k))
        return default if v is None else v

    @property
    def db_path(self) -> Path:
        return self.data_dir / "fordream.sqlite3"

    @property
    def lock_path(self) -> Path:
        return self.data_dir / "run.lock"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def reports_dir(self) -> Path:
        return self.output_dir / "reports"

    def company_docs_dir(self) -> Path | None:
        d = (self.get("company_docs_dir") or "").strip()
        if d:
            return Path(d)
        default = self.root / "회사자료"   # 비워 두면 프로그램 폴더의 '회사자료' 폴더를 쓴다
        return default if default.is_dir() else None


def load_config(root: Path | None = None, sample: bool = False, overrides: dict | None = None) -> Config:
    root = Path(root or os.environ.get("FORDREAM_HOME") or APP_ROOT)
    values = dict(DEFAULTS)
    cfg_file = root / "config.json"
    if cfg_file.exists():
        with open(cfg_file, encoding="utf-8-sig") as f:
            values.update({k: v for k, v in json.load(f).items() if not k.startswith("_")})
    if overrides:
        values.update(overrides)
    return Config(values=values, root=root, sample=sample)


# 비밀값은 환경변수로만 저장한다(setx). setx 직후 같은 창에서도 읽히도록 레지스트리도 본다.
ENV_APP_PASSWORD = "FORDREAM_APP_PASSWORD"     # 알리미 앱을 여는 비밀번호(자료 암호화에 사용)
ENV_GITHUB_TOKEN = "FORDREAM_GITHUB_TOKEN"     # 앱 저장소에 올릴 때 쓰는 GitHub 토큰
ENV_VIEWER_KEY = "FORDREAM_VIEWER_KEY"         # 설치 앱(보기 전용)에 들어 있는 열쇠. 없으면 앱 비밀번호를 쓴다


def env_secret(name: str) -> str | None:
    k = os.environ.get(name, "").strip()
    if not k and os.name == "nt":
        # setx로 저장한 값은 새 창에서만 보이므로, 레지스트리(HKCU\Environment)도 확인한다.
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as h:
                k = str(winreg.QueryValueEx(h, name)[0]).strip()
        except OSError:
            k = ""
    return k or None


def viewer_key() -> str | None:
    """보기 전용 앱이 공고 자료를 여는 열쇠. 앱 비밀번호(FORDREAM_APP_PASSWORD)는 관리자용으로 남는다."""
    return env_secret(ENV_VIEWER_KEY) or env_secret(ENV_APP_PASSWORD)


def data_go_kr_key() -> str | None:
    return env_secret(ENV_DATA_GO_KR_KEY)

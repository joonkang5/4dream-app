"""로그 설정. 인증키가 로그에 남지 않도록 마스킹 필터를 건다."""
from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import ENV_APP_PASSWORD, ENV_GITHUB_TOKEN, ENV_VIEWER_KEY, data_go_kr_key, env_secret

# 휴대폰 푸시 구독 주소(기기 식별 정보)는 로그·화면에 남기지 않는다
_PUSH_RE = re.compile(r"https://(fcm\.googleapis\.com|[\w.-]*push\.apple\.com|[\w.-]*push\.services\.mozilla\.com|[\w.-]*notify\.windows\.com)/\S+")
_KEY_RE = re.compile(r"(serviceKey|crtfcKey|ServiceKey|apiKey|api_key)=([^&\s'\"]+)")


def mask_secrets(text: str) -> str:
    text = _KEY_RE.sub(r"\1=***", text)
    text = _PUSH_RE.sub(r"https://\1/***", text)
    key = data_go_kr_key()
    if key and len(key) > 6:
        text = text.replace(key, "***")
        from urllib.parse import quote

        text = text.replace(quote(key, safe=""), "***")
    for name in (ENV_GITHUB_TOKEN, ENV_APP_PASSWORD, ENV_VIEWER_KEY):
        v = env_secret(name)
        if v and len(v) > 3:
            text = text.replace(v, "***")
    return text


class SecretFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001
            return True
        record.msg = mask_secrets(msg)
        record.args = ()
        return True


def setup_logging(log_dir: Path, verbose: bool = True) -> logging.Logger:
    logger = logging.getLogger("fordream")
    for h in list(logger.handlers):
        logger.removeHandler(h)
        h.close()
    logger.setLevel(logging.DEBUG)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = RotatingFileHandler(log_dir / "fordream.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    fh.setLevel(logging.DEBUG)
    fh.addFilter(SecretFilter())
    logger.addHandler(fh)
    if verbose:
        import sys

        if sys.stdout is not None:  # pythonw(예약 실행)에서는 콘솔이 없음
            sh = logging.StreamHandler(sys.stdout)
            sh.setFormatter(logging.Formatter("%(message)s"))
            sh.setLevel(logging.INFO)
            sh.addFilter(SecretFilter())
            logger.addHandler(sh)
    return logger


log = logging.getLogger("fordream")

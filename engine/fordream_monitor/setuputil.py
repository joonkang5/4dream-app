"""설정 화면에서 함께 쓰는 작은 도구: 환경변수 저장, config.json 갱신, 입력 받기."""
from __future__ import annotations

import json
import os
import subprocess


def _save_env(name: str, value: str) -> None:
    """비밀값은 이 PC 사용자 환경변수에만 저장한다(setx). 파일에는 쓰지 않는다."""
    os.environ[name] = value
    if os.name == "nt":
        subprocess.run(["setx", name, value], check=True, stdout=subprocess.DEVNULL)  # noqa: S603,S607


def _update_config(cfg, **vals) -> None:
    path = cfg.root / "config.json"
    data = {}
    if path.exists():
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    data.update(vals)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    cfg.values.update(vals)


def _ask(prompt: str, default: str = "") -> str:
    v = input(f"{prompt}{f' [{default}]' if default else ''}: ").strip()
    return v or default

"""수집하는 동안 PC가 절전으로 다시 들어가지 않게 막는다(Windows 전용).

예약 작업이 절전에서 PC를 깨워도, 사용자 입력이 없으면 Windows는 몇 분 뒤
다시 절전에 들어갈 수 있다. 8~10분 걸리는 수집이 중간에 멈추지 않도록
실행 프로세스가 살아 있는 동안 '시스템 사용 중'으로 표시한다.
이 표시는 프로세스가 끝나면 Windows가 자동으로 풀어 준다.
"""
from __future__ import annotations

import os

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


def keep_awake() -> bool:
    if os.name != "nt":
        return False
    try:
        import ctypes

        return bool(ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED))
    except Exception:  # noqa: BLE001
        return False


def allow_sleep() -> None:
    if os.name != "nt":
        return
    try:
        import ctypes

        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
    except Exception:  # noqa: BLE001
        pass

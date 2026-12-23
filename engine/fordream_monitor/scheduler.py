"""Windows 작업 스케줄러 등록·해제·조회.

- 작업은 XML 정의로 등록한다(지역 설정에 따라 날짜 형식이 달라지는 schtasks /SD 문제를 피함).
- StartBoundary에 +09:00을 붙여 한국시간 기준으로 등록한다(PC 시간대가 달라도 KST 07:00).
- StartWhenAvailable=true: PC가 꺼져 있거나 절전이라 놓친 일정은 PC를 사용할 수 있게 되면 바로 실행.
- MultipleInstancesPolicy=IgnoreNew: 이전 실행이 아직 돌고 있으면 새 실행을 시작하지 않음
  (프로그램 자체 잠금과 이중으로 중복 실행 방지).
"""
from __future__ import annotations

import getpass
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

from . import db as dbm
from .timeutil import KST, iso, now_kst, parse_iso

TASK_DAILY = "FordreamMonitor_Daily"
TASK_ONCE = "FordreamMonitor_OnceTest"
TASK_WEB = "FordreamMonitor_Web"


class PastTimeError(ValueError):
    pass


def python_for_task() -> str:
    exe = Path(sys.executable)
    pw = exe.with_name("pythonw.exe")
    return str(pw if pw.exists() else exe)


def is_store_python() -> bool:
    """Microsoft Store판 Python(WindowsApps 아래 설치)인지. 이 경우 실행 파일이 앱 패키지 안의
    별칭 경로라 작업 스케줄러에서 직접 지정하면 시작에 실패할 수 있어, 배치 래퍼로 실행한다."""
    cands = [sys.base_prefix, getattr(sys, "_base_executable", ""), sys.executable]
    return any("windowsapps" in str(c).lower() for c in cands)


def task_action(root: Path, trigger: str) -> tuple[str, str]:
    """(Command, Arguments). 기본은 가상환경 pythonw.exe(창 없음). Store판 Python이면
    cmd.exe로 run_scheduled.bat을 실행하고 콘솔 출력을 data\\logs\\scheduled_console.log에 남긴다."""
    if is_store_python():
        return hidden_bat_action(root, "run_scheduled.bat", trigger)
    return python_for_task(), _run_args(trigger)


def hidden_bat_action(root: Path, bat: str, *args: str) -> tuple[str, str]:
    """배치 파일을 창 없이 실행한다(wscript + run_hidden.vbs). 검은 창이 뜨면 사용자가 닫아
    수집이 중간에 끊기는 일이 있어, 창을 띄우지 않는다. vbs가 없으면 예전처럼 cmd.exe로 실행."""
    windir = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    vbs = Path(root) / "run_hidden.vbs"
    if vbs.exists():
        tail = " ".join(args)
        return str(Path(windir) / "System32" / "wscript.exe"), f'//B //NoLogo "{vbs}" {bat}' + (f" {tail}" if tail else "")
    tail = (" " + " ".join(args)) if args else ""
    return str(Path(windir) / "System32" / "cmd.exe"), f'/c ""{Path(root) / bat}"{tail}"'



def task_xml(start: datetime | None, daily: bool, command: str, arguments: str, workdir: str, wake: bool = False,
             description: str = "", logon: bool = False) -> str:
    user = os.environ.get("USERDOMAIN", "") + "\\" + getpass.getuser() if os.environ.get("USERDOMAIN") else getpass.getuser()
    if logon:
        trig = f"<LogonTrigger><Enabled>true</Enabled><UserId>{escape(user)}</UserId><Delay>PT30S</Delay></LogonTrigger>"
    elif daily:
        start = start.astimezone(KST)
        sb = start.strftime("%Y-%m-%dT%H:%M:%S+09:00")
        trig = (f"<CalendarTrigger><StartBoundary>{sb}</StartBoundary><Enabled>true</Enabled>"
                f"<ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay></CalendarTrigger>")
    else:
        sb = start.astimezone(KST).strftime("%Y-%m-%dT%H:%M:%S+09:00")
        trig = f"<TimeTrigger><StartBoundary>{sb}</StartBoundary><Enabled>true</Enabled></TimeTrigger>"
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>{escape(description)}</Description></RegistrationInfo>
  <Triggers>{trig}</Triggers>
  <Principals><Principal id="Author"><UserId>{escape(user)}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd><RestartOnIdle>false</RestartOnIdle></IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>{'true' if wake else 'false'}</WakeToRun>
    <ExecutionTimeLimit>{'PT0S' if logon else 'PT2H'}</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author"><Exec><Command>{escape(command)}</Command><Arguments>{escape(arguments)}</Arguments><WorkingDirectory>{escape(workdir)}</WorkingDirectory></Exec></Actions>
</Task>
"""


def next_daily(time_str: str, now=None) -> datetime:
    now = now or now_kst()
    h, m = (int(x) for x in time_str.split(":"))
    t = now.replace(hour=h, minute=m, second=0, microsecond=0)
    return t if t > now else t + timedelta(days=1)


def last_expected_daily(time_str: str, registered_at: datetime, now=None) -> datetime | None:
    now = now or now_kst()
    h, m = (int(x) for x in time_str.split(":"))
    t = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if t > now:
        t -= timedelta(days=1)
    return t if t >= registered_at else None


def _schtasks(args: list[str]) -> tuple[int, str]:
    if os.name != "nt":
        return 1, "Windows가 아니어서 작업 스케줄러를 사용할 수 없습니다."
    p = subprocess.run(["schtasks", *args], capture_output=True, text=True, encoding="mbcs", errors="replace")
    return p.returncode, (p.stdout + p.stderr).strip()


def _register(name: str, xml: str) -> tuple[int, str]:
    fd, tmp = tempfile.mkstemp(suffix=".xml")
    os.close(fd)
    Path(tmp).write_text(xml, encoding="utf-16")
    try:
        return _schtasks(["/Create", "/TN", name, "/XML", tmp, "/F"])
    finally:
        os.unlink(tmp)


def _run_args(trigger: str) -> str:
    return f"-m fordream_monitor run --trigger {trigger}"


def register_daily(cfg, time_str: str | None = None, wake: bool = False, dry_run: bool = False) -> tuple[bool, str, datetime]:
    time_str = time_str or cfg.get("schedule_time_kst", "07:00")
    if not re.fullmatch(r"\d{1,2}:\d{2}", time_str):
        raise ValueError("시각은 HH:MM 형식으로 입력하세요(예: 07:00)")
    first = next_daily(time_str)
    cmd, args = task_action(cfg.root, "scheduled")
    xml = task_xml(first, True, cmd, args, str(cfg.root), wake,
                   "포드림 사업공고 모니터링 - 매일 정기 실행(한국시간)")
    if dry_run:
        return True, xml, first
    code, out = _register(TASK_DAILY, xml)
    if code == 0:
        con = dbm.connect(cfg.db_path)
        dbm.set_setting(con, "schedule_daily_time", time_str)
        dbm.set_setting(con, "schedule_daily_registered_at", iso(now_kst()))
        con.close()
    return code == 0, out, first


def register_web(cfg, dry_run: bool = False) -> tuple[bool, str]:
    """PC에 로그인하면 웹사이트(창 없음)를 켜 둔다. 휴대폰 '알림 켜기' 요청도 1분마다 받아 온다."""
    if is_store_python():
        cmd, args = hidden_bat_action(cfg.root, "run_web.bat")
    else:
        cmd, args = python_for_task(), "-m fordream_monitor web --no-browser"
    xml = task_xml(None, False, cmd, args, str(cfg.root), description="포드림 공고 알리미 - PC 웹사이트 자동 시작", logon=True)
    if dry_run:
        return True, xml
    code, out = _register(TASK_WEB, xml)
    if code == 0:
        _schtasks(["/Run", "/TN", TASK_WEB])  # 지금 바로도 켠다
    return code == 0, out


def register_once(cfg, when: datetime, dry_run: bool = False, now=None) -> tuple[bool, str]:
    now = now or now_kst()
    if when <= now:
        raise PastTimeError(f"지정한 시각 {when:%Y-%m-%d %H:%M}(한국시간)은 이미 지난 시각입니다. 현재 {now:%Y-%m-%d %H:%M} 이후로 지정하세요.")
    cmd, args = task_action(cfg.root, "once-test")
    xml = task_xml(when, False, cmd, args, str(cfg.root), False,
                   "포드림 사업공고 모니터링 - 일회성 예약 테스트")
    if dry_run:
        return True, xml
    code, out = _register(TASK_ONCE, xml)
    if code == 0:
        con = dbm.connect(cfg.db_path)
        dbm.set_setting(con, "schedule_once_at", iso(when))
        con.close()
    return code == 0, out


def unregister(cfg, which: str = "all") -> list[str]:
    msgs = []
    con = dbm.connect(cfg.db_path)
    for name, keys, w in ((TASK_DAILY, ["schedule_daily_time", "schedule_daily_registered_at"], "daily"),
                          (TASK_ONCE, ["schedule_once_at"], "once"), (TASK_WEB, [], "web")):
        if which not in ("all", w):
            continue
        code, out = _schtasks(["/Delete", "/TN", name, "/F"])
        msgs.append(f"{name}: {'해제됨' if code == 0 else '해제 실패 또는 등록되어 있지 않음'} {out}")
        for k in keys:
            dbm.del_setting(con, k)
    con.close()
    return msgs


_RESULT_TEXT = {0: "성공(0x0)", 1: "오류(0x1) - 프로그램이 오류로 끝남", 2: "부분 성공(0x2)", 3: "중복 실행 방지로 건너뜀(0x3)",
                0x41300: "준비됨", 0x41301: "현재 실행 중(0x41301)", 0x41302: "사용 안 함", 0x41303: "아직 실행된 적 없음(0x41303)",
                0x41306: "사용자가 종료함", 0x8004131F: "이미 실행 중이라 새 실행을 시작하지 않음"}


def result_text(code) -> str:
    try:
        c = int(code) & 0xFFFFFFFF
    except (TypeError, ValueError):
        return "알 수 없음"
    return _RESULT_TEXT.get(c, f"코드 0x{c:X}")


def _ps_date(v):
    if not v:
        return None
    if isinstance(v, str):
        m = re.search(r"/Date\((-?\d+)\)/", v)
        if m:
            ms = int(m.group(1))
            if ms <= 0:
                return None
            return datetime.fromtimestamp(ms / 1000, KST)
        try:
            dt = datetime.fromisoformat(v)
            if dt.year < 2000:
                return None
            return dt.astimezone(KST) if dt.tzinfo else dt.astimezone().astimezone(KST)
        except ValueError:
            return None
    return None


def query_task(name: str) -> dict | None:
    """작업 스케줄러에 등록된 작업의 마지막 실행 시각·결과·다음 실행 시각(KST)."""
    if os.name != "nt":
        return None
    ps = (f"$i = Get-ScheduledTaskInfo -TaskName '{name}' -ErrorAction Stop; "
          "$i | Select-Object LastRunTime,LastTaskResult,NextRunTime,NumberOfMissedRuns | ConvertTo-Json -Compress")
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=30,
                           encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0 or not p.stdout.strip():
        return {"registered": False}
    try:
        j = json.loads(p.stdout.strip())
    except ValueError:
        return None
    return {"registered": True, "last_run": _ps_date(j.get("LastRunTime")), "last_result": j.get("LastTaskResult"),
            "last_result_text": result_text(j.get("LastTaskResult")), "next_run": _ps_date(j.get("NextRunTime")),
            "missed": j.get("NumberOfMissedRuns")}


def schedule_state(con, now=None) -> dict:
    now = now or now_kst()
    daily = dbm.get_setting(con, "schedule_daily_time")
    reg = parse_iso(dbm.get_setting(con, "schedule_daily_registered_at"))
    once = parse_iso(dbm.get_setting(con, "schedule_once_at"))
    st = {"daily_time": daily, "once_at": once, "next": None, "expected_recent": []}
    cands = []
    if daily:
        cands.append(next_daily(daily, now))
        le = last_expected_daily(daily, reg or now, now)
        if le:
            st["expected_recent"].append(("매일 정기", le))
    if once:
        if once > now:
            cands.append(once)
        else:
            st["expected_recent"].append(("일회성 테스트", once))
    st["next"] = min(cands) if cands else None
    return st

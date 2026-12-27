"""수집 시각과 알림 시각을 나누는 기능.

config의 notify_time_kst가 비어 있으면 예전처럼 수집이 끝나자마자 알림을 보낸다.
값이 있으면(예: "07:00") 예약 수집(오후 4시 30분 등)의 알림을 미뤄 두었다가
GitHub 서버가 그 시각이 지난 뒤 처음 깨어날 때 보낸다. 그래서 알림 시각에는 PC가 꺼져 있어도 된다.

DB 설정값(서버와 PC가 상태 파일로 함께 씀)
- notify_run_id: 알림을 보낸 마지막 수집 실행 번호
- notify_sent_date: 그 알림을 보낸 날(YYYY-MM-DD, 한국시간)
"""
from __future__ import annotations

from . import db as dbm
from .timeutil import now_kst


def notify_time(cfg) -> str:
    v = str(cfg.get("notify_time_kst") or "").strip()
    try:
        hh, mm = (int(x) for x in v.split(":"))
    except ValueError:
        return ""
    return f"{hh:02d}:{mm:02d}" if 0 <= hh < 24 and 0 <= mm < 60 else ""


def _at(cfg, now):
    hh, mm = (int(x) for x in notify_time(cfg).split(":"))
    return now.replace(hour=hh, minute=mm, second=0, microsecond=0)


def should_defer(cfg, con, trigger: str, now=None) -> bool:
    """이번 수집의 알림을 미룰지. 직접 누른 수집은 바로 보낸다.
    오늘 알림 시각이 지났는데 오늘 알림이 아직 안 나갔으면(전날 수집을 못 한 날 등) 바로 보낸다.
    단, 아직 알리지 않은 앞선 수집이 있으면 서버가 그것부터 차례로 보내도록 미룬다(곧 서버가 보냄)."""
    if trigger != "scheduled" or not notify_time(cfg) or not cfg.get("pc_collect"):
        return False
    now = now or now_kst()
    if now < _at(cfg, now):
        return True
    if dbm.get_setting(con, "notify_sent_date") == now.strftime("%Y-%m-%d"):
        return True
    return bool(_unsent(con))


def mark_sent(con, run_id: int, now=None) -> None:
    now = now or now_kst()
    dbm.set_setting(con, "notify_run_id", str(run_id))
    dbm.set_setting(con, "notify_sent_date", now.strftime("%Y-%m-%d"))
    con.commit()


def _unsent(con) -> list:
    """알림을 아직 보내지 않은 끝난 수집들(날마다 마지막 것 하나씩, 오래된 순)."""
    try:
        done = int(dbm.get_setting(con, "notify_run_id") or 0)
    except ValueError:
        done = 0
    rows = con.execute("SELECT id, started_at FROM runs WHERE status IN ('success','partial') AND id>? "
                       "ORDER BY id", (done,)).fetchall()
    by_day = {}
    for r in rows:
        by_day[(r["started_at"] or "")[:10]] = r
    return list(by_day.values())


def pending_runs(cfg, con, now=None) -> list:
    """알림 시각이 지났고 오늘 알림이 아직이면, 알리지 않은 수집들을 돌려준다(오래된 순)."""
    if not notify_time(cfg):
        return []
    now = now or now_kst()
    if now < _at(cfg, now) or dbm.get_setting(con, "notify_sent_date") == now.strftime("%Y-%m-%d"):
        return []
    return _unsent(con)

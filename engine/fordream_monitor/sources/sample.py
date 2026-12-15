"""테스트용 샘플 출처. 실제 공고가 아니며, 샘플 실행(--sample)에서만 사용된다.
결과물은 data_sample/, output_sample/ 폴더에 따로 저장되고 모든 화면에 '테스트 샘플'로 표시된다."""
from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path

from ..timeutil import now_kst

from ..store import NoticeRecord
from .base import CollectResult, Source, SourceError

DEFAULT_FIXTURE = Path(__file__).resolve().parent.parent / "samples" / "sample_notices.json"


_REL = re.compile(r"@([+-]\d+)d(?: (\d{2}):(\d{2}))?")


def _resolve(v, now):
    if isinstance(v, dict):
        return {k: _resolve(x, now) for k, x in v.items()}
    if isinstance(v, list):
        return [_resolve(x, now) for x in v]
    if isinstance(v, str) and "@" in v:
        def one(m, as_iso):
            d = now + timedelta(days=int(m.group(1)))
            d = d.replace(hour=int(m.group(2) or 0), minute=int(m.group(3) or 0), second=0)
            return d.isoformat(timespec="seconds") if as_iso else d.strftime("%Y-%m-%d %H:%M")
        m = _REL.fullmatch(v)
        if m:
            return one(m, True)
        return _REL.sub(lambda m: one(m, False), v)
    return v


def load_fixture(cfg, now=None) -> dict:
    p = Path(cfg.get("sample_fixture") or DEFAULT_FIXTURE)
    return _resolve(json.loads(p.read_text(encoding="utf-8")), now or now_kst())


class SampleSource(Source):
    sample = True
    implemented = True
    status = "테스트 샘플"
    kinds = ["샘플"]

    def __init__(self, cfg, sid: str, spec: dict, session=None):
        super().__init__(cfg, session)
        self.id = sid
        self.name = spec.get("name", sid)
        self.org = spec.get("org", "샘플기관")
        self.spec = spec

    def collect(self, since, until) -> CollectResult:
        mode = self.spec.get("mode", "ok")
        if mode == "fail":
            raise SourceError(self.spec.get("error", "샘플: 연결 실패(테스트)"))
        res = CollectResult()
        pages = self.spec.get("pages", [self.spec.get("items", [])])
        for i, items in enumerate(pages):
            if mode == "partial" and i == len(pages) - 1:
                res.pages_failed += 1
                res.complete = False
                res.errors.append(f"샘플: {i + 1}쪽 응답 시간 초과(테스트)")
                break
            res.pages_read += 1
            res.fetched += len(items)
            for it in items:
                res.records.append(NoticeRecord(source_id=self.id, **it))
        return res


def sample_sources(cfg, session=None) -> list[Source]:
    fx = load_fixture(cfg)
    return [SampleSource(cfg, sid, spec, session) for sid, spec in fx["sources"].items()]

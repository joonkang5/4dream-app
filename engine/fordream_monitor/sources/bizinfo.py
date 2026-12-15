"""중소벤처기업부 '중소기업 지원사업 공고 조회 서비스'(기업마당 데이터, 공공데이터포털).

공식 근거(2026-12-09 확인): https://www.data.go.kr/data/15157820/openapi.do
End Point https://apis.data.go.kr/1421000/bizinfo, 오퍼레이션 /pblancBsnsService
요청: serviceKey(필수), dataType, pageNo, numOfRows, searchLclasId, hashtags, pblancId, registDe, updtPnttm
응답: pblancNm, pblancUrl, pblancId, jrsdInsttNm, excInsttNm, bsnsSumryCn, pldirSportRealmLclasCodeNm,
      creatPnttm, reqstBeginEndDe, updtPnttm, trgetNm, hashtags, refrncNm, rceptEngnHmpgUrl 등
※ registDe/updtPnttm의 날짜 형식은 공식 문서에 예시가 없어 사용하지 않는다. 최신 목록을 쪽 단위로 읽고
  등록일시(creatPnttm)로 조회 범위를 걸러낸다. 기업마당은 부처·지자체·테크노파크·유관기관 공고를 모아 제공한다.
"""
from __future__ import annotations

import re

from ..config import data_go_kr_key
from ..logutil import log
from ..store import NoticeRecord
from ..timeutil import iso, parse_kst
from .base import ST_KEY, CollectResult, KeyMissing, Source, SourceError, clean, describe, parse_data_go_kr
from .nipa import stage_of

URL = "https://apis.data.go.kr/1421000/bizinfo/pblancBsnsService"
_D = r"(\d{4}[-.]?\d{2}[-.]?\d{2})"


def parse_period(s: str | None):
    if not s:
        return None, None
    m = re.findall(_D, s)
    if len(m) >= 2:
        return parse_kst(m[0].replace(".", "-")), parse_kst(m[1].replace(".", "-"))
    return None, None


class BizinfoApi(Source):
    id = "bizinfo_api"
    name = "기업마당 지원사업 공고(중기부 OpenAPI)"
    org = "중소벤처기업부(기업마당)"
    kinds = ["정부지원사업", "R&D공고"]
    status = ST_KEY
    needs_key = True
    implemented = True
    doc_url = "https://www.data.go.kr/data/15157820/openapi.do"
    note = "부처·지자체·테크노파크 공고 포함. 날짜 조회 파라미터 형식 미기재로 최신순 목록을 읽어 등록일로 거름(키 발급 후 정렬 순서 실검증 필요)."

    def collect(self, since, until) -> CollectResult:
        key = data_go_kr_key()
        if not key:
            raise KeyMissing("공공데이터포털 인증키(DATA_GO_KR_SERVICE_KEY)가 설정되지 않았습니다.")
        res = CollectResult()
        rows = int(self.cfg.get("rows_per_page", 100))
        max_pages = int(self.cfg.get("max_pages_per_window", 100))
        for page in range(1, max_pages + 1):
            try:
                r = self.get(URL, params={"serviceKey": key, "pageNo": page, "numOfRows": rows, "dataType": "json"})
                items, total, code, msg = parse_data_go_kr(r)
            except SourceError as e:
                res.pages_failed += 1
                res.complete = False
                res.errors.append(f"{page}쪽: {e}")
                break
            if code and code not in ("00", "0", "INFO-000"):
                if code in ("03", "INFO-200"):
                    res.pages_read += 1
                    break
                res.pages_failed += 1
                res.complete = False
                res.errors.append(f"{page}쪽: {describe(code, msg)}")
                break
            res.pages_read += 1
            res.fetched += len(items)
            if page == 1 or page % 5 == 0:
                log.info(f"     · {self.name.split('(')[0].strip()}: {page}쪽 (누적 {res.fetched}건 / 전체 {total}건)")
            older = 0
            for it in items:
                created = parse_kst((clean(it.get("creatPnttm")) or "")[:19])
                _a, b = parse_period(clean(it.get("reqstBeginEndDe")))
                open_now = b is not None and b >= until.replace(hour=0, minute=0, second=0)
                if created and created < since and not open_now:
                    older += 1
                    continue
                res.records.append(self.to_record(it))
            if not items or page * rows >= total or older == len(items):
                break
        return res

    def to_record(self, it) -> NoticeRecord:
        title = clean(it.get("pblancNm")) or "(공고명 없음)"
        a, b = parse_period(clean(it.get("reqstBeginEndDe")))
        org = clean(it.get("excInsttNm")) or clean(it.get("jrsdInsttNm"))
        elig = {}
        if clean(it.get("trgetNm")):
            elig["기업규모"] = f"지원대상: {clean(it.get('trgetNm'))}"
        return NoticeRecord(
            source_id=self.id, publisher=clean(it.get("jrsdInsttNm")) or self.org, stage=stage_of(title),
            title=title, url=clean(it.get("pblancUrl")), notice_no=None, org=org, original_org=org,
            demand_org=clean(it.get("jrsdInsttNm")),
            posted_at=iso(parse_kst((clean(it.get("creatPnttm")) or "")[:19])),
            deadline_at=iso(b.replace(hour=23, minute=59)) if b else None,
            apply_period=(clean(it.get("reqstBeginEndDe")) + " (마감 시각은 원문 확인)") if clean(it.get("reqstBeginEndDe")) else None,
            eligibility=elig,
            tasks=clean(it.get("bsnsSumryCn"))[:500] if clean(it.get("bsnsSumryCn")) else None,
            summary=" ".join(filter(None, [clean(it.get("pldirSportRealmLclasCodeNm")), clean(it.get("hashtags"))])),
            external_id=clean(it.get("pblancId")), raw=it,
        )

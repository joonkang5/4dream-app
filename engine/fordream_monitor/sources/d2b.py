"""방위사업청 국방전자조달(D2B) 군수품조달정보 입찰공고 (공공데이터포털).

공식 근거(2026-12-09 확인): https://www.data.go.kr/data/15158416/openapi.do
End Point https://apis.data.go.kr/1690000/BidPblancInfoService, 오퍼레이션 /getDmstcCmpetBidPblancList(국내 경쟁입찰공고 목록)
응답: pblancSe, pblancDate, pblancNo, pblancOdr, g2bPblancNo, bidNm, ornt, orntCode,
      bidPartcptRegistClosDt, biddocPresentnClosDt, opengDt, cntrctMth, bidStle, busiDivs 등
※ anmtDateBegin/anmtDateEnd(공고일자)의 형식은 공식 문서에 예시가 없어 사용하지 않는다.
  쪽 단위로 읽고 공고일자로 조회 범위를 걸러낸다(키 발급 후 정렬 순서 실검증 필요).
조달계획(15158418, PrcurePlanInfoService)은 응답 필드 검증 전이라 '구현 대기'로 둔다.
"""
from __future__ import annotations

from ..config import data_go_kr_key
from ..logutil import log
from ..store import NoticeRecord
from ..timeutil import iso, parse_kst
from .base import ST_KEY, CollectResult, KeyMissing, Source, SourceError, clean, describe, parse_data_go_kr

URL = "https://apis.data.go.kr/1690000/BidPblancInfoService/getDmstcCmpetBidPblancList"


class D2BBid(Source):
    id = "d2b_bid"
    name = "국방전자조달 국내 경쟁입찰공고(방위사업청 OpenAPI)"
    org = "방위사업청(국방전자조달)"
    kinds = ["입찰공고"]
    status = ST_KEY
    needs_key = True
    implemented = True
    doc_url = "https://www.data.go.kr/data/15158416/openapi.do"
    note = "공고일자 파라미터 형식 미기재로 목록을 쪽 단위로 읽어 공고일자로 거름(키 발급 후 실검증 필요)."

    def collect(self, since, until) -> CollectResult:
        key = data_go_kr_key()
        if not key:
            raise KeyMissing("공공데이터포털 인증키(DATA_GO_KR_SERVICE_KEY)가 설정되지 않았습니다.")
        res = CollectResult()
        rows = int(self.cfg.get("rows_per_page", 100))
        max_pages = int(self.cfg.get("max_pages_per_window", 100))
        for page in range(1, max_pages + 1):
            try:
                r = self.get(URL, params={"serviceKey": key, "pageNo": page, "numOfRows": rows, "type": "json"})
                items, total, code, msg = parse_data_go_kr(r)
            except SourceError as e:
                res.pages_failed += 1
                res.complete = False
                res.errors.append(f"{page}쪽: {e}")
                break
            if code in ("03", "INFO-200"):
                res.pages_read += 1
                break
            if code and code not in ("00", "0", "INFO-000"):
                res.pages_failed += 1
                res.complete = False
                res.errors.append(f"{page}쪽: {describe(code, msg)}")
                break
            res.pages_read += 1
            res.fetched += len(items)
            if page == 1 or page % 5 == 0:
                log.info(f"     · {self.name.split('(')[0].strip()}: {page}쪽 (누적 {res.fetched}건 / 전체 {total}건)")
            for it in items:
                d = parse_kst(clean(it.get("pblancDate")))
                if d and d < since.replace(hour=0, minute=0, second=0):
                    continue
                rec = self.to_record(it)
                if rec:
                    res.records.append(rec)
            if not items or page * rows >= total:
                break
            if page == max_pages:
                res.complete = False
                res.errors.append(f"최대 {max_pages}쪽까지만 조회")
        return res

    def to_record(self, it):
        no = clean(it.get("pblancNo"))
        if not no:
            return None
        se = clean(it.get("pblancSe"))
        return NoticeRecord(
            source_id=self.id, publisher=clean(it.get("ornt")) or self.org, stage="입찰공고",
            title=clean(it.get("bidNm")) or "(입찰명 없음)", url=None, notice_no=no,
            notice_ord=clean(it.get("pblancOdr")), org=clean(it.get("ornt")),
            posted_at=iso(parse_kst(clean(it.get("pblancDate")))),
            deadline_at=iso(parse_kst(clean(it.get("biddocPresentnClosDt")))),
            notice_kind=se, status=("취소" if se and "취소" in se else None),
            tasks=" ".join(filter(None, [clean(it.get("busiDivs")), clean(it.get("cntrctMth")), clean(it.get("bidStle"))])),
            related_keys={"g2bPblancNo": clean(it.get("g2bPblancNo"))} if clean(it.get("g2bPblancNo")) else {},
            external_id=f"{no}-{clean(it.get('pblancOdr')) or ''}", raw=it,
        )

"""조달청 나라장터 OpenAPI (공공데이터포털).

공식 근거(2026-12-09 확인)
- 입찰공고정보서비스: https://www.data.go.kr/data/15129394/openapi.do
  End Point https://apis.data.go.kr/1230000/ad/BidPublicInfoService02
  참고문서 '조달청_OpenAPI참고자료_나라장터_입찰공고정보서비스_1.3_261110.docx'
  inqryDiv 1:등록일시 2:입찰공고번호 3:변경일시, inqryBgnDt/inqryEndDt 'YYYYMMDDHHMM',
  (26.11.10 공지) 조회기간 최대 7일
- 사전규격정보서비스: https://www.data.go.kr/data/15129437/openapi.do
  https://apis.data.go.kr/1230000/ao/HrcspSsstndrdInfoService (getPublicPrcureThngInfoServc 등)
- 발주계획현황서비스: https://www.data.go.kr/data/15129462/openapi.do
  https://apis.data.go.kr/1230000/ao/OrderPlanSttusService (getOrderPlanSttusListServc 등)
  inqryDiv 1: orderBgnYm/orderEndYm(YYYYMM, 최대1년) + inqryBgnDt/inqryEndDt(게시일시, 최대1개월)
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta

from ..config import data_go_kr_key
from ..logutil import log
from ..store import NoticeRecord
from ..timeutil import iso, parse_kst
from .base import (ST_KEY, CollectResult, KeyMissing, Source, SourceError, clean, describe,
                   parse_data_go_kr, won)

BID_BASE = "https://apis.data.go.kr/1230000/ad/BidPublicInfoService02"
SPEC_BASE = "https://apis.data.go.kr/1230000/ao/HrcspSsstndrdInfoService"
PLAN_BASE = "https://apis.data.go.kr/1230000/ao/OrderPlanSttusService"
G2B_ORG = "조달청(나라장터)"
OK_CODES = {"00", "0", "INFO-000"}
NODATA_CODES = {"03", "INFO-200"}
FATAL_CODES = {"10", "12", "20", "22", "30", "31", "32"}


def _chunks(since: datetime, until: datetime, max_days: int = 7):
    """조회기간 제한(최대 7일) 안에 들도록 나눈다. 시작일 포함 달력 날짜 기준 max_days일을 넘지 않게
    [a, a의 날짜+max_days-1일 23:59]로 자른다(경계 해석 차이로 '입력범위값 초과'가 나지 않도록)."""
    cur = since.replace(second=0, microsecond=0)
    while cur < until:
        day_end = cur.replace(hour=23, minute=59) + timedelta(days=max_days - 1)
        end = min(day_end, until)
        yield cur, end
        cur = (end + timedelta(minutes=1)).replace(second=0, microsecond=0)


class _G2BBase(Source):
    org = G2B_ORG
    status = ST_KEY
    needs_key = True
    implemented = True
    base = ""
    ops: list = []   # (operation, 업무구분)

    def _params_for(self, a: datetime, b: datetime) -> dict:
        return {"inqryDiv": "1", "inqryBgnDt": a.strftime("%Y%m%d%H%M"), "inqryEndDt": b.strftime("%Y%m%d%H%M")}

    def windows(self, since, until):
        return list(_chunks(since, until, 7))

    def collect(self, since, until) -> CollectResult:
        key = data_go_kr_key()
        if not key:
            raise KeyMissing("공공데이터포털 인증키(DATA_GO_KR_SERVICE_KEY)가 설정되지 않았습니다.")
        res = CollectResult()
        for op, div in self.ops:
            for a, b in self.windows(since, until):
                if self._fetch_window(res, key, op, div, a, b) == "fatal":
                    return res  # 키·권한·일일한도 문제는 다른 조회도 같은 결과
        return res

    def _fetch_window(self, res, key, op, div, a, b, depth=0) -> str:
        rows = int(self.cfg.get("rows_per_page", 100))
        max_pages = int(self.cfg.get("max_pages_per_window", 100))
        page, total_pages = 1, 1
        while page <= total_pages:
            params = {"serviceKey": key, "pageNo": page, "numOfRows": rows, "type": "json"}
            params.update(self._params_for(a, b))
            where = f"{op} {a:%m-%d %H:%M}~{b:%m-%d %H:%M} {page}쪽"
            try:
                r = self.get(f"{self.base}/{op}", params=params)
                items, total, code, msg = parse_data_go_kr(r)
            except SourceError as e:
                res.pages_failed += 1
                res.complete = False
                res.errors.append(f"{where}: {e}")
                return "error"
            if code in NODATA_CODES:
                res.pages_read += 1
                return "ok"
            if code not in OK_CODES:
                if code == "07" and page == 1 and (b - a) > timedelta(hours=12) and depth < 4:
                    # 조회기간 초과: 반으로 나눠 다시 조회
                    log.info(f"[{self.id}] {where}: 조회기간 초과(07) → 기간을 나눠 재조회")
                    mid = (a + (b - a) / 2).replace(second=0, microsecond=0)
                    r1 = self._fetch_window(res, key, op, div, a, mid, depth + 1)
                    if r1 == "fatal":
                        return r1
                    return self._fetch_window(res, key, op, div, mid + timedelta(minutes=1), b, depth + 1)
                res.pages_failed += 1
                res.complete = False
                res.errors.append(f"{where}: {describe(code, msg)}")
                return "fatal" if code in FATAL_CODES else "error"
            res.pages_read += 1
            res.fetched += len(items)
            total_pages = max(1, math.ceil(total / rows))
            shown = min(total_pages, max_pages)
            if page == 1 or page == shown or page % 10 == 0:
                log.info(f"     · {self.name.split('(')[0].strip()} {div} {a:%m-%d}~{b:%m-%d}: {page}/{shown}쪽 (누적 {res.fetched}건)")
            if total_pages > max_pages:
                if page == 1:
                    res.errors.append(f"{where}: 전체 {total_pages}쪽 중 {max_pages}쪽까지만 조회(config.json의 max_pages_per_window)")
                res.complete = False
                total_pages = max_pages
            for it in items:
                try:
                    rec = self.to_record(it, div)
                except Exception as e:  # noqa: BLE001
                    log.debug(f"[{self.id}] 항목 변환 실패: {e}")
                    continue
                if rec:
                    res.records.append(rec)
            page += 1
        return "ok"

    def to_record(self, it: dict, div: str) -> NoticeRecord | None:  # pragma: no cover
        raise NotImplementedError


class G2BBid(_G2BBase):
    id = "g2b_bid"
    name = "나라장터 입찰공고(용역·물품)"
    kinds = ["입찰공고"]
    base = BID_BASE
    ops = [("getBidPblancListInfoServc02", "용역"), ("getBidPblancListInfoThng02", "물품")]
    doc_url = "https://www.data.go.kr/data/15129394/openapi.do"
    note = "조회기간 최대 7일 단위로 나눠 조회(26.11.10 공지)."

    def to_record(self, it, div):
        no, ord_ = clean(it.get("bidNtceNo")), clean(it.get("bidNtceOrd"))
        if not no:
            return None
        elig = {}
        if clean(it.get("indstrytyLmtYn")) == "Y":
            elig["업종"] = "업종 제한 있음(면허제한정보 원문 확인)"
            elig["면허"] = "면허·업종 제한 공고(세부 면허는 원문 확인)"
        if clean(it.get("rgnLmtBidLocplcJdgmBssNm")):
            elig["지역"] = f"지역제한 판단기준: {clean(it.get('rgnLmtBidLocplcJdgmBssNm'))}(참가가능지역 원문 확인)"
        if clean(it.get("arsltCmptYn")) == "Y":
            elig["실적"] = "실적경쟁 공고"
        if clean(it.get("cmmnSpldmdMethdNm")):
            elig["공동수급"] = clean(it.get("cmmnSpldmdMethdNm"))
        url = clean(it.get("bidNtceDtlUrl")) or clean(it.get("bidNtceUrl"))
        related = {}
        if clean(it.get("bfSpecRgstNo")):
            related["bfSpecRgstNo"] = clean(it.get("bfSpecRgstNo"))
        if clean(it.get("orderPlanUntyNo")):
            related["orderPlanUntyNo"] = clean(it.get("orderPlanUntyNo"))
        vat = won(it.get("VAT"))
        budget_note = "배정예산·추정가격은 API 원문 값. 추정가격과 부가가치세는 별도 항목으로 제공됨"
        return NoticeRecord(
            source_id=self.id, publisher=clean(it.get("ntceInsttNm")) or G2B_ORG, stage="입찰공고",
            title=clean(it.get("bidNtceNm")) or "(공고명 없음)", url=url, notice_no=no, notice_ord=ord_,
            org=clean(it.get("ntceInsttNm")), demand_org=clean(it.get("dminsttNm")),
            posted_at=iso(parse_kst(clean(it.get("bidNtceDt")) or clean(it.get("rgstDt")))),
            budget_total=won(it.get("asignBdgtAmt")), est_price=won(it.get("presmptPrce")),
            vat_amount=vat, vat_included=("추정가격: VAT 별도(부가세 " + vat + ")") if vat else None,
            budget_note=budget_note,
            deadline_at=iso(parse_kst(clean(it.get("bidClseDt")))),
            eligibility=elig, tasks=" ".join(filter(None, [clean(it.get("pubPrcrmntClsfcNm")), clean(it.get("srvceDivNm")), div])),
            notice_kind=clean(it.get("ntceKindNm")), related_keys=related,
            summary=clean(it.get("pubPrcrmntClsfcNm")), external_id=f"{no}-{ord_}", raw=it,
        )


class G2BPreSpec(_G2BBase):
    id = "g2b_prespec"
    name = "나라장터 사전규격(용역·물품)"
    kinds = ["사전규격"]
    base = SPEC_BASE
    ops = [("getPublicPrcureThngInfoServc", "용역"), ("getPublicPrcureThngInfoThng", "물품")]
    doc_url = "https://www.data.go.kr/data/15129437/openapi.do"
    note = "의견등록마감일시(opninRgstClseDt)를 의견제출 기한으로 별도 관리. 상세화면 URL 필드가 없어 규격문서 URL을 원문 링크로 사용."

    def to_record(self, it, div):
        no = clean(it.get("bfSpecRgstNo"))
        if not no:
            return None
        bl = clean(it.get("bidNtceNoList"))
        related = {"bidNtceNoList": [x.strip() for x in bl.split(",") if x.strip()]} if bl else {}
        return NoticeRecord(
            source_id=self.id, publisher=clean(it.get("orderInsttNm")) or G2B_ORG, stage="사전규격",
            title=clean(it.get("prdctClsfcNoNm")) or "(품명 없음)", url=clean(it.get("specDocFileUrl1")),
            notice_no=no, notice_ord=None, org=clean(it.get("orderInsttNm")), demand_org=clean(it.get("rlDminsttNm")),
            posted_at=iso(parse_kst(clean(it.get("rgstDt")) or clean(it.get("rcptDt")))),
            budget_total=won(it.get("asignBdgtAmt")),
            budget_note="배정예산금액(API 원문). VAT 포함 여부는 규격서 원문 확인",
            opinion_deadline_at=iso(parse_kst(clean(it.get("opninRgstClseDt")))),
            tasks=div, related_keys=related, external_id=no, raw=it,
        )


class G2BOrderPlan(_G2BBase):
    id = "g2b_orderplan"
    name = "나라장터 발주계획(용역·물품)"
    kinds = ["발주계획"]
    base = PLAN_BASE
    ops = [("getOrderPlanSttusListServc", "용역"), ("getOrderPlanSttusListThng", "물품")]
    doc_url = "https://www.data.go.kr/data/15129462/openapi.do"
    note = "게시일시 기준 최대 1개월, 발주년월 최대 1년 범위로 조회. 첫 실행도 최근 7일 게시분만(분량이 매우 많음)."
    open_lookback = False  # 발주계획은 '접수 중' 개념이 없어 첫 실행 30일 소급 조회를 하지 않음

    def windows(self, since, until):
        return list(_chunks(since, until, 28))  # 게시일시 최대 1개월

    def _params_for(self, a, b):
        p = super()._params_for(a, b)
        start = (b - timedelta(days=31)).strftime("%Y%m")
        end = (b + timedelta(days=330)).strftime("%Y%m")
        p.update({"orderBgnYm": start, "orderEndYm": end})
        return p

    def to_record(self, it, div):
        no = clean(it.get("orderPlanUntyNo"))
        title = clean(it.get("bizNm"))
        if not title:
            return None
        y, m = clean(it.get("orderYear")), clean(it.get("orderMnth"))
        bl = clean(it.get("bidNtceNoList"))
        return NoticeRecord(
            source_id=self.id, publisher=clean(it.get("orderInsttNm")) or G2B_ORG, stage="발주계획",
            title=title, url=None, notice_no=no, notice_ord=clean(it.get("orderOrd")),
            org=clean(it.get("orderInsttNm")), demand_org=clean(it.get("totlmngInsttNm")),
            posted_at=iso(parse_kst(clean(it.get("nticeDt")))),
            budget_total=won(it.get("sumOrderAmt")), budget_note="합계발주금액(API 원문). VAT 포함 여부 확인 필요",
            planned_period=(f"{y}년 {m}월" if y and m else None),
            tasks=" ".join(filter(None, [clean(it.get("usgCntnts")), clean(it.get("prdctClsfcNoNm")), clean(it.get("cntrctMthdNm")), div])),
            related_keys={"bidNtceNoList": [x.strip() for x in bl.split(",") if x.strip()]} if bl else {},
            external_id=no, raw=it,
        )

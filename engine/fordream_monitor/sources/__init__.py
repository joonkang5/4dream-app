"""출처 목록과 연동 상태."""
from __future__ import annotations

from dataclasses import dataclass

from .base import ST_KEY, ST_LIVE, ST_PENDING, ST_RESTRICTED, Source
from .bizinfo import BizinfoApi
from .d2b import D2BBid
from .g2b import G2BBid, G2BOrderPlan, G2BPreSpec
from .nipa import NipaBoard

IMPLEMENTED = [NipaBoard, G2BBid, G2BPreSpec, G2BOrderPlan, D2BBid, BizinfoApi]


@dataclass
class CatalogEntry:
    id: str
    name: str
    status: str
    note: str
    url: str = ""


# 수집기가 없는 기관: 검색 성공으로 집계하지 않는다.
CATALOG = [
    CatalogEntry("d2b_plan", "국방전자조달 조달계획(방위사업청 OpenAPI)", ST_PENDING,
                 "공식 API(15158418) 확인. 응답 필드 실검증 후 연동 예정.", "https://www.data.go.kr/data/15158418/openapi.do"),
    CatalogEntry("bizinfo_site", "기업마당 누리집(bizinfo.go.kr)", ST_RESTRICTED,
                 "자체 API는 별도 인증키(crtfcKey) 필요. 개발 환경(해외망)에서 접속 차단되어 미검증. 중기부 OpenAPI(bizinfo_api)로 대체.",
                 "https://www.bizinfo.go.kr"),
    CatalogEntry("iris", "범부처통합연구지원시스템(IRIS)", ST_RESTRICTED,
                 "robots.txt가 모든 수집기를 금지(Disallow: /). 기업마당 경유 공고로 일부 확인.", "https://www.iris.go.kr"),
    CatalogEntry("ntis", "국가과학기술지식정보서비스(NTIS)", ST_RESTRICTED,
                 "robots.txt가 모든 수집기를 금지(Disallow: /). NTIS OpenAPI는 별도 신청·키 필요(미확인).", "https://www.ntis.go.kr"),
    CatalogEntry("nia", "한국지능정보사회진흥원(NIA)", ST_PENDING, "공개 게시판 구조 확인 전.", "https://www.nia.or.kr"),
    CatalogEntry("keit", "한국산업기술기획평가원(KEIT)", ST_PENDING, "공식 공개 API·게시판 확인 전. 기업마당 경유 공고로 일부 확인.", "https://www.keit.re.kr"),
    CatalogEntry("ketep", "한국에너지기술평가원(KETEP)", ST_RESTRICTED,
                 "robots.txt가 /board, /businessAcment 수집 금지. 기업마당 경유 공고로 일부 확인.", "https://www.ketep.re.kr"),
    CatalogEntry("kotsa", "한국교통안전공단", ST_PENDING, "입찰은 나라장터 OpenAPI로 수집. 자체 게시판 미연동.", ""),
    CatalogEntry("keco", "한국환경공단", ST_PENDING, "입찰은 나라장터 OpenAPI로 수집. 자체 게시판 미연동.", ""),
    CatalogEntry("keiti", "한국환경산업기술원", ST_PENDING, "입찰은 나라장터 OpenAPI로, 지원사업은 기업마당 OpenAPI로 일부 수집. 자체 게시판 미연동.", ""),
    CatalogEntry("kicox", "한국산업단지공단", ST_PENDING, "입찰은 나라장터 OpenAPI로, 지원사업은 기업마당 OpenAPI로 일부 수집. 자체 게시판 미연동.", ""),
    CatalogEntry("ministries", "관련 부처·지자체·테크노파크", ST_PENDING,
                 "개별 누리집 미연동. 입찰은 나라장터, 지원사업은 기업마당 OpenAPI가 모아 제공하는 범위만 수집.", ""),
]


def all_sources(cfg, session=None, only: list[str] | None = None) -> list[Source]:
    enabled = only or cfg.get("enabled_sources") or []
    out = []
    for cls in IMPLEMENTED:
        if enabled and cls.id not in enabled:
            continue
        out.append(cls(cfg, session))
    return out

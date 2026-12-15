"""분야 분류(키워드 기반)와 관심사업 판정."""
from __future__ import annotations

import re

FIELDS: dict[str, list[str]] = {
    "드론": ["드론", "무인비행", "무인항공", "무인기", "UAV", "UAM", "도심항공", "비행체", "항공촬영"],
    "사용후 배터리": ["사용후 배터리", "사용후배터리", "폐배터리", "재사용 배터리", "재사용배터리", "배터리 재활용",
                  "이차전지 재활용", "배터리 순환", "배터리 전주기", "BaaS", "재제조 배터리"],
    "ESS·에너지": ["ESS", "에너지저장", "에너지 저장", "VPP", "가상발전소", "분산에너지", "분산전원", "분산전력",
                 "마이크로그리드", "재생에너지", "신재생", "태양광", "풍력", "전력중개", "수요반응", "스마트그리드",
                 "전력망", "에너지관리", "EMS", "수소", "충전인프라", "충전기"],
    "AI 데이터·모델": ["인공지능", "AI", "학습데이터", "학습용 데이터", "학습용데이터", "데이터 구축", "데이터구축",
                   "빅데이터", "데이터댐", "초거대", "LLM", "생성형", "머신러닝", "딥러닝", "데이터 가공", "라벨링"],
    "환경·탄소중립": ["탄소중립", "온실가스", "탄소", "기후", "환경", "대기질", "수질", "폐기물", "순환경제", "ESG",
                  "전기차", "친환경", "자원순환"],
    "재난·안전": ["재난", "재해", "안전", "산불", "홍수", "침수", "지진", "방재", "관제", "CCTV", "영상관제",
              "소방", "위기관리", "모니터링 시스템"],
    "정보시스템": ["정보시스템", "시스템 구축", "시스템구축", "시스템 고도화", "시스템 유지", "시스템 운영",
              "플랫폼 구축", "플랫폼구축", "플랫폼 고도화", "ISP", "ISMP", "전산", "홈페이지", "클라우드", "SW",
              "소프트웨어", "정보화", "통합관리시스템", "DB 구축", "데이터베이스", "솔루션", "디지털트윈",
              "디지털 트윈", "IoT", "사물인터넷"],
}

# 범위가 넓은 분야는 IT·기술 단서가 함께 있을 때만 인정(예: '환경' 개선공사, '안전'관리 용역 제외)
WEAK_FIELDS = {"환경·탄소중립", "재난·안전"}
IT_ANCHOR = re.compile(
    r"시스템|플랫폼|소프트웨어|(?<![A-Za-z])(?:SW|AI|IoT|ICT|DB|R&D|GIS)(?![A-Za-z])|정보화|전산|데이터|인공지능|"
    r"클라우드|홈페이지|모바일|앱 개발|디지털|스마트|사물인터넷|솔루션|관제|모니터링|센서|드론|기술개발|연구개발|실증|"
    r"통합관리|정보시스템|빅데이터"
)
# 제목에 이런 말이 있으면(IT 단서가 제목에 없을 때) 공사·시설·일반용역으로 보고 제외
EXCLUDE_TITLE = re.compile(
    r"공사|감리|설계용역|실시설계|기본설계|건축|토목|청소|경비|급식|방과후|식자재|조경|준설|도색|방역|소독|세탁|"
    r"교복|피복|인쇄|수선|철거|정화조|승강기|냉난방|보일러|시설물|제초|벌목|숲가꾸기|예초|관로|하수|상수도|"
    r"차량|버스|주차|임차|급수|도로|포장|측량|용지|매입|폐기물 처리|폐기물처리|수거|운반|위탁운영|돌봄|"
    r"강사|교육프로그램|체험|행사|축제|공연|홍보물|기념품|사무용품|가구|비품|피복|식품|의약품|진단키트"
)

# 별도 관심사업: '전기차 전주기 통합환경정보 시스템 구축' 및 후속 발주
WATCH_PATTERNS = [
    re.compile(r"전기\s*차.*전\s*주기.*통합\s*환경\s*정보"),
    re.compile(r"전\s*주기\s*통합\s*환경\s*정보\s*시스템"),
]


def _compile(word: str) -> re.Pattern:
    if re.fullmatch(r"[A-Za-z]+", word):
        # 영문 약어는 다른 영단어 안에 섞인 경우를 제외(예: MAIN 안의 AI)
        return re.compile(rf"(?<![A-Za-z]){re.escape(word)}(?![A-Za-z])")
    return re.compile(re.escape(word))


_COMPILED = {f: [(w, _compile(w)) for w in ws] for f, ws in FIELDS.items()}


def classify(text: str) -> dict[str, list[str]]:
    """분야 -> 일치 키워드 목록."""
    out: dict[str, list[str]] = {}
    for f, pats in _COMPILED.items():
        hits = [w for w, p in pats if p.search(text or "")]
        if hits:
            out[f] = hits
    return out


def relevance(text: str, title: str | None = None) -> tuple[bool, dict[str, list[str]]]:
    """우리 분야 공고인지 판단. (관련 여부, 분야 -> 키워드)"""
    text = text or ""
    title = title if title is not None else text
    if is_watch(text):
        return True, classify(text)
    hits = classify(text)
    anchor_title = bool(IT_ANCHOR.search(title))
    if EXCLUDE_TITLE.search(title) and not anchor_title:
        return False, {}
    if not IT_ANCHOR.search(text):
        hits = {f: w for f, w in hits.items() if f not in WEAK_FIELDS}
    return bool(hits), hits


def is_watch(text: str) -> bool:
    return any(p.search(text or "") for p in WATCH_PATTERNS)

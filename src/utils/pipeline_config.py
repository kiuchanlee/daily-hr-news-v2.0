# src/utils/pipeline_config.py
# GAS config.gs를 Python으로 이식한 공용 설정.
# 비밀값(시트ID, 수신자 등)은 환경변수로 주입 — GitHub Secrets에서 채워짐.

import os
import re
from datetime import datetime, timezone, timedelta

# 한국시간(KST, UTC+9 고정 — 서머타임 없음). GitHub Actions 러너가 UTC라서 datetime.now()를
# 그대로 쓰면 "업데이트 시각"은 물론 발송이력/제외후보/퓨샷의 날짜 스탬프까지 전부 어긋난다
# (운영 시간대 15~18시 KST에는 우연히 같은 날짜라 티가 안 났지만, 밤 실행 시 하루 밀림).
KST = timezone(timedelta(hours=9))


def now_kst() -> datetime:
    """한국시간 기준 현재 시각 (naive datetime — 기존 코드가 naive 연산을 하므로 tzinfo 제거)."""
    return datetime.now(KST).replace(tzinfo=None)

SHEET_ID = os.getenv("SHEET_ID", "")
SHEET_RAW = os.getenv("SHEET_RAW", "API수집결과")   # GPT 추천 상위 MAX_SELECTED건만 (구 이름: 네이버API(첨부파일용))
SHEET_EXCLUDED = os.getenv("SHEET_EXCLUDED", "제외후보")       # GPT가 추천하지 않은(또는 캡 초과로 제외된) 후보 로그 전용
SHEET_MARKET = os.getenv("SHEET_MARKET", "금융시장")           # 당일 시세 스냅샷 (타일용)
SHEET_CHART = os.getenv("SHEET_CHART", "차트")                 # (더 이상 차트에 안 쓰임 — chart_utils.py가
                                                                #  이제 yfinance로 직접 조회. GAS 등 다른
                                                                #  용도로 참조할 경우를 위해 상수는 남겨둠)
SHEET_HISTORY = os.getenv("SHEET_HISTORY", "발송이력")        # 매일 승인분 아카이브 (신규 탭)

RAW_HEADER_ROW = 3  # 기존 시트 레이아웃과 동일 (헤더가 3행에 있음)

# '제외후보' 탭 스키마 — Job1(step2)과 Job2(feedback_archiver)가 같은 탭에 서로 다른
# 출처로 기록하므로 스키마를 여기 한 곳에서 공유한다.
# '구분'은 맨 뒤 — 중간에 넣으면 시트에 이미 쌓인 과거 행이 헤더와 어긋난다.
EXCLUDED_HEADER = ["날짜", "헤드라인", "매체명", "URL", "선정이유", "GPT추천여부", "확신도", "구분"]
EXCLUDED_KIND_COL = 7           # '구분' 컬럼 인덱스 (replace_only_where용)
EXCLUDED_KIND_GPT = "GPT미추천"   # Job1: GPT가 애초에 추천 안 했거나 캡 초과로 빠진 것
EXCLUDED_KIND_USER = "사용자제외"  # Job2: GPT는 추천했지만 사람이 승인 단계에서 뺀 것

# '키워드성과' 탭 스키마 — Job1(step2)이 후보수/GPT추천수를, Job2(step3_send)가 최종승인수를 채운다.
KEYWORD_PERF_SHEET = "키워드성과"
KEYWORD_PERF_HEADER = ["날짜", "키워드", "후보수", "GPT추천수", "최종승인수"]

# '수신자' 탭 — 승인 웹앱에서 수신자를 확인/추가/체크할 수 있게 하려고 시트로 옮긴 목록.
# (EMAIL_RECIPIENTS는 GitHub Secret이라 웹앱에서 수정할 수 없어서 필요했음)
# 이 탭이 없거나 체크된 사람이 없으면 기존 EMAIL_RECIPIENTS로 폴백한다.
# 알림메일(승인 담당자)과 뉴스레터(실제 구독자)는 받아야 할 사람이 달라서 컬럼을 분리했다.
# 구버전 2컬럼("이메일","사용여부") 시트는 V인 사람을 양쪽 다 수신으로 간주해 호환한다.
SHEET_RECIPIENTS = os.getenv("SHEET_RECIPIENTS", "수신자")
RECIPIENTS_HEADER = ["이메일", "알림메일", "뉴스레터"]
RECIPIENT_KIND_NOTIFY = "notify"        # 후보 준비완료 알림 (승인 페이지 링크 포함)
RECIPIENT_KIND_NEWSLETTER = "newsletter"  # 최종 완성본 뉴스레터


def clean_cell(v) -> str:
    """시트에서 읽은 셀 값을 안전하게 문자열로 변환 (앞뒤 공백 제거).

    ⚠️ `str(v or "")`를 쓰면 안 되는 이유: 빈 셀은 NaN으로 읽히는데 **NaN은 truthy라서
    `or ""`를 그냥 통과**하고 `str(NaN)`이 문자열 `"nan"`이 된다. 실제로 이 때문에
    제외사유를 입력하지 않은 기사가 user_provided=True에 사유 "nan"으로 퓨샷에 쌓이고,
    발송이력·제외후보 같은 영구 기록에도 "nan"이 저장되고 있었다 (2026-08-14 발견).
    """
    if v is None:
        return ""
    try:
        import pandas as _pd
        if _pd.isna(v):
            return ""
    except (TypeError, ValueError):
        pass  # 배열 등 isna가 스칼라 판정을 못 하는 경우는 아래에서 문자열로 처리
    except ImportError:
        pass
    return str(v).strip()

# 테스트 모드 (collect/send.yml의 test_mode 체크박스가 TEST_MODE=true를 주입):
# - step0: KEYWORD_LIMIT과 함께 키워드 10개만 수집
# - 전 단계: SHEET_RAW가 "API수집결과_TEST" 탭으로 오버라이드되어 운영 스테이징 무손상
# - step3: 중복발송 가드 무시, 발송이력/퓨샷/선별품질로그 갱신 스킵(운영 데이터 오염 방지),
#          메일 제목 [TEST], 수신자는 EMAIL_RECIPIENTS 첫 번째 주소만
TEST_MODE = os.getenv("TEST_MODE", "").lower() == "true"

EMAIL_RECIPIENTS = os.getenv("EMAIL_RECIPIENTS", "")  # 쉼표로 구분된 문자열
EMAIL_WIDTH = 640

# 요약/인트로 문단 생성에 쓰는 모델. GAS에서 이미 쓰고 있던 값과 동일하게 유지.
SUMMARY_GPT_MODEL = os.getenv("SUMMARY_GPT_MODEL", "gpt-5.4-mini")

# 기사 선별(gpt_utils._select_batch)에 쓰는 모델. 하루 전체 후보(~200~400건)를 60건씩 배치로
# 나눠 처리하다 보니 요약보다 호출 비용이 훨씬 큰 지점 — 분류형 태스크라 퓨샷 예시가 이미
# 풍부하므로 gpt-4o-mini로 낮춰도 품질이 유지되는지 A/B 테스트해볼 것을 제안.
# (기본값은 그대로 gpt-4o — 실제 교체는 이 환경변수로 사용자가 직접 켜고 품질을 비교해보고 결정)
SELECTION_GPT_MODEL = os.getenv("SELECTION_GPT_MODEL") or "gpt-4o"  # 빈 문자열도 기본값 처리 (Actions vars 미설정 대비)

# JOB1 결과물을 Sheet/메일/웹앱에 노출하는 최대 건수. GPT가 이보다 많이 선택하면 매체 신뢰도
# 점수(gpt_utils.MEDIA_PRIORITY_MAP) 기준 상위 건만 남기고 나머지는 SHEET_EXCLUDED로 로그된다.
# (트레이드오프: GPT가 원래 추천하지 않은 기사를 웹앱에서 되살리는 기능은 이 변경으로 사라짐 —
#  SHEET_EXCLUDED 탭에서 수동으로만 확인 가능.)
MAX_SELECTED = int(os.getenv("MAX_SELECTED", "50"))

# 차트 데이터는 "금융시장"(당일 스냅샷)이 아니라 별도의 "차트" 시트에 있음 — 삼성화재/환율/
# KOSPI/S&P500 각각 (Date, Close) 2열씩 A~H열에 나열된 구조 (chart_utils.MARKET_HISTORY_RANGES 참고).
ENABLE_CHARTS = True
CHART_NAMES = ["삼성화재 주가", "원/달러 환율", "KOSPI", "S&P500"]

COLORS = {
    "primary": "#2F5597",
    "primaryLight": "#EAEFF7",
    "primaryLighter": "#DCE4F2",
    "textDark": "#0A1F44",
    "textBody": "#4B5768",
    "textMuted": "#9AA3B5",
    "border": "#DCE1EC",
    "up": "#D93025",
    "down": "#2F6FED",
    "upTint": "#FBEAE9",
    "downTint": "#EAF1FE",
    "font": "'Malgun Gothic','Apple SD Gothic Neo',sans-serif",
}

# 뉴스 정렬 카테고리 - 판별은 배열 순서대로 첫 매칭 사용, 정렬은 order 값 기준
# (GAS와 동일한 규칙: 삼성 관련 금융사 기사가 "금융권"이 아니라 "삼성"으로 분류되도록
#  삼성을 금융권보다 먼저 체크)
NEWS_CATEGORIES = [
    (re.compile(r"국회|정부|여야|대통령|국무회의|총리|정책|법안|고용노동부|금융위원회|금융감독원|공정거래위원회|국세청|입법"), 0),
    (re.compile(r"삼성"), 2),
    (re.compile(r"은행|보험|카드사|캐피탈|증권|금융지주|저축은행|핀테크|금융권|금융사"), 1),
    (re.compile(r"현대차|현대그룹|SK|LG|한화|롯데|포스코|GS|신세계|CJ|두산|효성|대기업|재계"), 3),
]
NEWS_CATEGORY_FALLBACK_ORDER = 4


def categorize_article(headline: str, reason: str) -> int:
    """헤드라인+선정이유 텍스트로 카테고리를 판별 (CONFIG.NEWS_CATEGORIES 순서대로 첫 매칭)."""
    text = f"{headline or ''} {reason or ''}"
    for pattern, order in NEWS_CATEGORIES:
        if pattern.search(text):
            return order
    return NEWS_CATEGORY_FALLBACK_ORDER

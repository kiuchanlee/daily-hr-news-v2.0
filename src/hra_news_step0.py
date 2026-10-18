# src/hra_news_step0.py

import urllib.request
import urllib.parse
import json
import pandas as pd
from datetime import datetime, timedelta
import html
import os
import sys

from utils.logger import log_info, log_error
from utils.file_manager import get_today_folder, get_today_filename
from utils.pipeline_config import now_kst

# 동시 수집 개수. 네이버 뉴스 API 허용량(초당 10회)의 절반 이하가 되도록 보수적으로 설정.
COLLECT_WORKERS = int(os.getenv("COLLECT_WORKERS") or "8")

# 키워드 자동 휴면: 최근 N일간 키워드성과 로그에 M일 이상 등장했는데 GPT추천이 한 건도
# 없으면 그날 수집에서 제외 (API 호출·중복·GPT 비용 절감). 로그는 계속 남으므로 나중에
# 키워드가 다시 유효해졌는지 월간 리뷰(keyword_review)에서 재평가할 수 있다.
DORMANT_LOOKBACK_DAYS = 30
DORMANT_MIN_APPEARANCES = 5


def search_naver_news_single(query, client_id, client_secret, start_date, display=300):
    """개별 쿼리에 대한 검색 수행 (병렬 실행에서도 안전 — 공유 상태 없음)"""
    import time as _time
    results = []
    for start_index in range(1, min(display, 1000) + 1, 100):
        encText = urllib.parse.quote(query)
        url = f"https://openapi.naver.com/v1/search/news?query={encText}&display=100&start={start_index}&sort=date"

        request = urllib.request.Request(url)
        request.add_header("X-Naver-Client-Id", client_id)
        request.add_header("X-Naver-Client-Secret", client_secret)

        news_data = None
        for attempt in (1, 2):  # 병렬 수집 중 순간적으로 몰릴 때(429) 대비 짧은 재시도
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    if response.getcode() != 200:
                        break
                    news_data = json.loads(response.read().decode('utf-8'))
                break
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt == 1:
                    _time.sleep(1.5)
                    continue
                log_error(f"⚠️ '{query}' 요청 실패: {e}")
                return results
            except Exception as e:
                log_error(f"⚠️ '{query}' 요청 실패: {e}")
                return results
        if news_data is None:
            continue

        items = news_data.get('items', [])
        if not items: break

        for item in items:
            # 타임존 제거 후 날짜 비교
            pub_date = datetime.strptime(item['pubDate'], "%a, %d %b %Y %H:%M:%S %z").replace(tzinfo=None)
            if pub_date.date() < start_date: continue

            # 도메인 추출 최적화
            link = item.get('originallink', item['link'])
            try:
                press_domain = urllib.parse.urlparse(link).netloc
            except:
                press_domain = link.split('/')[2] if '//' in link else ''

            results.append({
                "검색어": query,
                "제목": html.unescape(item['title'].replace('<b>', '').replace('</b>', '')),
                "URL": item['link'],
                "네이버요약": html.unescape(item['description'].replace('<b>', '').replace('</b>', '')),
                "날짜": pub_date.strftime("%Y-%m-%d"),
                "매체명": press_domain  # Step 1 매핑용 도메인 저장
            })
    return results

def _load_keywords_from_sheet(fallback: list):
    """Sheet '키워드' 탭에서 키워드 목록을 읽는다 (A열=키워드, B열=사용여부 — 'N'이면 제외).
    코드 수정 없이 시트에서 키워드를 관리하기 위한 것. 탭이 없거나 비어있거나 접근 실패면
    하드코딩 목록으로 폴백 (기존 동작 유지)."""
    try:
        from utils.pipeline_config import SHEET_ID
        from utils.google_sheet_utils import get_all_values
        if not SHEET_ID:
            return fallback, "SHEET_ID 없음 → 코드 내 키워드 사용"
        values = get_all_values(SHEET_ID, "키워드")
        kws = []
        for row in values:
            if not row or not str(row[0]).strip():
                continue
            kw = str(row[0]).strip()
            if kw == "키워드":  # 헤더 행
                continue
            use = str(row[1]).strip().upper() if len(row) > 1 else ""
            if use == "N":
                continue
            kws.append(kw)
        if kws:
            return kws, None
        return fallback, "'키워드' 탭이 비어있음 → 코드 내 키워드 사용"
    except Exception as e:
        return fallback, f"'키워드' 탭 조회 실패({type(e).__name__}) → 코드 내 키워드 사용"


def _load_dormant_keywords() -> set:
    """'키워드성과' 로그에서 최근 DORMANT_LOOKBACK_DAYS일간 DORMANT_MIN_APPEARANCES일 이상
    돌았는데 GPT추천이 0건인 키워드를 골라낸다 (오늘 수집에서 건너뛸 휴면 대상).
    로그가 없거나 조회 실패면 빈 set (아무도 휴면 안 됨 — 안전한 기본값)."""
    try:
        from utils.pipeline_config import SHEET_ID
        from utils.google_sheet_utils import get_all_values
        from datetime import datetime as _dt
        values = get_all_values(SHEET_ID, "키워드성과")
    except Exception:
        return set()

    cutoff = now_kst() - timedelta(days=DORMANT_LOOKBACK_DAYS)
    appearances, gpt_sum = {}, {}
    for row in values:
        if not row or len(row) < 4 or row[0] == "날짜":
            continue
        try:
            d = datetime.strptime(str(row[0]).strip()[:10], "%Y-%m-%d")
            gpt_count = int(str(row[3]).strip() or "0")
        except Exception:
            continue
        if d < cutoff:
            continue
        kw = str(row[1]).strip()
        appearances[kw] = appearances.get(kw, 0) + 1
        gpt_sum[kw] = gpt_sum.get(kw, 0) + gpt_count

    return {kw for kw, n in appearances.items()
            if n >= DORMANT_MIN_APPEARANCES and gpt_sum.get(kw, 0) == 0}


def main():
    client_id = os.getenv("NAVER_CLIENT_ID")
    client_secret = os.getenv("NAVER_CLIENT_SECRET")
    
    # 설정 값
    queries = [
              
                  # 🏢 인사 전략 (HR Strategy)
    # ▪ 조직 구조 및 인사 제도
    "조직개편", "인사제도", "직무중심 인사", "직무급제", "성과급제", "호봉제", "직급체계", "CVC",
        
    # ▪ 채용 및 인재 확보
    "채용공고", "신입공채", "컬처핏", "컬쳐핏", "신입채용", "경력채용",
    "채용시장", "블라인드채용", "채용공정성", "고용시장", "경력단절", "채용면접",
    "공채 폐지", "상시채용", "인재 확보", "리크루팅", "채용 전략", "수시채용", 
    "글로벌 인재", "인재수혈", "서치펌",

    # ▪ 인사평가 및 보상
    "인사평가", "성과평가", "역량평가", "보상체계", "연봉제", "성과급", "인센티브",
    "임금인상", "임금협상", "기본급", "연차수당", "통상임금", "임금피크",
    "임금체계", "시급제", "최저임금", "고정급", "성과연봉", "퇴직금", "성과보수체계",
    "평균연봉", "근속", "포괄임금", "실업급여", "연금개혁", "스톡옵션", "RSU", 
    "임금분포제", "퇴직금누진제", "평균 급여", "연봉킹", "평균임금", "퇴직금 청구소송", 

    # 💼 인재 개발 (Talent Development)
    # ▪ 교육 및 리스킬링
    "사내 교육", "리스킬링", "업스킬링", "교육훈련", "HRD", "사내대학", "잡포스팅", "사내 양성", "인적 자본",

    # ▪ 경력 개발 및 승진
    "커리어패스", "경력개발", "직무순환", "승진제도", "리더십 프로그램",
    "후계자 양성", "전직", "조기 퇴사", "조용한 퇴사", "베이비붐 퇴직",
    "차세대 리더", "핵심인재", "탤런트 매니지먼트", "멘토링 프로그램",
    "역량모델링", "학습조직", "인재 리텐션", "이직률 관리",

    # 🧑‍💻 근무 환경 및 조직 문화 (Workplace & Culture)
    # ▪ 근무제도 및 유연근무
    "52시간", "유연근로", "재택근무", "유연근무제", "직장 내 어린이집",
    "선택근로제", "근로시간 단축", "주4일제", "4.5일제", "4.9일제", "단축근로", "근무시간", "육아휴직",
    "휴직제도", "출산휴가", "근속휴가", "사내복지", "근무기강", "직원 기강", "임직원 군기", 
    "비상 경영", "대기업 사업 축소", "대기업 투자 축소 철회",
    "주 6일 출근", "사장단 회의", "조직고령화", "고용재설계", 
    "대기업 세대 역전", "기업 인력 구조", "연차 사용", "휴가 일수", "연차 수당",
    "조기 퇴근", "보상 체계", "보상 방식",
    

    # ▪ 조직문화 및 다양성
    "조직문화", "워라밸", "DEI", "사내 커뮤니케이션", "조직문화 혁신", "컬쳐덱", "컬쳐 에반젤리스트",

    # 🧘 웰빙 및 조직건강 (Wellbeing)
    "직원 웰빙", "정신건강 지원", "번아웃", "EAP 프로그램", "사내심리상담", "웰니스 프로그램",

    # 🌍 글로벌 HR 트렌드
    "글로벌 HR 트렌드", "하이브리드 근무", "원격근무 정책", "긱 이코노미", "Z세대 인재관리", "MZ세대 조직문화",

    # ⚖️ 정책 및 노동법 (HR Policy & Labor Law)
    # ▪ 정부 정책 및 제도 변화
    "인사 정책", "고용 정책", "노동시장", "인사 행정", "인재 정책", "법인세", "생산적 금융", 
    "상법 개정", "리쇼어링", "배임죄", "횡령죄", "횡재세", "교육세", "상생 금융",
    "주주 충실 의무", "임원 겸직 보수",

    # ▪ 노동법 및 규제
    "근로기준법", "노동법", "노동시간", "중대재해법", "노란봉투법", "책무구조도", "지배구조", "로펌 노동",
    "직장 내 괴롭힘", "고용 안정성", "산업재해", "노조협약", "임단협", "단체교섭", "단체협약",
    "근로환경", "근로계약", "정년연장", "파업", "실업자", "노조활동", "재고용", "노동조합법", "단체교섭권",
    "노사", "노사갈등", "구조조정", "희망퇴직", "인원감축",
    "사업 재편", "사업 개편", "프라임 오피스", "중대재해사고", "노동 정책", "삼성 노조", "삼성그룹 초기업 노동조합", "대기업 노조", "과반노조",
    "삼성화재 노조", "삼성화재 서비스 노조", "삼성화재 애니카손해사정 노조", "삼성화재 금융서비스 노조",

    # 📊 HR 테크 및 데이터 (HR Tech & Analytics)
    # ▪ HR 테크 도입 사례
    "HR Tech", "HR 자동화", "인사관리 시스템", "HRIS", "정보보호", "CISO",

    # ▪ 데이터 기반 인사
    "인사 데이터", "HR Analytics", "People Analytics", "데이터 기반 평가",
    "AI 기반 채용", "AI 채용 도입", "채용 AI 활용", "AI 면접",
    "업무 혁신", "업무 개선", "프로세스 혁신", "대기업 혁신", "대기업 AI 도입", "대기업 업무 혁신",
    "생성형 AI HR", "AI HR 솔루션", "HR 챗봇", "HR 플랫폼", "클라우드 HR", "HR SaaS",
    "인재 분석 플랫폼", "HR 대시보드", "디지털 인사혁신",

    # 🏢 그룹/기업별 인사 키워드 (대기업 관련)
    "삼성 인사", "삼성 임원진", "삼성 조직", "삼성 경영진", "삼성 조직개편", "삼성 영입",
    "삼성 출신", "삼성 발령", "삼성 사외이사", "삼성 M&A", "삼성 사업지원 T/F", "삼성 리더십",
    "삼성 인사제도 개편", "삼성 성과주의", "삼성 직무급제 도입", "삼성 HR 혁신", "삼성 인사혁신",

    # ▪ 대기업 인사제도 개편
    "대기업 인사제도 개편", "대기업 인사혁신", "대기업 성과주의 전환", "대기업 직무급 전환",
    "4대그룹 인사제도", "재계 인사제도 개편", "재계 인사혁신", "그룹 인사제도 개편",
    "현대차 인사제도", "SK 인사제도", "LG 인사제도",

    "현대해상 인사","현대해상 임원진", "현대해상 조직", "현대해상 경영진", 
    "현대해상 조직개편", "현대해상 영입", "현대해상 출신", "현대해상 사외이사",
    "DB손보 인사", "DB손보 임원진", "DB손보 조직", "DB손보 경영진", 
    "DB손보 조직개편", "DB손보 영입", "DB손보 출신", "DB손보 사외이사",
    "KB손보 인사", "KB손보 임원진", "KB손보 조직", "KB손보 경영진", 
    "KB손보 조직개편", "KB손보 영입", "KB손보 출신", "KB손보 사외이사",
    "메리츠 인사", "메리츠 임원진", "메리츠 조직", "메리츠 경영진", 
    "메리츠 조직개편", "메리츠 영입", "메리츠 출신", "메리츠 사외이사", 
    "코리안리 인사", "코리안리 임원진", "코리안리 조직", "코리안리 경영진", 
    "코리안리 조직개편", "코리안리 영입", "코리안리 출신", "코리안리 사외이사", 
 
    "그룹 총수", "은행 연합회", "여신 금융 협회", "4대 그룹", "금융 그룹", "금융 지주",
    "금융위 인사", "금감원 인사", "재경부 인사", "금감원 조직개편", "금감원 TF", "금융위 TF",
    "인지수사권", "특사경", 
    "금융권 조직", "보험사 조직", "손보 영입", "금융권 영입", 
    "보험업계 영입", "보험업계 신설", "인사 담당 임원", "HR 담당 임원",      
    "GA 영입", "GA 조직개편", "GA 인센티브", "GA 수수료", 
    "설계사 수수료", "설계사 인센티브", "설계사 영입", "설계사 빼가기", 

    "손보사 조직 개편", "생보사 조직 개편", "보험사 사외이사", 
    "손보사 생보사 사외이사", "손보 전략적 제휴", "생보 전략적 제휴",
    "재보험 인사", "재보험 임원진", "재보험 조직", "재보험 경영진", 
    "재보험 조직개편", "재보험 영입", "재보험 출신", "재보험 사외이사",
    "손보 노조", "생보 노조", "카드 노조", "은행 노조", "증권 노조", "금융 노조", 

    # 🏢 지분투자/인수
    "삼성화재 인수", "삼성화재 M&A", "삼성화재 지분투자", "삼성화재 해외법인",
    "현대해상 인수", "현대해상 M&A", "현대해상 지분투자", "현대해상 해외법인", 
    "DB손보 인수", "DB손보 M&A", "DB손보 지분투자", "DB손보 해외법인", 
    "KB손보 인수", "KB손보 M&A", "KB손보 지분투자", "KB손보 해외법인",
    "메리츠 인수", "메리츠 M&A", "메리츠 지분투자", "메리츠 해외법인",
    "삼성생명 인수", "삼성생명 M&A", "삼성생명 지분투자", "삼성생명 해외법인",
    "한화생명 인수", "한화생명 M&A", "한화생명 지분투자", "한화생명 해외법인",
    "교보생명 인수", "교보생명 M&A", "교보생명 지분투자", "교보생명 해외법인",
    "예별손보", "예별손보 인수",

    "손보사 인수", "생보사 인수", "손보사 지분투자", "손보사 해외진출",
    "생보사 지분투자", "손보사 M&A", "생보사 M&A", "생보사 해외진출",
    "재보험사", "재보험사 인수", "재보험사 지분투자", "재보험사 해외진출", "재보험사 M&A",
    "금융업 진출", "금융사 인수", "금융사 M&A", "금융회사 인수", "금융회사 M&A",

    # 🏢 해외법인
    "은행 해외법인", "은행 해외지점", "은행 해외매출", 
    "금융지주 해외법인", "금융지주 해외지점", "금융지주 해외매출",
    "손보사 해외법인", "손보사 해외지점", "손보사 해외매출", 
    "생보사 해외법인", "생보사 해외지점", "생보사 해외매출"
              
              
              
             ] # (기존 쿼리 리스트 유지)
    filter_domains = [

            "www.chosun.com", "www.joins.com", "www.donga.com", "www.khan.co.kr", "www.hani.co.kr",
            "www.hankyung.com", "www.mk.co.kr", "www.hankookilbo.com", "biz.chosun.com",
            "view.asiae.co.kr", "www.edaily.co.kr", "news.heraldcorp.com", "www.fnnews.com",
            "www.mt.co.kr", "magazine.mk.co.kr", "www.sisain.co.kr", "weekly.chosun.com", "www.insnews.co.kr", "www.insjournal.co.kr", "www.insweek.co.kr"
        
    ] # (기존 도메인 리스트 유지)
    
    output_dir = get_today_folder()
    os.makedirs(output_dir, exist_ok=True)
    output_file = os.path.join(output_dir, get_today_filename("step0_raw.csv"))

    # 시작 날짜 기준 (타임존 naive)
    # 월~목은 어제+오늘(2일치)이면 충분하지만, 금/토/일은 발송이 없는 주말이 껴 있어
    # 다음 발송(월요일자) 준비 시 금요일 기사가 통째로 빠지는 문제가 있었다 (2026-09-04).
    # 그래서 금/토/일에는 그제+어제+오늘(3일치)까지 참고하도록 넓힌다. 이미 보낸 기사가
    # 다시 섞여 들어올 위험은 selection_validator의 "최근 3일 발송이력" novelty 검증이
    # 걸러주므로, 창을 넓히는 것만으로 안전하게 해결된다.
    _weekday = now_kst().weekday()  # 월=0 ... 금=4, 토=5, 일=6
    LOOKBACK_DAYS_DEFAULT = 1
    LOOKBACK_DAYS_WEEKEND = 2
    lookback_days = LOOKBACK_DAYS_WEEKEND if _weekday in (4, 5, 6) else LOOKBACK_DAYS_DEFAULT
    start_date = (now_kst() - timedelta(days=lookback_days)).date()

    # ── 키워드 소스: Sheet '키워드' 탭 우선, 실패 시 코드 내 목록 폴백 ──
    queries, kw_note = _load_keywords_from_sheet(queries)
    if kw_note:
        log_info(f"ℹ️ {kw_note}")
    else:
        log_info(f"📋 키워드 {len(queries)}개를 Sheet '키워드' 탭에서 로드")

    # ── 자동 휴면: 최근 30일간 GPT추천 0건인 키워드는 오늘 수집에서 제외 ──
    # (테스트 모드에서는 판단 왜곡을 피하려고 적용 안 함)
    if os.getenv("TEST_MODE", "").lower() != "true":
        dormant = _load_dormant_keywords()
        if dormant:
            before = len(queries)
            queries = [q for q in queries if q not in dormant]
            log_info(f"😴 휴면 키워드 {before - len(queries)}개 제외 "
                     f"(최근 {DORMANT_LOOKBACK_DAYS}일 GPT추천 0건: {', '.join(sorted(dormant)[:10])}"
                     f"{' 외' if len(dormant) > 10 else ''})")

    # 테스트 모드: KEYWORD_LIMIT env가 있으면 키워드 목록 앞 N개만 사용
    # (collect.yml의 test_mode 체크박스가 KEYWORD_LIMIT=10을 주입 — 전체 파이프라인을
    #  몇 분 안에 돌려보기 위한 용도. 운영 실행에는 이 env가 없어 전체 키워드 사용)
    keyword_limit = os.getenv("KEYWORD_LIMIT", "")
    if keyword_limit.isdigit() and int(keyword_limit) > 0:
        queries = queries[:int(keyword_limit)]
        log_info(f"🧪 테스트 모드: 키워드 {len(queries)}개만 사용 (KEYWORD_LIMIT={keyword_limit})")

    log_info(f"🚀 총 {len(queries)}개 키워드 수집 시작 (동시 {COLLECT_WORKERS}개 병렬)")

    # 기존 파일이 있다면 삭제 (새로운 세션 시작)
    if os.path.exists(output_file):
        os.remove(output_file)

    # 병렬 수집 (2026-08-14): 각 키워드는 기존과 완전히 동일한 독립 요청 — 검색 결과는
    # 순차 실행과 바이트 단위로 같고, "응답 대기 시간"만 겹쳐서 전체 소요가 줄어든다
    # (230개 순차 5~10분 → 병렬 1~2분). 네이버 허용량(초당 10회)의 절반 이하로 유지.
    # executor.map은 입력 순서대로 결과를 돌려주므로 이후 단계 입력 순서도 기존과 동일.
    from concurrent.futures import ThreadPoolExecutor

    def _collect_one(query):
        return search_naver_news_single(query, client_id, client_secret, start_date)

    with ThreadPoolExecutor(max_workers=COLLECT_WORKERS) as executor:
        all_results = list(executor.map(_collect_one, queries))

    for i, (query, query_results) in enumerate(zip(queries, all_results)):
        log_info(f"🔍 [{i+1}/{len(queries)}] '{query}': {len(query_results or [])}건")
        if query_results:
            df_temp = pd.DataFrame(query_results)
            # 언론사 필터링 적용
            if filter_domains:
                df_temp = df_temp[df_temp["매체명"].apply(lambda x: any(d in x for d in filter_domains))]

            is_first = not os.path.exists(output_file)
            df_temp.to_csv(output_file, mode='a', index=False, header=is_first, encoding="utf-8-sig")

    # --- 모든 수집 완료 후 최종 정제 ---
    if os.path.exists(output_file):
        final_df = pd.read_csv(output_file, encoding="utf-8-sig")
        
        # 중복 제거 (URL 기준) 및 네이버 뉴스 필터링
        final_df = final_df.drop_duplicates(subset=["URL"])
        final_df = final_df[final_df["URL"].str.contains("n.news.naver.com", na=False)].reset_index(drop=True)
        
        # Step 1에서 기대하는 최종 컬럼 구조로 재편성
        # ("구분" 컬럼은 항상 빈 값으로만 들어가던 구 스키마 잔재라 2026-08-13 제거)
        df_out = pd.DataFrame({
            "키워드": final_df["검색어"],
            "일자": final_df["날짜"],
            "헤드라인": final_df["제목"],
            "네이버요약": final_df["네이버요약"],
            "매체명": final_df["매체명"],
            "URL": final_df["URL"]
        })
        df_out["row_id"] = df_out.index
        df_out.to_csv(output_file, index=False, encoding="utf-8-sig")
        log_info(f"✅ Step 0 완료: 총 {len(df_out)}건 최종 저장")
    else:
        log_error("❌ 수집된 데이터가 없습니다.")

if __name__ == "__main__":
    main()


# import urllib.request
# import urllib.parse
# import json
# import pandas as pd
# from datetime import datetime, timedelta
# import html
# import os
# import sys

# from utils.logger import log_info, log_error
# from utils.file_manager import get_today_folder, get_today_filename


# def search_naver_news_multi(queries, client_id, client_secret, display=300, filter_press_names=[]):
#     all_results = []
#     start = (datetime.now() - timedelta(days=1)).date()

#     for query in queries:
#         log_info(f"🔍 검색어 '{query}' 처리 중...")
#         query_results = []

#         for start_index in range(1, min(display, 1000) + 1, 100):
#             encText = urllib.parse.quote(query)
#             url = f"https://openapi.naver.com/v1/search/news?query={encText}&display=100&start={start_index}&sort=date"

#             request = urllib.request.Request(url)
#             request.add_header("X-Naver-Client-Id", client_id)
#             request.add_header("X-Naver-Client-Secret", client_secret)

#             try:
#                 response = urllib.request.urlopen(request)
#             except Exception as e:
#                 log_error(f"❌ API 요청 실패: {e} (query: '{query}')")
#                 continue

#             if response.getcode() != 200:
#                 log_error(f"❌ Error Code: {response.getcode()} for query '{query}'")
#                 continue

#             response_body = response.read().decode('utf-8')
#             news_data = json.loads(response_body)

#             for item in news_data.get('items', []):
#                 title = html.unescape(item['title'].replace('<b>', '').replace('</b>', ''))
#                 description = html.unescape(item['description'].replace('<b>', '').replace('</b>', ''))
#                 link = item['link']
#                 pubDate = datetime.strptime(item['pubDate'], "%a, %d %b %Y %H:%M:%S %z")

#                 if 'originallink' in item and item['originallink']:
#                     parts = item['originallink'].split('/')
#                 else:
#                     parts = item['link'].split('/')
#                 press_name = parts[2] if len(parts) > 2 else ''

#                 if pubDate.date() < start:
#                     continue

#                 if filter_press_names and not any(name in press_name for name in filter_press_names):
#                     continue

#                 query_results.append({
#                     "검색어": query,
#                     "제목": title,
#                     "URL": link,
#                     "요약": description,
#                     "날짜": pubDate.strftime("%Y-%m-%d"),
#                     "언론사": press_name
#                 })

#         log_info(f"✅ '{query}' 완료 - {len(query_results)}건 수집")
#         all_results.extend(query_results)

#     # 결과 DF 구성 (모든 쿼리 처리 후)
#     df = pd.DataFrame(all_results)

#     # 빈 결과면 컬럼만 맞춰서 반환 (step1에서 컬럼 기대 충족)
#     if df.empty:
#         return pd.DataFrame(columns=["구분", "키워드", "일자", "헤드라인", "요약", "매체명", "URL", "row_id"])

#     # 중복/필터/재구성
#     df = df.drop_duplicates(subset=["URL"])
#     urls = df["URL"].astype("string")
#     df = df[urls.str.startswith("https://n.news.naver.com/mnews", na=False)].reset_index(drop=True)

#     df = pd.DataFrame({
#         "구분": "",
#         "키워드": df["검색어"],
#         "일자": df["날짜"],
#         "헤드라인": df["제목"],
#         "요약": df["요약"],
#         "매체명": df["언론사"],
#         "URL": df["URL"]
#     }).reset_index(drop=True)

#     # step1 안정성을 위한 절대 위치 id
#     df["row_id"] = df.index  # 0..n-1

#     return df


# def main():
#     client_id = os.getenv("NAVER_CLIENT_ID")
#     client_secret = os.getenv("NAVER_CLIENT_SECRET")

#     if not client_id or not client_secret:
#         log_error("❌ NAVER_CLIENT_ID, NAVER_CLIENT_SECRET 환경변수가 없습니다.")
#         sys.exit(1)

#     queries = [

#     # 🏢 인사 전략 (HR Strategy)
#     # ▪ 조직 구조 및 인사 제도
#     "조직개편", "인사제도", "직무중심 인사", "직무급제", "성과급제", "호봉제", "직급체계", "CVC",

#     # ▪ 채용 및 인재 확보
#     "채용공고", "신입공채", "컬처핏", "컬쳐핏", "신입채용", "경력채용",
#     "채용시장", "블라인드채용", "채용공정성", "고용시장", "경력단절", "채용면접",
#     "공채 폐지", "상시채용", "인재 확보", "리크루팅", "채용 전략", "수시채용", 
#     "글로벌 인재", "인재수혈", "서치펌",

#     # ▪ 인사평가 및 보상
#     "인사평가", "성과평가", "역량평가", "보상체계", "연봉제", "성과급", "인센티브",
#     "임금인상", "임금협상", "기본급", "연차수당", "통상임금", "임금피크",
#     "임금체계", "시급제", "최저임금", "고정급", "성과연봉", "퇴직금", "성과보수체계",
#     "평균연봉", "근속", "포괄임금", "실업급여", "연금개혁", "스톡옵션", "RSU", 
#     "임금분포제", "퇴직금누진제", "평균 급여", "연봉킹", "평균임금", "퇴직금 청구소송", 

#     # 💼 인재 개발 (Talent Development)
#     # ▪ 교육 및 리스킬링
#     "사내 교육", "리스킬링", "업스킬링", "교육훈련", "HRD", "사내대학", "잡포스팅", "사내 양성", "인적 자본",

#     # ▪ 경력 개발 및 승진
#     "커리어패스", "경력개발", "직무순환", "승진제도", "리더십 프로그램", 
#     "후계자 양성", "전직", "조기 퇴사", "조용한 퇴사", "베이비붐 퇴직",

#     # 🧑‍💻 근무 환경 및 조직 문화 (Workplace & Culture)
#     # ▪ 근무제도 및 유연근무
#     "52시간", "유연근로", "재택근무", "유연근무제", "직장 내 어린이집",
#     "선택근로제", "근로시간 단축", "주4일제", "4.5일제", "4.9일제", "단축근로", "근무시간", "육아휴직",
#     "휴직제도", "출산휴가", "근속휴가", "사내복지", "근무기강", "직원 기강", "임직원 군기", 
#     "비상 경영", "대기업 사업 축소", "대기업 투자 축소 철회",
#     "주 6일 출근", "사장단 회의", "조직고령화", "고용재설계", 
#     "대기업 세대 역전", "기업 인력 구조", "연차 사용", "휴가 일수", "연차 수당",
#     "조기 퇴근", "보상 체계", "보상 방식", 
    

#     # ▪ 조직문화 및 다양성
#     "조직문화", "워라밸", "DEI", "사내 커뮤니케이션", "조직문화 혁신", "컬쳐덱", "컬쳐 에반젤리스트",

#     # ⚖️ 정책 및 노동법 (HR Policy & Labor Law)
#     # ▪ 정부 정책 및 제도 변화
#     "인사 정책", "고용 정책", "노동시장", "인사 행정", "인재 정책", "법인세", "생산적 금융", 
#     "상법 개정", "리쇼어링", "배임죄", "횡령죄", "횡재세", "교육세", "상생 금융",
#     "주주 충실 의무", "임원 겸직 보수", "주주 충실 의무", 

#     # ▪ 노동법 및 규제
#     "근로기준법", "노동법", "노동시간", "중대재해법", "노란봉투법", "책무구조도", "지배구조", "로펌 노동",
#     "직장 내 괴롭힘", "고용 안정성", "산업재해", "노조협약", "임단협", "단체교섭", "단체협약",
#     "근로환경", "근로계약", "정년연장", "파업", "실업자", "노조활동", "재고용", "노동조합법", "단체교섭권",
#     "노사", "노사갈등", "구조조정", "임금협상", "희망퇴직", "인원감축", 
#     "사업 재편", "사업 개편", "프라임 오피스", "중대재해사고", "노동 정책", "삼성 노조", "삼성그룹 초기업 노동조합", "대기업 노조", "과반노조",
#     "삼성화재 노조", "삼성화재 서비스 노조", "삼성화재 애니카손해사정 노조", "삼성화재 금융서비스 노조",

#     # 📊 HR 테크 및 데이터 (HR Tech & Analytics)
#     # ▪ HR 테크 도입 사례
#     "HR Tech", "HR 자동화", "인사관리 시스템", "HRIS", "정보보호", "CISO",

#     # ▪ 데이터 기반 인사
#     "인사 데이터", "HR Analytics", "People Analytics", "데이터 기반 평가", 
#     "AI 기반 채용", "AI 채용 도입", "채용 AI 활용", "AI 면접", 
#     "업무 혁신", "업무 개선", "프로세스 혁신", "대기업 혁신", "대기업 AI 도입", "대기업 업무 혁신", 

#     # 🏢 그룹/기업별 인사 키워드 (대기업 관련)
#     "삼성 인사", "삼성 임원진", "삼성 조직", "삼성 경영진", "삼성 조직개편", "삼성 영입", 
#     "삼성 출신", "삼성 발령", "삼성 사외이사", "삼성 M&A", "삼성 사업지원 T/F", "삼성 리더십",
        
#     "현대해상 인사", "현대해상 임원진", "현대해상 조직", "현대해상 경영진", 
#     "현대해상 조직개편", "현대해상 영입", "현대해상 출신", "현대해상 사외이사",
#     "DB손보 인사", "DB손보 임원진", "DB손보 조직", "DB손보 경영진", 
#     "DB손보 조직개편", "DB손보 영입", "DB손보 출신", "DB손보 사외이사",
#     "KB손보 인사", "KB손보 임원진", "KB손보 조직", "KB손보 경영진", 
#     "KB손보 조직개편", "KB손보 영입", "KB손보 출신", "KB손보 사외이사",
#     "메리츠 인사", "메리츠 임원진", "메리츠 조직", "메리츠 경영진", 
#     "메리츠 조직개편", "메리츠 영입", "메리츠 출신", "메리츠 사외이사", 
#     "코리안리 인사", "코리안리 임원진", "코리안리 조직", "코리안리 경영진", 
#     "코리안리 조직개편", "코리안리 영입", "코리안리 출신", "코리안리 사외이사", 
 
#     "그룹 총수", "은행 연합회", "여신 금융 협회", "4대 그룹", "금융 그룹", "금융 지주",
#     "금융위 인사", "금감원 인사", "재경부 인사", "금감원 조직개편", "금감원 TF", "금융위 TF",
#     "인지수사권", "특사경", 
#     "금융권 조직", "보험사 조직", "손보 영입", "금융권 영입", 
#     "보험업계 영입", "보험업계 신설", "인사 담당 임원", "HR 담당 임원",      
#     "GA 영입", "GA 조직개편", "GA 인센티브", "GA 수수료", 
#     "설계사 수수료", "설계사 인센티브", "설계사 영입", "설계사 빼가기", 

#     "손보사 조직 개편", "생보사 조직 개편", "보험사 사외이사", 
#     "손보사 생보사 사외이사", "손보 전략적 제휴", "생보 전략적 제휴",
#     "재보험 인사", "재보험 임원진", "재보험 조직", "재보험 경영진", 
#     "재보험 조직개편", "재보험 영입", "재보험 출신", "재보험 사외이사",
#     "손보 노조", "생보 노조", "카드 노조", "은행 노조", "증권 노조", "금융 노조", 

#     # 🏢 지분투자/인수
#     "삼성화재 인수", "삼성화재 M&A", "삼성화재 지분투자", "삼성화재 해외법인",
#     "현대해상 인수", "현대해상 M&A", "현대해상 지분투자", "현대해상 해외법인", 
#     "DB손보 인수", "DB손보 M&A", "DB손보 지분투자", "DB손보 해외법인", 
#     "KB손보 인수", "KB손보 M&A", "KB손보 지분투자", "KB손보 해외법인",
#     "메리츠 인수", "메리츠 M&A", "메리츠 지분투자", "메리츠 해외법인",
#     "삼성생명 인수", "삼성생명 M&A", "삼성생명 지분투자", "삼성생명 해외법인",
#     "한화생명 인수", "한화생명 M&A", "한화생명 지분투자", "한화생명 해외법인",
#     "교보생명 인수", "교보생명 M&A", "교보생명 지분투자", "교보생명 해외법인",
#     "예별손보", "예별손보 인수"
    
#     "손보사 인수", "생보사 인수", "손보사 지분투자", "손보사 해외진출", 
#     "생보사 지분투자", "손보사 M&A", "생보사 M&A", "생보사 해외진출",
#     "재보험사", "재보험사 인수", "재보험사 지분투자", "재보험사 해외진출", "재보험사 M&A",
#     "금융업 진출", "금융사 인수", "금융사 M&A", "금융회사 인수", "금융회사 M&A"

#     # 🏢 해외법인
#     "은행 해외법인", "은행 해외지점", "은행 해외매출", 
#     "금융지주 해외법인", "금융지주 해외지점", "금융지주 해외매출",
#     "손보사 해외법인", "손보사 해외지점", "손보사 해외매출", 
#     "생보사 해외법인", "생보사 해외지점", "생보사 해외매출"
#     ]

#     df = search_naver_news_multi(
#         queries=queries,
#         client_id=client_id,
#         client_secret=client_secret,
#         display=300,
#         filter_press_names=[
#             "www.chosun.com", "joins.com", "donga.com", "khan.co.kr", "hani.co.kr",
#             "hankyung.com", "mk.co.kr", "hankookilbo.com", "biz.chosun.com",
#             "asiae.co.kr", "edaily.co.kr", "news.heraldcorp.com", "fnnews.com",
#             "mt.co.kr", "magazine.mk.co.kr", "sisain.co.kr", "weekly.chosun.com", "insnews.co.kr", "insjournal.co.kr", "insweek.co.kr"
#         ]
#     )

#     output_dir = get_today_folder()
#     os.makedirs(output_dir, exist_ok=True)
#     output_file = os.path.join(output_dir, get_today_filename("step0_raw.csv"))

#     df.to_csv(output_file, index=False, encoding="utf-8-sig", errors='ignore')
#     log_info(f"📄 결과 저장 완료: {output_file}")


# if __name__ == "__main__":
#     main()

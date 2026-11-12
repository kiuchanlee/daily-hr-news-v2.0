# src/utils/gpt_utils.py

import re
import os
import json
import time
from typing import List
import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
import pandas as pd
from utils.logger import log_info, log_error
from utils.openai_client import get_client as _get_client
from utils.pipeline_config import SELECTION_GPT_MODEL, clean_cell


# ─────────────────────────────────────────────
# 언론사 우선순위
# 중복 클러스터 내 대표 기사 선택 기준
# 1티어 → 2티어 → 3티어 순서로 우선 선택
# ─────────────────────────────────────────────
MEDIA_PRIORITY = [
    # 1티어: 종합 대형 일간지
    "조선일보", "중앙일보", "동아일보", "경향신문", "한겨레", "한국일보", "아시아경제", "헤럴드경제",
    # 2티어: 경제/금융 전문지
    "한국경제", "매일경제", "머니투데이", "이데일리", "파이낸셜뉴스", "조선비즈",
    # 3티어: 보험/금융 전문매체
    "한국보험신문", "보험저널", "보험신보",
]

MEDIA_PRIORITY_MAP = {m: (len(MEDIA_PRIORITY) - i) for i, m in enumerate(MEDIA_PRIORITY)}


# ─────────────────────────────────────────────
# 퓨샷 예시 (실제 선정/제외 기사 기반)
# 좋은 예시·나쁜 예시를 GPT 시스템 프롬프트에 삽입해
# "내가 원하는 기사의 결"을 GPT가 학습하도록 함
# ─────────────────────────────────────────────
FEW_SHOT_GOOD = [
    ("정부, 내년부터 기업 지원금 '청년·지역인재 채용 성과' 따져서 준다",
     "기업 채용 전략에 직접 영향을 주는 정부 정책 변화 → 1순위"),
    ("KB국민은행 인니 법인, 직원 662명 감축·출장소 21곳 폐쇄",
     "금융사의 인력 구조조정·조직 개편 → 2순위. 단, 같은 사건은 1건만 선택"),
    ("SK AX, 머서와 손잡고 'AI 조직 운영' 모델 만든다",
     "재계 상위권 대기업의 AI 기반 인사·조직 운영 변화 → 3순위"),
    ("삼성바이오 노조, 초기업 노조 탈퇴 추진",
     "대기업 계열사 노사 관계 변화 → 3순위. 단, 같은 그룹사 유사 기사가 여러 건이면 가장 대표적인 1건만"),
    ("與 '정년 65세 연장' 재점화…임금체계 개편이 쟁점",
     "기업 인사·보상에 영향 주는 노동법·정책 변화 → 1순위"),
    ("오픈AI, 전사적 조직 개편 단행…AI 인재 조직 재편",
     "글로벌 테크기업의 AI 조직 재편은 국내 HR 벤치마크 가치 → 3순위"),
    ("실리콘밸리 인재 묶어둔 건 현금 아닌 RSU",
     "글로벌 보상체계 트렌드로 국내 대기업 인사제도에 시사점 → 3순위"),
    ("앤스로픽, '위험해서 봉인'했던 미토스...공격 기능 빼고 출시",
     "글로벌 AI기업의 주요 전략·기술 결정 → HR·조직 전략에 시사점. 단, AI 기술 자체보다 인재·조직 맥락이 담긴 것 우선"),
    ("네이버 D2SF, AI 보안 스타트업 에임인텔리전스 투자",
     "단순 재무 투자가 아니라 AI 인재·기술 확보 전략의 일환 → 대기업 인재 확보 맥락이라 포함"),
    ("박민우 현대차·기아 사장 '자율주행, 글로벌 협업·내재화 투트랙 추진'",
     "국내 재계 상위권 기업의 글로벌 사업전략·조직 운영 방향 → 인재·조직 전략이 담긴 경영진 발언"),
    ("'노벨상 수상자'·'4조원 몸값' 구글 인재들, 앤트로픽·오픈AI로 떠났다",
     "글로벌 AI 인재 확보 경쟁 → 글로벌 테크기업의 인재 전략 동향"),
    ("노란봉투법 시행 100일…하청노조 교섭요구 1161건",
     "노동조합법 개정(노란봉투법) 시행 영향 → 기업 노사·고용에 직접 영향 주는 법안 변화"),
    ("산안법 '안전의무' 지킨 기업들, 노동법 '사용자성 인정' 부메랑으로",
     "'사용자성 인정' 등 노동법 변화 → 기업 노동·고용 정책에 영향 주는 법안 이슈"),
    ("불 붙은 '만 65세' 정년 연장 논쟁…경총 입장 표명",
     "정년 연장 논쟁·경총 입장 → 기업 인사·보상에 영향 주는 노동법·정책 변화"),
    ("나델라 MS CEO 'AI, 소수 기업 독점해서는 안 돼'",
     "글로벌 테크기업 MS의 AI 인재·조직 전략(토큰자본·인적자본) 발언"),
    ("AI와 한팀 꾸린다…SKT, 사내 AX 혁신 2.0 본격화",
     "SK텔레콤의 AI 에이전트 중심 조직문화 재설계 → 대기업 인사·조직 변화"),
    ("금융사고 반복…책무구조도 확대 '실효성 논란'",
     "금융사 대상 책무구조도 확대 시행 → 금융사 내부통제·조직 운영에 직접 영향 주는 제도 변화"),
    ("길어지는 삼성바이오로직스 노사 협상, 내부 분열 조짐도",
     "대기업 계열사의 노사 협상·파업 관련 → 대기업 노사 관계 변화"),
    ("삼성전자, '오픈AI·구글·앤스로픽 기업용 버전' 도입 완료",
     "삼성전자의 글로벌 테크기업 AI 전면 도입 → 대기업의 AI 기반 업무·조직 혁신"),
    ("삼성, 글로벌 전략회의…HBM 공급 확대 점검",
     "삼성그룹 글로벌 전략회의 → 그룹 리더십·경영 전략 동향"),
]

FEW_SHOT_BAD = [
    ("'반도체 경력 대리급 추천 좀'…채팅창 열어 인재 찾는다",
     "채용 플랫폼 서비스 소개 → 광고성. 어떤 기업도 조직/제도를 바꾼 게 아님"),
    ("'5년 전이랑 확 바꼈네'…취준생들이 가장 취업하고 싶은 회사는",
     "설문 기반 순위 리포트 → 광고성·피상적. 요약이 아무리 길어도 실질 변화 없음"),
    ("부산진해경자청 혁신성장부 신설 등 조직개편",
     "지자체 내부 조직개편 → 민간 HR과 무관. 제목에 '조직개편'이 있어도 지자체·공공기관이면 제외"),
    ("촉법소년 재범률 성인의 3배…법무부, 소년 전담기관 전국 확대",
     "사법·복지 정책으로 기업 노동·인사와 무관. '인력 확대'가 있어도 공공기관이면 제외"),
    ("사람인, AI '커리어 매칭 에이전트' 5월 이용량 165% 증가",
     "채용 플랫폼 실적 홍보 → 광고성. 이용량·성장률은 HR 정책 변화가 아님"),
    ("엑스게이트, 사업·경영 분리 조직개편…김준형 부사장 선임",
     "재계 상위권 아닌 중소·중견기업 조직개편 → 제외. 임원 선임 단신도 마찬가지"),
    ("병력절벽에 軍 대수술…국방부, 병영·인사제도 개편",
     "국방부 등 민간 노동계와 연관 약한 부처 개편 → 제외. '인사제도'가 있어도 군/공공이면 제외"),
    ("내부 감시망 전면배치한 광동제약…부패방지위 격상",
     "재계 Top10 아닌 제약사 내부 조직 개편 → 제외. 금융·보험 연관성 낮은 산업"),
    ("인사처, 재해보상심의회 민간위원 모집",
     "공공기관 위원 모집 공고 → HR 실무와 무관한 행정 공고"),
    ("'하이브 인력사무소냐'…BTS 부산 공연에 공무원 대규모 투입 논란",
     "엔터·공무원 관련 노무 사건 → 금융사·대기업 인사와 무관한 개별 사건"),
    ("가상융합산업대전에서 AI 채용 트렌드 특강 개최",
     "행사·설명회 안내성 기사 → 실질적 인사/조직 변화 없음"),
    ("'계엄 관여' 軍 방첩사령부 해체…3대 핵심 기능 전부 쪼갠다",
     "군 정보기관 해체·개편 → 민간 기업 HR과 완전 무관. '조직개편+인력재편'이어도 군·공공기관이면 제외"),
    ("복잡해진 무역통상업무, AI로 규제 대응 및 효율화해야 [안진 클로즈업]",
     "'~해야 한다'식 주장이 담긴 칼럼·기고·외부 원고 → 사실 보도가 아닌 개인·기관 의견이라 제외"),
    ("'금리 부담에도 건설주 상승 동력 남았다…원전·대미투자 주목'",
     "증권사 리포트 기반 투자추천·종목분석 기사 → HR 정책·조직 변화가 아니므로 제외"),
    ("'5극 3특 전략, 초광역 성장엔진 육성에 집중해야'",
     "연구기관·전문가의 정책 제언성 기고 → '~해야' 주장형 외부 원고라 제외"),
    ("쿠팡, 6247억 과징금에 '초비상'…작년 번 돈 다 날릴 판",
     "개인정보보호법 과징금·제재 기사 → HR이 핵심 아님. 인사 영향 추론은 견강부회"),
    ("계약서 지연발급 삼성중공업, 공정위 제재 대신 113억 상생안",
     "공정위 제재·협력사 상생 기사 → 핵심이 인사·조직 개편이 아니므로 제외"),
    ("'더 안전한 래미안 만든다'…삼성물산, 화재 안전 기술 도입",
     "안전기술·제품 도입 기사 → '소방 전담조직'은 곁가지. HR이 핵심 아님"),
    ("삼성전자, '제12회 대학생 프로그래밍 챌린지' 참가자 모집",
     "공모전·챌린지 참가자 모집 안내 → 실질 채용·인사 변화 아님"),
    ("카카오, 창사 첫 파업에 2%대 하락…연초 대비 36% 급락",
     "주가·증시 변동이 핵심인 기사 → 파업이 언급돼도 HR이 핵심 아니므로 제외"),
    ("'반도체 억대 성과급', 벌어진 대기업-중기 초임 격차 더 키울 듯",
     "중소기업 초임 격차가 초점 → 대기업 인사 담당이 관심 가질 사안 아님. 제외"),
    ("쿠팡, 작년 일자리 8250개 늘렸다…'지방 투자'로 고용 창출 1위",
     "특정 기업의 고용 창출 실적 홍보성 기사 → 인사·제도 변화가 핵심 아님. 제외"),
    ("'장사보다 어렵다' 사장님들 '한숨'…알바 근무시간에 '벌벌'",
     "자영업자·소상공인 관점 기사 → 대기업·금융사 HR과 무관. 제외"),
    ("고용유지지원금, 대상 2배 늘었지만 수급액·기간 '뚝'",
     "경영난 사업주 대상 고용유지지원금 → 인력이 부족하지 않은 대기업 관심사 아님. 제외"),
    ("광고 화제성 발판 삼아 성장 꾀하는 G마켓",
     "특정 기업(G마켓) 성장·홍보성 기사 → 희망퇴직 언급은 곁가지. 제외"),
    ("'채용에서 학력 제한 없애도 될까?' (DBR 논증 AI 이벤트)",
     "신문사 운영 이벤트·행사성 기사 → 실질적 인사/조직 변화 아님. 제외"),
]


# ─────────────────────────────────────────────
# 1단계 중복 제거: TF-IDF 기반 클러스터링
# - 제목을 2~4글자 char n-gram으로 벡터화
# - 한국어 형태소 분석 없이도 잘 작동
# - 유사도 0.5 이상이면 같은 기사로 묶음
# - 전체 기사를 한 번에 비교 → 배치 경계 문제 없음
# ─────────────────────────────────────────────
def cluster_by_tfidf(df: pd.DataFrame, threshold: float = 0.5) -> List[List[int]]:
    raw_headlines = df["헤드라인"].fillna("").tolist()
    if len(raw_headlines) < 2:
        return [[i] for i in range(len(raw_headlines))]

    # 클러스터링용 정규화: 공백·특수문자 제거로 "조직개편"="조직 개편" 처리
    headlines = [re.sub(r"[\s\W]+", "", h) for h in raw_headlines]

    vectorizer = TfidfVectorizer(
        analyzer="char_wb",  # 한국어에 효과적인 character n-gram
        ngram_range=(2, 4),
        min_df=1,
    )
    try:
        tfidf_matrix = vectorizer.fit_transform(headlines)
    except Exception as e:
        log_error(f"⚠️ TF-IDF 벡터화 실패: {e}")
        return [[i] for i in range(len(headlines))]

    sim_matrix = cosine_similarity(tfidf_matrix)

    visited = [False] * len(headlines)
    clusters = []
    for i in range(len(headlines)):
        if visited[i]:
            continue
        cluster = [i]
        visited[i] = True
        for j in range(i + 1, len(headlines)):
            if not visited[j] and sim_matrix[i][j] >= threshold:
                cluster.append(j)
                visited[j] = True
        clusters.append(cluster)

    return clusters


# ─────────────────────────────────────────────
# 클러스터 대표 기사 선택: 언론사 우선순위 적용
# MEDIA_PRIORITY 리스트 순서대로 스캔 → 가장 앞 티어 언론사 선택
# 매핑 없는 언론사면 클러스터 첫 번째 기사 선택
# ─────────────────────────────────────────────
def choose_representative(cluster_indices: List[int], df: pd.DataFrame) -> pd.Series:
    cluster_df = df.iloc[cluster_indices]
    for media in MEDIA_PRIORITY:
        match = cluster_df[cluster_df["매체명"] == media]
        if not match.empty:
            return match.iloc[0]
    return cluster_df.iloc[0]


# ─────────────────────────────────────────────
# 2단계 중복 제거: GPT-4o-mini 의미 기반 클러스터링
# - TF-IDF가 놓친 "표현은 다르지만 같은 사건" 탐지
#   예) 방첩사 해체 기사 10건, 삼성 AI 기사 6건 등
# - 50건씩 배치로 나눠 GPT에게 같은 사건끼리 묶어달라 요청
# - 각 클러스터에서 언론사 우선순위로 대표 1건 선택
# - gpt-4o-mini 사용 (판단 단순 → 저비용으로 충분)
# ─────────────────────────────────────────────
def _build_dedup_prompt() -> str:
    """GPT 중복 제거용 시스템 프롬프트."""
    media_tiers = (
        "언론사 우선순위 (대표 기사 선택 기준):\n"
        "  1티어(우선): 조선일보, 중앙일보, 동아일보, 경향신문, 한겨레, 한국일보, 아시아경제, 헤럴드경제\n"
        "  2티어: 한국경제, 매일경제, 머니투데이, 이데일리, 파이낸셜뉴스, 조선비즈\n"
        "  3티어: 한국보험신문, 보험저널, 보험신보\n"
        "  티어 미포함: 그 외 매체"
    )
    return f"""당신은 뉴스 중복 제거 전문가입니다.
아래 기사 목록에서 같은 사건·같은 발표를 다룬 기사끼리 묶어주세요.

[중복 판단 기준]
- 같은 기업/기관의 같은 발표나 사건을 다룬 기사는 중복
- 제목 표현이 달라도 요약 내용이 같은 사건이면 중복
- 주제가 비슷해도 다른 기업/기관이면 별개

[대표 기사 선택 기준]
{media_tiers}
같은 묶음 내에서 가장 높은 티어 언론사 기사를 대표로 선택.
티어가 같으면 첫 번째 기사 선택.

[출력 형식]
반드시 아래 JSON 형식으로만 출력. 다른 텍스트 없이 JSON만 출력.
{{"clusters": [[대표번호, 중복번호, ...], [대표번호], ...]}}

예시: 기사 1,3,5가 같은 사건이고 1이 대표, 기사 2,4가 같은 사건이고 2가 대표, 기사 6이 단독이면:
{{"clusters": [[1, 3, 5], [2, 4], [6]]}}
"""


def deduplicate_with_gpt_mini(df: pd.DataFrame, batch_size: int = 30) -> pd.DataFrame:
    """
    GPT-4o-mini로 의미 기반 중복 제거.
    50건씩 배치로 나눠 처리 → 각 배치에서 클러스터 형성 → 언론사 우선순위로 대표 선택.
    배치 경계를 넘는 중복은 2회 패스로 처리.
    """
    if df.empty:
        return df

    df = df.copy().reset_index(drop=True)

    def process_batch(batch_df: pd.DataFrame) -> pd.DataFrame:
        """배치 내 중복 제거 후 대표 기사만 반환."""
        if len(batch_df) <= 1:
            return batch_df

        # GPT에게 넘길 기사 목록 구성
        lines = []
        for i, row in batch_df.iterrows():
            headline = str(row.get("헤드라인", ""))[:80]
            summary  = str(row.get("네이버요약", ""))[:150]
            media    = str(row.get("매체명", ""))
            lines.append(f"{i+1}. [{media}] {headline} | {summary}")

        user_prompt = "아래 기사들을 같은 사건끼리 묶어주세요:\n\n" + "\n".join(lines)

        # API 호출 — 일시적 네트워크 오류 대비 최대 2회 재시도
        raw = None
        for attempt in range(2):
            try:
                response = _get_client().chat.completions.create(
                    model="gpt-4o-mini",
                    messages=[
                        {"role": "system", "content": _build_dedup_prompt()},
                        {"role": "user",   "content": user_prompt},
                    ],
                    temperature=0,
                    response_format={"type": "json_object"},
                    timeout=30,
                )
                raw = response.choices[0].message.content.strip()
                break
            except Exception as e:
                if attempt < 1:
                    log_info(f"  ⏳ 중복제거 재시도 ({type(e).__name__})")
                    time.sleep(2)
                else:
                    log_error(f"⚠️ GPT 중복 제거 실패: {e} → 배치 원본 유지")
                    return batch_df

        try:
            data = json.loads(raw)
            clusters_raw = data.get("clusters", [])

            # 클러스터에서 대표 기사 추출
            representatives = []
            seen = set()
            for cluster in clusters_raw:
                # GPT 응답은 1-based → 0-based 변환
                indices = [int(n) - 1 for n in cluster
                           if str(n).isdigit() and 0 <= int(n) - 1 < len(batch_df)]
                if not indices:
                    continue
                # 언론사 우선순위로 대표 선택
                best_idx = indices[0]
                best_score = MEDIA_PRIORITY_MAP.get(
                    str(batch_df.iloc[indices[0]].get("매체명", "")), 0)
                for idx in indices[1:]:
                    score = MEDIA_PRIORITY_MAP.get(
                        str(batch_df.iloc[idx].get("매체명", "")), 0)
                    if score > best_score:
                        best_score = score
                        best_idx = idx
                if best_idx not in seen:
                    seen.add(best_idx)
                    representatives.append(batch_df.iloc[best_idx])

            if len(representatives) >= max(1, len(batch_df) // 5):
                return pd.DataFrame(representatives).reset_index(drop=True)

            log_error(f"⚠️ GPT 중복 제거 파싱 부족 → 배치 원본 유지")
            return batch_df

        except (json.JSONDecodeError, KeyError, TypeError) as e:
            log_error(f"⚠️ GPT 중복 제거 JSON 파싱 실패: {e} → 배치 원본 유지")
            return batch_df

    # 1-pass: 전체를 배치로 나눠 처리
    pass1_results = []
    for start in range(0, len(df), batch_size):
        batch = df.iloc[start:start + batch_size].reset_index(drop=True)
        result = process_batch(batch)
        pass1_results.append(result)

    df_pass1 = pd.concat(pass1_results, ignore_index=True)
    log_info(f"  ② GPT-mini 1-pass 후: {len(df_pass1)}건 (제거: {len(df) - len(df_pass1)}건)")

    # 2-pass: 배치 경계를 넘는 중복 추가 제거
    # 1-pass 후 건수가 충분히 줄었으면 한 배치로 처리 가능
    if len(df_pass1) <= batch_size * 2:
        df_pass2 = process_batch(df_pass1.reset_index(drop=True))
    else:
        pass2_results = []
        for start in range(0, len(df_pass1), batch_size):
            batch = df_pass1.iloc[start:start + batch_size].reset_index(drop=True)
            pass2_results.append(process_batch(batch))
        df_pass2 = pd.concat(pass2_results, ignore_index=True)

    log_info(f"  ② GPT-mini 2-pass 후: {len(df_pass2)}건 (추가 제거: {len(df_pass1) - len(df_pass2)}건)")
    return df_pass2.reset_index(drop=True)


# ─────────────────────────────────────────────
# 전체 중복 제거 파이프라인
# TF-IDF(1차, 글자 유사) → GPT-4o-mini(2차, 의미 유사)
# 임베딩 단계 제거 — GPT-mini가 더 정확하고 비용도 저렴
# ─────────────────────────────────────────────
def deduplicate_articles(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df

    log_info(f"🔍 중복 제거 시작: {len(df)}건 입력")

    # 1단계: TF-IDF — 글자 유사 중복 빠르게 제거 (무료)
    df_work = df.copy().reset_index(drop=True)
    tfidf_clusters = cluster_by_tfidf(df_work, threshold=0.5)

    representatives = []
    merged_logs = []
    for cluster in tfidf_clusters:
        rep = choose_representative(cluster, df_work)
        representatives.append(rep)
        if len(cluster) > 1:
            removed = [i for i in cluster if df_work.iloc[i].get("URL") != rep.get("URL")]
            if removed:
                merged_logs.append((rep, removed))

    # 병합 상세 로그 (2026-10-20): char n-gram 유사도는 "OO손보 조직개편" vs "XX손보
    # 조직개편"처럼 회사명만 다르고 문장 구조가 같은 템플릿형 헤드라인을 같은 기사로
    # 오판할 위험이 있다. 어떤 기사들이 왜 하나로 묶였는지(대표/제거 기사 제목·매체명)
    # 눈으로 바로 검증할 수 있게 남긴다 — 서로 다른 회사 기사가 섞여 있으면 오탐 신호.
    if merged_logs:
        log_info(f"  ① TF-IDF 병합 상세 ({len(merged_logs)}개 클러스터):")
        for rep, removed in merged_logs:
            log_info(f"    ↳ 대표 유지: [{rep.get('매체명','')}] {str(rep.get('헤드라인',''))[:40]}")
            for i in removed:
                row = df_work.iloc[i]
                log_info(f"       제거됨: [{row.get('매체명','')}] {str(row.get('헤드라인',''))[:40]}")

    df_pass1 = pd.DataFrame(representatives).reset_index(drop=True)
    log_info(f"  ① TF-IDF 후: {len(df_work)}건 → {len(df_pass1)}건 (제거: {len(df_work) - len(df_pass1)}건)")

    # 2단계: GPT-4o-mini — 의미 기반 중복 제거
    # 방첩사 10건, 삼성 AI 6건처럼 표현이 달라도 같은 사건이면 묶음
    df_pass2 = deduplicate_with_gpt_mini(df_pass1)

    log_info(f"✅ 중복 제거 완료: {len(df)}건 → {len(df_pass2)}건")
    return df_pass2


# ─────────────────────────────────────────────
# 자동 누적 퓨샷 예시 (data/fewshot_examples.json)
# - 매일 승인 결과를 feedback_archiver.py가 이 파일에 계속 추가함
#   (승인된 기사 = good, 후보였지만 승인 안 된 기사 = bad)
# - 파일이 없거나 형식이 깨져도 파이프라인이 죽지 않도록 방어적으로 로드
# - 프롬프트가 무한정 길어지는 걸 막기 위해 최근 항목 위주로 개수 상한을 둠
#   (오래된 항목 정리는 feedback_archiver.py의 60일 보관 정책이 담당)
# ─────────────────────────────────────────────
FEWSHOT_JSON_PATH = os.path.join("data", "fewshot_examples.json")
# good/bad 각각 프롬프트에 넣을 예시 상한. 정밀 튜닝된 값이 아니라 보수적 기본값(40) —
# 환경변수로 20/60 등으로 바꿔 A/B 테스트 가능. 그날 적용된 값은 선별품질로그의
# "실험설정" 컬럼에 매일 기록되므로, 나중에 정확도 추이와 대조해 효과를 검증할 수 있다.
MAX_EXTRA_EXAMPLES_PER_SIDE = int(os.getenv("FEWSHOT_EXAMPLES_CAP") or "40")  # 빈 문자열도 기본값 처리


def _select_relevant_examples(entries: list, today_headlines: List[str], cap: int) -> List[tuple]:
    """누적 예시 중 오늘 후보와 관련 있는 것을 골라 (헤드라인, 이유) 쌍으로 반환.

    선택 규칙 (2026-08-13 개선):
    - user_provided(사람이 웹앱에서 직접 제외사유를 입력한 예시)는 가장 값진 신호이므로
      cap과 무관하게 항상 포함.
    - 나머지는 "최근 N건"이 아니라 오늘 후보 헤드라인과의 TF-IDF 유사도 상위 N건 —
      그날 뉴스와 무관한 예시가 프롬프트를 차지하던 문제 해소. 오늘 후보가 없거나
      벡터화가 실패하면 기존 방식(최근 N건)으로 폴백."""
    always = [(e.get("headline", ""), e.get("reason", "")) for e in entries
              if e.get("headline") and e.get("user_provided")]
    rest_entries = [e for e in entries if e.get("headline") and not e.get("user_provided")]

    def to_pairs(items):
        return [(e.get("headline", ""), e.get("reason", "")) for e in items]

    if not rest_entries or not today_headlines:
        return always + to_pairs(rest_entries[-cap:])

    try:
        norm = lambda h: re.sub(r"[\s\W]+", "", str(h))
        example_texts = [norm(e["headline"]) for e in rest_entries]
        today_texts = [norm(h) for h in today_headlines if str(h).strip()]
        vectorizer = TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4))
        matrix = vectorizer.fit_transform(example_texts + today_texts)
        ex_m, today_m = matrix[:len(example_texts)], matrix[len(example_texts):]
        # 각 예시의 점수 = 오늘 후보들과의 최대 코사인 유사도
        sims = (ex_m @ today_m.T).max(axis=1).toarray().ravel()
        top_idx = sims.argsort()[::-1][:cap]
        picked = [rest_entries[i] for i in sorted(top_idx)]  # 원래 순서 유지
        return always + to_pairs(picked)
    except Exception as e:
        log_error(f"⚠️ 유사도 기반 예시 선택 실패({e}) → 최근 {cap}건 방식으로 폴백")
        return always + to_pairs(rest_entries[-cap:])


def _load_extra_fewshot_examples(today_headlines: List[str] | None = None) -> tuple[List[tuple], List[tuple]]:
    """data/fewshot_examples.json에서 누적된 (헤드라인, 이유) 예시를 읽어온다.
    형식: {"good": [{"headline": "...", "reason": "...", "date": "YYYY-MM-DD"}, ...], "bad": [...]}
    없거나 깨져 있으면 빈 리스트 반환 (기존 하드코딩 예시만으로도 정상 동작).
    today_headlines가 주어지면 오늘 후보와 유사한 예시 위주로 선택 (_select_relevant_examples)."""
    if not os.path.exists(FEWSHOT_JSON_PATH):
        return [], []
    try:
        with open(FEWSHOT_JSON_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        log_error(f"⚠️ fewshot_examples.json 로드 실패: {e} → 하드코딩 예시만 사용")
        return [], []

    today_headlines = today_headlines or []
    return (
        _select_relevant_examples(data.get("good", []), today_headlines, MAX_EXTRA_EXAMPLES_PER_SIDE),
        _select_relevant_examples(data.get("bad", []), today_headlines, MAX_EXTRA_EXAMPLES_PER_SIDE),
    )


# ─────────────────────────────────────────────
# 퓨샷 시스템 프롬프트 조립
# 선별 우선순위 + 화이트리스트 + 좋은/나쁜 예시
# (하드코딩된 기본 예시 + 매일 자동 누적되는 예시를 합쳐서 사용)
# ─────────────────────────────────────────────
# ─────────────────────────────────────────────
# 선별 기준 (2026-11-12 재설계: "GPT는 분류만, 포함/제외 결정은 코드 규칙")
#
# 배경: 2026-11-12 운영 데이터(GPT 추천 37건 → 사람 최종승인 7건, 정밀도 19%)에서
# 지자체·공공기관·행사·상생·사설처럼 프롬프트에 이미 "제외"라고 적혀 있던 유형이 대거
# 선택됐고, 37건 중 32건이 확신도 "상"이었다. 원인은 (1) user 프롬프트의 "건수 제한 없이
# 모두 선택, 관련 기사를 놓치지 마세요"가 system 프롬프트의 "애매하면 제외"를 압도했고
# (2) "선택할지"를 한 줄로 답하게 하니 먼저 고르고 이유를 끼워 맞추는 패턴이 됐기 때문.
# → GPT에게는 주체/주제/형식/관련도 4개 축으로 분류만 시키고, 포함 여부는 아래
#   _decide_selection()이 결정론적으로 정한다. 기준을 바꾸고 싶으면 이 블록만 고치면 된다.
# ─────────────────────────────────────────────
SCOPE_GROUPS_TEXT = "삼성·SK·현대차·LG·롯데·한화·GS·HD현대·신세계·CJ"

SUBJECT_LABELS = {
    "A": "범위 내 기업 (10대 그룹 계열사 / 민간 금융사: 은행·보험·증권·카드·금융지주·캐피탈 / 글로벌 빅테크)",
    "B": "정부·국회·법원·노동위원회·노사단체·경제단체가 '민간 기업 전체'에 적용되는 법·판결·지침을 만들거나 바꾸는 경우만",
    "C": "공공기관·지자체(시·도·군·구, 도지사·시장)·군·경찰·공기업·국책은행·농협·공무원 자체의 일 (정부 부처의 예산·사업·육성책 포함)",
    "D": "그 외 기업(중소·중견·10대 그룹 밖 대기업·해외 일반기업)·개인",
}
TOPIC_LABELS = {
    "T1": "노동법·판례·행정해석 (기업에 적용되는 법 개정·입법·판결·고용노동부 지침)",
    "T2": "인사제도 (평가·보상·성과급·승진·직급·근무제도·정년·복리후생 제도 변화)",
    "T3": "임원인사·조직개편·지배구조 (임원 선임·인사발령·조직 신설/통폐합·CEO 승계 절차)",
    "T4": "노사·임단협·채용동향 (임금교섭·파업·노조·희망퇴직·채용 규모/방식 변화)",
    "T5": "AX·일하는 방식 변화 (AI 전환에 따른 업무방식·조직운영·인력 운용 변화)",
    "X":  "해당 없음 (HR이 기사의 핵심이 아님 — 실적·투자·M&A·기술·제품·사고·상생·사회공헌 등)",
}
FORMAT_LABELS = {
    "F1": "사실 보도",
    "F2": "사설·칼럼·기고·전문가 제언",
    "F3": "인터뷰·인물 소개",
    "F4": "행사·포럼·교육 수료·공모·모집·수상·홍보성 보도자료",
}

# 관련도 점수 기준 (포함 임계값은 SELECT_MIN_SCORE, 하한 보충 대상은 RESERVE_MIN_SCORE)
SELECT_MIN_SCORE = 4
RESERVE_MIN_SCORE = 3

# 하한 보충·대체 수집 후보 표시. step1이 예비순위를 매기고 step2가 본문 실패분 대체에 쓴다.
RESERVE_FLAG_COL = "보충후보"
RESERVE_RANK_COL = "예비순위"
CLASS_COL = "분류"
SCORE_COL = "관련도"

# 오피니언 사전 제외 (GPT 호출 전, 결정론적):
# - 네이버 뉴스 URL의 sid=110은 '오피니언' 섹션 (2026-11-12 실데이터: 한겨레 사설이 sid=110)
# - 제목 말머리 [사설]/[칼럼]/[기고]/[시론]/[기자수첩] 등
OPINION_SID_RE = re.compile(r"[?&]sid=110\b")
OPINION_TITLE_RE = re.compile(
    r"^\s*[\[【<〈(]\s*(사설|칼럼|기고|시론|논단|데스크|기자수첩|오피니언|기자의 눈|특파원 칼럼|만물상|횡설수설|여적|천자칼럼|필동정담)")


# 지자체·공공 가드 (2026-11-12 2차): gpt-4o-mini 운영 실행에서 "경기도청 노조", "서울시 국장 임명",
# "정부·공공기관부터 호봉제"를 주체 B(정부)·민간적용 true·관련도 5로 분류해 선택된 사고가 있었다.
# 주체가 B로 분류됐는데 제목에 지자체/공공 표지가 있으면 결정론적으로 C 취급(제외)한다.
# A(범위 내 기업)로 분류된 기사에는 적용하지 않는다 — "삼성, 경기도 평택에 …" 같은 기업 기사 보호.
PUBLIC_SECTOR_RE = re.compile(
    r"(서울시|부산시|대구시|인천시|광주시|대전시|울산시|세종시|경기도|강원도|충북도|충남도|전북도|전남도|경북도|경남도|제주도"
    r"|[가-힣]{1,4}(시청|도청|군청|구청)|도지사|군수|구청장|시의회|도의회|교육청|공무원|공공기관|지방정부|지자체|공기업"
    r"|농협법|공무원법|경찰|소방|국방부|군\s)")


def is_public_sector_headline(headline: str) -> bool:
    return bool(PUBLIC_SECTOR_RE.search(str(headline or "")))


def is_opinion_article(headline: str, url: str) -> bool:
    return bool(OPINION_SID_RE.search(str(url or "")) or OPINION_TITLE_RE.search(str(headline or "")))


def _build_fewshot_prompt(today_headlines: List[str] | None = None) -> str:
    extra_good, extra_bad = _load_extra_fewshot_examples(today_headlines)
    if extra_good or extra_bad:
        log_info(f"📚 자동 누적 퓨샷 예시 반영: 좋은예시 +{len(extra_good)}건, 나쁜예시 +{len(extra_bad)}건"
                 + (" (오늘 후보 유사도 기반 선택)" if today_headlines else ""))

    good_examples = "\n".join(
        [f'  - 제목: "{h}"\n    → 선정 이유: {r}' for h, r in FEW_SHOT_GOOD + extra_good]
    )
    bad_examples = "\n".join(
        [f'  - 제목: "{h}"\n    → 제외 이유: {r}' for h, r in FEW_SHOT_BAD + extra_bad]
    )
    subjects = "\n".join(f"  {k}: {v}" for k, v in SUBJECT_LABELS.items())
    topics = "\n".join(f"  {k}: {v}" for k, v in TOPIC_LABELS.items())
    formats = "\n".join(f"  {k}: {v}" for k, v in FORMAT_LABELS.items())
    return f"""당신은 삼성화재 HR Analytics Center의 수석 HR 애널리스트입니다.
독자는 금융권·대기업의 HR 실무자입니다. 각 기사를 아래 4개 축으로 '분류'만 하세요.
포함/제외 결정은 당신이 하지 않습니다 — 분류가 정확할수록 좋은 뉴스레터가 됩니다.

[축1] 주체 — 기사에서 '변화를 만든 주체'가 누구인가 (언급만 된 회사가 아님)
{subjects}
  · 10대 그룹 = {SCOPE_GROUPS_TEXT} (계열사 포함). 그 밖의 기업은 업종·규모 무관 D.
  · 해외 일반기업(항공사·제조사 등)은 D, 글로벌 빅테크(오픈AI·구글·MS·애플·메타·아마존·엔비디아·앤스로픽)는 A.

[축2] 주제 — 기사의 '핵심'이 무엇인가. 곁가지로 HR 단어가 나오는 것은 X.
{topics}
  · 실적 기사에 "조직개편 시행" 한 줄, 투자 기사에 "인재 양성" 한 줄 → X
  · 과징금·제재·소송·사고(중대재해 '발생' 보도 자체)·주가·M&A·기술 협력 → X

[축3] 형식
{formats}

[축4] 관련도 (금융권·대기업 HR 실무자가 '꼭 알아야 하는가', 1~5)
  5: 범위 내 주체의 확정된 인사·제도·노사 결정, 또는 기업에 바로 적용되는 법·판결·지침의 확정
  4: 범위 내 주체의 구체적 HR 움직임(추진·검토·협상 진행), 실무 시사점이 분명함
  3: HR 관련성은 있으나 동향·전망·논의 수준이거나 시사점이 간접적
  2: HR이 곁가지
  1: 무관

[민간적용] 주체가 B(정부 등)일 때만 의미: 그 법·판결·정책이 민간 기업의 인사·노무에 '직접' 적용되면 true.
  공무원·군·공공기관 대상이거나, 정부 내부 예산·조직·인력 이야기면 false.
  농협법·공무원법·특정 기관 설치법처럼 특정 기관에만 적용되는 법도 false. 정부의 산업 육성·지원 사업도 false.
  주체가 B이면 주제는 T1(법·판결·지침)·T2(민간 인사제도에 적용되는 제도)·T3(금융사 지배구조 규제 등) 또는 X만 고르세요.

[핵심여부 c] 기사의 '중심 내용'이 HR(인사·노무·조직·보상·노사·채용·일하는 방식)이면 true, 아니면 false.
  reason에 "HR과 관련성이 낮다/곁가지"라고 쓸 기사라면 반드시 c=false, t=X로 하세요 (서로 모순 금지).

[판단의 결을 보여주는 참고 예시 — 예시와 위 분류 기준이 충돌하면 기준이 우선]
✅ 선정된 예시
{good_examples}

❌ 제외된 예시
{bad_examples}
"""


def _parse_classification(item: dict):
    """GPT JSON 항목 하나를 검증·정규화. 형식이 틀리면 None (해당 기사는 미선택 처리)."""
    try:
        s = str(item.get("s", "")).strip().upper()
        t = str(item.get("t", "")).strip().upper()
        f = str(item.get("f", "")).strip().upper()
        score = int(item.get("score"))
    except (TypeError, ValueError):
        return None
    if s not in SUBJECT_LABELS or t not in TOPIC_LABELS or f not in FORMAT_LABELS or not (1 <= score <= 5):
        return None
    private = item.get("p")
    private = private is True or str(private).strip().lower() == "true"
    core = item.get("c")
    if core is None:  # 필드 누락 시 보수적으로: 관련도 4 이상만 핵심으로 인정 (하한 보충 대상에서 빠짐)
        core = score >= SELECT_MIN_SCORE
    else:
        core = core is True or str(core).strip().lower() == "true"
    reason = str(item.get("reason", "")).strip().replace("\n", " ")
    return {"s": s, "t": t, "f": f, "p": private, "c": core, "score": score, "reason": reason}


def _classify_batch(batch_df: pd.DataFrame, system_prompt: str) -> dict:
    """배치 단위 분류 → {원본인덱스: 분류dict}. JSON 출력 모드만 사용 (자유 텍스트 줄 파싱은
    형식 이탈로 0건 파싱 사고가 있었음). 응답에서 빠진 기사는 결과에 없음(=미선택)."""
    pos_to_idx = list(batch_df.index)
    lines = []
    for pos, (_, row) in enumerate(batch_df.iterrows()):
        headline = str(row.get("헤드라인", ""))[:90]
        summary = str(row.get("네이버요약", ""))[:250]
        media = str(row.get("매체명", ""))
        lines.append(f"{pos + 1}. [{media}] 제목: {headline}\n   요약: {summary}")

    user_prompt = (
        f"아래 {len(pos_to_idx)}건을 빠짐없이 모두 분류하세요. 제목만 보지 말고 요약까지 함께 보세요.\n"
        "reason에는 '주체가 누구이고 핵심이 무엇인지'를 한 줄로 구체적으로 쓰세요 "
        "(\"인사 및 조직 변화와 관련됨\" 같은 일반론 금지).\n\n"
        + "\n".join(lines)
        + "\n\n반드시 JSON으로만 출력:\n"
        + '{"items": [{"n": 1, "s": "A", "t": "T3", "f": "F1", "p": false, "c": true, "score": 4, "reason": "한 줄"}, ...]}'
    )

    for attempt in range(2):
        try:
            response = _get_client().chat.completions.create(
                model=SELECTION_GPT_MODEL,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0,
                response_format={"type": "json_object"},
                timeout=120,
            )
            data = json.loads(response.choices[0].message.content.strip())
            result = {}
            for item in data.get("items", []):
                try:
                    pos = int(item.get("n")) - 1
                except (TypeError, ValueError):
                    continue
                if not (0 <= pos < len(pos_to_idx)):
                    continue
                parsed = _parse_classification(item)
                if parsed:
                    result[pos_to_idx[pos]] = parsed
            missing = len(pos_to_idx) - len(result)
            if missing:
                log_info(f"  ℹ️ 분류 응답 누락/형식오류 {missing}건 (해당 기사는 미선택 처리)")
            return result
        except Exception as e:
            if attempt < 1:
                log_info(f"  ⏳ 분류 재시도 ({type(e).__name__})")
                time.sleep(2)
            else:
                log_error(f"⚠️ GPT 분류 배치 실패: {e}")
    return {}


def _decide_selection(c: dict, headline: str = "") -> str:
    """분류 → "select" / "reserve"(하한 보충·대체 후보) / "exclude". 기준은 이 함수 하나에만 있다."""
    if c["f"] != "F1" or c["t"] == "X" or not c.get("c", True):
        return "exclude"
    if c["s"] == "B":
        # 정부·법원 주체는 민간에 적용되는 법·판결(T1)·인사제도(T2)·지배구조(T3, 예: 금융지주 회장 연임 요건)만.
        # 노사·채용(T4)·AX(T5)는 정부의 지원사업·육성책인 경우가 대부분이라 제외(11/12 '중기부 AI 스타트업 육성').
        # 지자체·공공 표지가 제목에 있으면 제외.
        if not c["p"] or c["t"] not in ("T1", "T2", "T3") or is_public_sector_headline(headline):
            return "exclude"
    elif c["s"] != "A":  # C(공공·지자체·군) / D(범위 밖 기업·개인)
        return "exclude"
    if c["score"] >= SELECT_MIN_SCORE:
        return "select"
    if c["score"] >= RESERVE_MIN_SCORE:
        return "reserve"
    return "exclude"


def _exclude_key(c: dict, headline: str = "") -> str:
    if c["f"] != "F1":
        return "형식(사설·인터뷰·행사)"
    if c["t"] == "X" or not c.get("c", True):
        return "HR핵심아님"
    if c["s"] in ("C", "D"):
        return "주체범위밖"
    if c["s"] == "B":
        if is_public_sector_headline(headline):
            return "지자체·공공(제목 표지)"
        if not c["p"]:
            return "민간적용아님"
        if c["t"] not in ("T1", "T2", "T3"):
            return "정부주체·지원사업류"
    return "관련도낮음"


def _class_label(c: dict) -> str:
    return (f"{c['s']}/{c['t']}/{c['f']}/{c['score']}" + ("/민간적용" if c["s"] == "B" and c["p"] else "")
            + ("" if c.get("c", True) else "/비핵심"))



# 의심 쌍 추출 임계값. 기존 1단계 TF-IDF(0.5)가 놓친 근접 중복까지 후보로 올리기 위해
# 더 낮게 잡는다 — 여기서 넓게 건지고 실제 판정은 GPT가 쌍 단위로 하므로 과잉 제거 위험이 낮다.
# 실측(같은 사건 3건 + 무관 2건): 같은 사건 0.26~0.44 vs 무관 0.009 — 25배 이상 벌어져 0.25면 안전.
PAIR_SUSPECT_THRESHOLD = 0.25
MAX_SUSPECT_PAIRS = 100  # 한 번의 판정 호출에 넣을 쌍 상한 (유사도 높은 순) — 2026-11-12 60→100

# 임베딩 기반 의심 쌍 (2026-11-12 추가): 같은 발표를 다룬 기사인데 제목 표현이 완전히 다른
# 경우(예: "당정 은행지주CEO 연임요건 강화" / "금융지주 회장 연임 문턱 높인다" /
# "은행지주 회장 장기집권 제동" / "찬성률 90%, 견제 효과 있나?" — 4건 모두 최종 잔존)를
# char n-gram TF-IDF는 못 잡는다. 기사마다 의미상 가장 가까운 이웃 EMBED_NEIGHBORS개를
# 의심 쌍으로 추가한다 — 판정은 어차피 GPT가 쌍 단위로 하므로 넓게 건져도 과잉 제거 위험이 낮다.
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL") or "text-embedding-3-small"
EMBED_NEIGHBORS = 3
EMBED_MIN_SIM = 0.45  # 이웃이라도 이보다 낮으면 무관한 기사로 보고 쌍에서 제외 (보수적 하한)


def _embedding_suspect_pairs(texts: list) -> dict:
    """{(i, j): 유사도} — i<j. 실패 시 빈 dict (TF-IDF 쌍만으로 계속 진행)."""
    if len(texts) < 2:
        return {}
    try:
        resp = _get_client().embeddings.create(model=EMBEDDING_MODEL, input=texts, timeout=60)
        vecs = np.array([d.embedding for d in resp.data], dtype=float)
        vecs /= np.linalg.norm(vecs, axis=1, keepdims=True) + 1e-12
        sim = vecs @ vecs.T
    except Exception as e:
        log_error(f"⚠️ 임베딩 의심 쌍 추출 실패({type(e).__name__}: {e}) → TF-IDF 쌍만 사용")
        return {}
    pairs = {}
    for i in range(len(texts)):
        order = np.argsort(-sim[i])
        picked = 0
        for j in order:
            if j == i:
                continue
            if sim[i][j] < EMBED_MIN_SIM or picked >= EMBED_NEIGHBORS:
                break
            a, b = (i, int(j)) if i < j else (int(j), i)
            pairs[(a, b)] = max(pairs.get((a, b), 0.0), float(sim[i][j]))
            picked += 1
    return pairs


def _find_suspect_pairs(df_selected: pd.DataFrame) -> list:
    """헤드라인+요약을 합친 텍스트로 TF-IDF 유사도를 재서 '같은 사건 의심 쌍'을 추출.
    반환: [(위치i, 위치j, 유사도), ...] 유사도 내림차순. 실패 시 빈 리스트."""
    texts = []
    for _, row in df_selected.iterrows():
        # 헤드라인만 보면 표현이 다른 같은 사건을 놓치므로 요약까지 합쳐서 비교
        combined = f"{row.get('헤드라인', '')} {str(row.get('네이버요약', ''))[:200]}"
        texts.append(re.sub(r"[\s\W]+", "", combined))

    try:
        # use_idf=False: 후보가 수십 건 규모라 IDF 가중치가 오히려 "같은 사건"의 공통 단어
        # (카카오·파업 등)를 흔하다는 이유로 깎아내려 유사도를 떨어뜨린다.
        # 실측: 같은 사건 3건이 idf=True에서 0.15~0.29 → False에서 0.26~0.44로 분리가 명확해짐.
        vectorizer = TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4), use_idf=False)
        matrix = vectorizer.fit_transform(texts)
        sim = (matrix @ matrix.T).toarray()
    except Exception as e:
        log_error(f"⚠️ 의심 쌍 추출 실패({e}) → 중복 재검증 생략")
        return []

    pair_scores = {}
    for i in range(len(texts)):
        for j in range(i + 1, len(texts)):
            if sim[i][j] >= PAIR_SUSPECT_THRESHOLD:
                pair_scores[(i, j)] = float(sim[i][j])
    tfidf_count = len(pair_scores)

    # 임베딩 이웃 쌍 추가 (표현이 다른 같은 사건 대비). 정렬 점수는 두 방식 중 큰 값.
    raw_texts = [f"{row.get('헤드라인', '')} {str(row.get('네이버요약', ''))[:200]}"
                 for _, row in df_selected.iterrows()]
    for key, v in _embedding_suspect_pairs(raw_texts).items():
        pair_scores[key] = max(pair_scores.get(key, 0.0), v)
    if len(pair_scores) > tfidf_count:
        log_info(f"  🔎 의심 쌍: TF-IDF {tfidf_count}건 + 임베딩 추가 {len(pair_scores) - tfidf_count}건")

    pairs = [(i, j, v) for (i, j), v in pair_scores.items()]
    pairs.sort(key=lambda p: p[2], reverse=True)
    if len(pairs) > MAX_SUSPECT_PAIRS:
        # 상한을 넘으면 유사도 높은 순으로 자른다 — 조용히 누락되지 않게 로그로 남김
        log_info(f"  ℹ️ 의심 쌍 {len(pairs)}건 중 유사도 상위 {MAX_SUSPECT_PAIRS}건만 판정 "
                 f"(나머지는 이번 회차 검증 대상에서 제외)")
        pairs = pairs[:MAX_SUSPECT_PAIRS]
    return pairs


def _judge_duplicate_pairs(df_selected: pd.DataFrame, pairs: list) -> set:
    """의심 쌍만 GPT에게 '같은 사건인가'를 쌍 단위로 물어본다.
    반환: 같은 사건으로 판정된 (위치i, 위치j) 쌍 set. 실패 시 빈 set(= 아무것도 제거 안 함).

    쌍 단위로 묻는 이유: 리스트 전체를 주고 "중복 그룹을 다 찾아라"는 조합 문제라 LLM이
    자주 놓쳤다(2026-08-14 사용자 지적 — 최종 29건에 중복 잔존). 쌍 단위 예/아니오는
    훨씬 정확하고, 대상이 수십 쌍뿐이라 gpt-4o를 써도 비용이 미미하다."""
    if not pairs:
        return set()

    lines = []
    for n, (i, j, _) in enumerate(pairs, 1):
        a, b = df_selected.iloc[i], df_selected.iloc[j]
        lines.append(
            f"{n}.\n"
            f"  A: {str(a.get('헤드라인',''))[:80]} | {str(a.get('네이버요약',''))[:120]}\n"
            f"  B: {str(b.get('헤드라인',''))[:80]} | {str(b.get('네이버요약',''))[:120]}"
        )

    user_prompt = (
        "아래 각 쌍(A, B)이 '동일한 사건·동일한 발표'를 다룬 중복 기사인지 판정하세요.\n\n"
        "[판정 기준]\n"
        "- 같은 사건을 다른 매체가 보도한 것 → 중복(true)\n"
        "- 같은 회사라도 사안이 다르면 → 별개(false)\n"
        "  예: '삼성 노조 파업' vs '삼성 공장 투자' = 별개\n"
        "- 같은 주제·업계 동향이지만 구체적 사건이 다르면 → 별개(false)\n"
        "  예: 'A사 정년연장 도입' vs 'B사 정년연장 검토' = 별개\n"
        "- 후속 보도라도 같은 발표를 반복 전달하면 → 중복(true)\n"
        "- 같은 발표·사건에 대한 해설·분석·평가·반응 기사도 → 중복(true)\n"
        "  예: '금융지주 회장 연임 요건 강화 발표' vs '연임 요건 강화, 견제 효과 있나' = 중복\n\n"
        + "\n".join(lines)
        + "\n\n"
        '반드시 JSON만 출력: {"results": [{"pair": 1, "same": true}, {"pair": 2, "same": false}, ...]}\n'
        "모든 쌍에 대해 빠짐없이 판정하세요."
    )

    for attempt in range(2):
        try:
            response = _get_client().chat.completions.create(
                model=SELECTION_GPT_MODEL,
                messages=[
                    {"role": "system", "content": "당신은 뉴스 중복 판정 전문가입니다. 두 기사가 같은 사건을 다루는지만 정확히 판정합니다."},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0,
                response_format={"type": "json_object"},
                timeout=60,
            )
            data = json.loads(response.choices[0].message.content.strip())
            same_pairs = set()
            for item in data.get("results", []):
                n = item.get("pair")
                if isinstance(n, int) and 1 <= n <= len(pairs) and item.get("same") is True:
                    i, j, _ = pairs[n - 1]
                    same_pairs.add((i, j))
            return same_pairs
        except Exception as e:
            if attempt < 1:
                time.sleep(2)
            else:
                log_error(f"⚠️ 중복 쌍 판정 실패: {e} → 중복 제거 없이 전체 유지")
    return set()


def _dedup_selected(df_selected: pd.DataFrame, protected_idx: set | None = None) -> set:
    """선별된 기사들에서 배치 경계를 넘는 같은 사건 중복을 정리 (2026-08-14 재설계).

    3단계로 나눠 각 단계가 잘하는 일만 시킨다:
      1) 결정론적 후보 좁히기 — 헤드라인+요약 TF-IDF로 '의심 쌍'만 추출
      2) GPT 쌍 단위 판정 — 리스트 전체 그룹핑(조합 문제) 대신 예/아니오
      3) 결정론적 대표 선정 — 같은 사건이면 MEDIA_PRIORITY_MAP 점수가 높은 매체를 남김
         (기존에는 프롬프트로 '종합일간지 우선'을 부탁만 해서 보장이 안 됐음)

    반환: 최종 유지할 원본 인덱스 set (어느 단계가 실패해도 전체 유지 = 안전한 폴백)

    protected_idx(2026-11-12): 웹앱 '추가 수집' 시 사람이 이미 골라둔 기사. 같은 사건 묶음에
    보호 기사가 있으면 보호 기사를 대표로 남기고 새 기사만 제거한다 (보호 기사끼리는 제거 안 함).
    """
    protected_idx = set(protected_idx or [])
    if len(df_selected) <= 1:
        return set(df_selected.index)

    pairs = _find_suspect_pairs(df_selected)
    if not pairs:
        log_info("  🔁 중복 재검증: 의심 쌍 없음")
        return set(df_selected.index)

    log_info(f"  🔁 중복 재검증: 의심 쌍 {len(pairs)}건 판정 요청 ({SELECTION_GPT_MODEL})")
    same_pairs = _judge_duplicate_pairs(df_selected, pairs)
    if not same_pairs:
        log_info("  🔁 중복 재검증: 같은 사건으로 판정된 쌍 없음")
        return set(df_selected.index)

    # 같은 사건 쌍들을 연결해 그룹으로 묶는다 (A=B, B=C면 A·B·C가 한 그룹)
    parent = list(range(len(df_selected)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i, j in same_pairs:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[max(ri, rj)] = min(ri, rj)

    groups = {}
    for pos in range(len(df_selected)):
        groups.setdefault(find(pos), []).append(pos)

    pos_to_idx = list(df_selected.index)
    remove_idx = set()
    for members in groups.values():
        if len(members) < 2:
            continue
        # 대표 = 보호 기사 우선 → 매체 우선순위 점수 최고 (동점이면 원래 순서가 앞선 것)
        best = max(members, key=lambda p: (
            pos_to_idx[p] in protected_idx,
            MEDIA_PRIORITY_MAP.get(str(df_selected.iloc[p].get("매체명", "")), 0), -p
        ))
        kept_media = str(df_selected.iloc[best].get("매체명", ""))
        kept_head = str(df_selected.iloc[best].get("헤드라인", ""))[:40]
        for p in members:
            if p != best and pos_to_idx[p] not in protected_idx:
                remove_idx.add(pos_to_idx[p])
                log_info(f"    ↳ 중복 제거: [{df_selected.iloc[p].get('매체명','')}] "
                         f"{str(df_selected.iloc[p].get('헤드라인',''))[:40]} "
                         f"(대표 유지: [{kept_media}] {kept_head})")

    # 안전장치: 절반 넘게 제거하려 하면 과잉으로 보고 무시 (기존 정책 유지)
    if len(remove_idx) > len(df_selected) // 2:
        log_error(f"⚠️ 중복 재검증 과잉({len(remove_idx)}건 제거 시도) → 전체 유지")
        return set(df_selected.index)

    log_info(f"  🔁 중복 재검증 완료: {len(remove_idx)}건 제거 (매체 우선순위로 대표 선정)")
    keep_idx = set(df_selected.index) - remove_idx
    return keep_idx if keep_idx else set(df_selected.index)


def select_top30_with_gpt(df: pd.DataFrame, batch_size: int = 40,
                           min_selected: int | None = None) -> pd.DataFrame:
    """후보 전체를 분류하고 규칙으로 선별. 반환 df의 컬럼:
    최종선택(V) / 선정이유 / 확신도(상·중·하) / 분류(주체/주제/형식/관련도) / 관련도 / 보충후보(Y) / GPT추천.
    min_selected: 하한 건수. 선택이 이보다 적으면 보충후보(관련도 3) 중 상위로 채운다."""
    from utils.pipeline_config import MIN_SELECTED
    if min_selected is None:
        min_selected = MIN_SELECTED
    if df.empty:
        return df

    candidates = df.copy().reset_index(drop=True)
    for col in ["최종선택", "선정이유", "확신도", CLASS_COL, RESERVE_FLAG_COL]:
        candidates[col] = ""
    candidates[SCORE_COL] = 0

    # 0차: 오피니언(사설·칼럼·기고) 결정론적 사전 제외 — GPT 비용도 절감
    opinion_mask = candidates.apply(
        lambda r: is_opinion_article(r.get("헤드라인", ""), r.get("URL", "")), axis=1).astype(bool)
    if opinion_mask.any():
        candidates.loc[opinion_mask, CLASS_COL] = "사전제외:오피니언"
        candidates.loc[opinion_mask, "선정이유"] = "사설·칼럼·기고 등 오피니언 (URL 섹션/말머리로 사전 제외)"
        log_info(f"🧹 오피니언 사전 제외: {int(opinion_mask.sum())}건")
    targets = candidates[~opinion_mask]

    system_prompt = _build_fewshot_prompt(today_headlines=targets["헤드라인"].fillna("").astype(str).tolist())

    # 1차: 배치 분류
    classified = {}
    for start in range(0, len(targets), batch_size):
        classified.update(_classify_batch(targets.iloc[start:start + batch_size], system_prompt))
    log_info(f"  배치 분류 완료: {len(classified)}건 / 대상 {len(targets)}건")

    if not classified and len(targets) > 0:
        # 분류가 통째로 실패(API 장애 등)한 경우에만 폴백 — 빈 메일보다는 낫다
        log_error("⚠️ GPT 분류 0건 → 폴백 실행 (매체 우선순위 상위 30건)")
        score = candidates["매체명"].map(MEDIA_PRIORITY_MAP).fillna(0)
        top_idx = score[~opinion_mask].nlargest(30).index
        candidates.loc[top_idx, "최종선택"] = "V"
        candidates.loc[top_idx, "선정이유"] = "자동 선별 (폴백)"
        candidates["GPT추천"] = candidates["최종선택"]
        return candidates

    # 2차: 규칙 적용
    decisions = {"select": 0, "reserve": 0, "exclude": 0}
    excl_reasons = {}
    for idx, c in classified.items():
        headline = str(candidates.at[idx, "헤드라인"])
        decision = _decide_selection(c, headline)
        decisions[decision] += 1
        candidates.at[idx, CLASS_COL] = _class_label(c)
        candidates.at[idx, SCORE_COL] = c["score"]
        candidates.at[idx, "선정이유"] = c["reason"]
        if decision == "select":
            candidates.at[idx, "최종선택"] = "V"
            candidates.at[idx, "확신도"] = "상" if c["score"] >= 5 else "중"
        elif decision == "reserve":
            candidates.at[idx, RESERVE_FLAG_COL] = "Y"
        else:
            key = _exclude_key(c, headline)
            excl_reasons[key] = excl_reasons.get(key, 0) + 1
    log_info(f"  규칙 적용: 선택 {decisions['select']} / 보충후보 {decisions['reserve']} / 제외 {decisions['exclude']} "
             f"(제외 사유: {', '.join(f'{k} {v}' for k, v in sorted(excl_reasons.items(), key=lambda x: -x[1]))})")

    def _sel_mask():
        return candidates["최종선택"] == "V"

    def _fill_floor():
        need = min_selected - int(_sel_mask().sum())
        if need <= 0:
            return 0
        pool = candidates[(candidates[RESERVE_FLAG_COL] == "Y") & ~_sel_mask()].copy()
        if pool.empty:
            return 0
        pool["_m"] = pool["매체명"].map(MEDIA_PRIORITY_MAP).fillna(0)
        pick = pool.sort_values([SCORE_COL, "_m"], ascending=False).index[:need]
        candidates.loc[pick, "최종선택"] = "V"
        candidates.loc[pick, "확신도"] = "하"
        candidates.loc[pick, RESERVE_FLAG_COL] = ""
        candidates.loc[pick, "선정이유"] = candidates.loc[pick, "선정이유"].astype(str) + " (하한 보충)"
        return len(pick)

    # 3차: 하한 보충 → 중복 정리 (중복 정리로 다시 하한 미달이면 한 번 더)
    for _ in range(2):
        added = _fill_floor()
        if added:
            log_info(f"  ⬆️ 하한 보충({min_selected}건 기준): 관련도 3 후보 {added}건 추가")
        sel_idx = candidates.index[_sel_mask()].tolist()
        removed = []
        if len(sel_idx) > 1:
            keep_idx = _dedup_selected(candidates.loc[sel_idx])
            removed = [i for i in sel_idx if i not in keep_idx]
            if removed:
                candidates.loc[removed, "최종선택"] = ""
                candidates.loc[removed, "확신도"] = ""
                candidates.loc[removed, RESERVE_FLAG_COL] = ""  # 중복분은 대체 후보로도 쓰지 않음
                candidates.loc[removed, "선정이유"] = (candidates.loc[removed, "선정이유"].astype(str)
                                                     + " (같은 사건 중복 제거)")
                log_info(f"  2차 중복 정리: {len(sel_idx)}건 → {len(keep_idx)}건 (중복 {len(removed)}건 제거)")
        if not removed or int(_sel_mask().sum()) >= min_selected:
            break

    sel_df = candidates[_sel_mask()]
    log_info(f"✅ GPT 선별 완료: {len(sel_df)}건 선택 / 전체 {len(candidates)}건 유지")
    if len(sel_df):
        topic_counts = sel_df[CLASS_COL].astype(str).str.split("/").str[1].value_counts().to_dict()
        log_info(f"  주제 분포: {topic_counts}")
        log_info("📋 최종 선정 기사 목록:")
        for n, (_, row) in enumerate(sel_df.iterrows(), 1):
            log_info(f"  {n}. [{row.get('매체명','')}] {str(row.get('헤드라인',''))[:50]} "
                     f"| {row.get(CLASS_COL,'')} | {row.get('선정이유','')}")
    # GPT추천: 사람이 웹앱에서 고치기 전의 원래 추천 스냅샷 (선별품질로그·퓨샷 bad 판정 기준)
    candidates["GPT추천"] = candidates["최종선택"]
    return candidates.reset_index(drop=True)


# ─────────────────────────────────────────────
# 승인 완료 후: 사람의 최종 선택/제외 결정에 대한 사유 분석
# - Job1(수집) 단계에서는 선택된 것만 이유가 남음 (안정성 위해 되돌린 방식)
# - Job2(발송) 단계에서 사람이 최종 확정한 뒤, 이유가 비어있는 행만 GPT가 짧게 분석해서 채움
#   (사람이 추가로 선택한 것 / GPT 추천이었지만 최종 제외된 것 등)
# - JSON 출력 모드만 사용 — 자유 텍스트 줄 파싱 방식에서 실제 사고(형식 이탈→파싱 0건)가
#   있었던 것을 교훈으로, 이 함수는 처음부터 구조화 출력만 쓴다.
# ─────────────────────────────────────────────
DECISION_EXPLAIN_SYSTEM_PROMPT = """당신은 삼성화재 HR Analytics Center의 HR 애널리스트입니다.
다음 뉴스가 오늘 최종적으로 "선택"되었는지 "제외"되었는지가 각각 주어집니다. 아래 HR 뉴스
선별 기준을 참고해서, 그 최종 결정이 왜 타당한지 한 줄로 설명하세요.

[선별 기준 (2026-11-12 개편)]
범위: 10대 그룹(삼성·SK·현대차·LG·롯데·한화·GS·HD현대·신세계·CJ) / 민간 금융사 / 글로벌 빅테크,
      또는 민간 기업에 직접 적용되는 정부·국회·법원의 법·판결·지침
핵심 주제(기사의 중심이어야 함):
  T1 노동법·판례·행정해석 / T2 인사제도(평가·보상·근무) / T3 임원인사·조직개편·지배구조 /
  T4 노사·임단협·채용동향 / T5 AX·일하는 방식 변화
제외: 범위 밖 기업, 공공기관·지자체·군, 사설·칼럼·인터뷰, 행사·홍보·모집, HR이 곁가지인 기사

선택된 기사면 어떤 주제(T1~T5)에 해당하는지, 제외된 기사면 왜 범위·주제에 해당하지
않는지(범위 밖 기업/공공기관/광고성/칼럼체 등)를 이유에 명시하세요.

반드시 JSON으로만 출력 (다른 텍스트 없이): {"items": [{"number": 1, "reason": "한 줄 설명"}, ...]}
"""


def explain_final_decisions(df: pd.DataFrame, selected_col: str = "최종선택",
                              headline_col: str = "헤드라인", summary_col: str = "네이버요약",
                              reason_col: str = "선정이유", batch_size: int = 40) -> pd.DataFrame:
    """승인 완료 후(Job2), 이유가 비어있는 행만 GPT-4o-mini가 최종 선택/제외 결정의
    이유를 짧게 채운다. 이미 이유가 있는 행(수집 단계에서 GPT가 남긴 것)은 건드리지 않음."""
    out = df.copy()
    if reason_col not in out.columns:
        out[reason_col] = ""
    # 시트에서 읽어온 빈 컬럼은 float64(all-NaN)라 문자열 대입 시 TypeError가 난다
    # (summarize_selected_articles와 동일한 방어 — 2026-08-14 발송 실패 재발 방지)
    out[reason_col] = out[reason_col].fillna("").astype(object)
    needs_mask = out[reason_col].astype(str).str.strip() == ""
    to_process = out.index[needs_mask].tolist()
    if not to_process:
        log_info("📝 최종 결정 사유: 모든 행에 이미 이유가 있어 분석을 건너뜁니다.")
        return out

    filled = 0
    for start in range(0, len(to_process), batch_size):
        batch_idx = to_process[start:start + batch_size]
        lines = []
        for pos, idx in enumerate(batch_idx, 1):
            row = out.loc[idx]
            headline = str(row.get(headline_col, ""))[:80]
            summary = clean_cell(row.get(summary_col, ""))[:150]
            status = "선택됨" if str(row.get(selected_col, "")).strip() == "V" else "제외됨"
            lines.append(f"{pos}. [{status}] 제목: {headline} | 요약: {summary}")

        user_prompt = "아래 기사들의 최종 결정이 왜 타당한지 한 줄씩 설명하세요:\n\n" + "\n".join(lines)

        try:
            response = _get_client().chat.completions.create(
                model="gpt-4o-mini",
                messages=[
                    {"role": "system", "content": DECISION_EXPLAIN_SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0,
                response_format={"type": "json_object"},
                timeout=30,
            )
            data = json.loads(response.choices[0].message.content.strip())
            for item in data.get("items", []):
                pos = item.get("number")
                if isinstance(pos, int) and 1 <= pos <= len(batch_idx):
                    idx = batch_idx[pos - 1]
                    reason = str(item.get("reason", "")).strip()
                    if reason:
                        out.at[idx, reason_col] = reason
                        filled += 1
        except Exception as e:
            log_error(f"⚠️ 최종 결정 사유 분석 실패(이 배치는 건너뜀, 이유는 비워둔 채 진행): {e}")
            continue

    log_info(f"📝 최종 결정 사유 분석: {filled}/{len(to_process)}건 채움")
    return out


# ─────────────────────────────────────────────
# 2차 랭킹: 선별된 후보(최대 MAX_SELECTED건) 안에서 "오늘의 핵심 Top N" 우선순위 부여
# - 목적: 사람이 승인 페이지에서 뭐부터 봐야 하는지 힌트 + "GPT 1순위 vs 사람의 실제 선택"
#   일치율을 몇 주간 관찰해 나중에 자동화 판단의 근거로 쓰기 위함
# - 순수 additive: 실패해도 우선순위 컬럼만 비고 기존 선별/승인/발송 흐름은 그대로
# - explain_final_decisions와 같은 이유로 JSON 출력 모드만 사용
# ─────────────────────────────────────────────
RANKING_SYSTEM_PROMPT = """당신은 삼성화재 HR Analytics Center의 HR 애널리스트입니다.
오늘 선별된 HR 뉴스 후보 목록이 주어집니다. 이 중 HR 임원 보고용 데일리 뉴스레터에
반드시 들어가야 할 가장 중요한 기사를 우선순위 순으로 최대 {top_n}건 고르세요.

우선순위 판단 기준 (중요한 순):
1. 삼성 그룹/금융계열사에 직접 영향을 주는 이슈
2. 기업 전반에 적용되는 노동법·판결·행정해석의 실질적 변화
3. 금융권·10대 그룹의 인사/조직/보상/노사 관련 구체적 결정(발표·시행 확정)
4. 금융권·대기업의 AX·일하는 방식 변화 중 파급력이 큰 것
단순 동향/전망성 기사보다 확정된 결정·시행 소식을 우선하세요.

[균형] 순위 안에 아래 주제가 한쪽으로 쏠리지 않게 고루 담으세요 (해당 기사가 있을 때만):
  노동법·판례 / 인사제도 / 임원인사·조직개편 / 노사·채용 / AX·일하는 방식
  같은 주제의 비슷한 기사(예: 여러 회사의 임원인사 단신)가 순위를 독차지하지 않게 하세요.

반드시 JSON으로만 출력 (다른 텍스트 없이): {{"ranking": [기사번호, 기사번호, ...]}}
— 배열 순서가 곧 우선순위(첫 번째가 1순위). 최대 {top_n}건.
"""


def rank_top_priorities(df: pd.DataFrame, selected_col: str = "최종선택",
                         headline_col: str = "헤드라인", summary_col: str = "네이버요약",
                         priority_col: str = "우선순위", top_n: int = 15) -> pd.DataFrame:
    """최종선택=V인 후보들에 대해 GPT가 Top N 우선순위(1~N)를 매겨 priority_col에 기록.
    나머지 행(미선택 또는 순위 밖)은 빈 문자열. 실패 시 컬럼만 비운 채 df 그대로 반환."""
    out = df.copy()
    out[priority_col] = ""

    sel_mask = out[selected_col].astype(str).str.strip() == "V"
    sel_idx = out.index[sel_mask].tolist()
    if len(sel_idx) == 0:
        return out
    if len(sel_idx) <= 1:
        out.at[sel_idx[0], priority_col] = "1"
        return out

    lines = []
    for pos, idx in enumerate(sel_idx, 1):
        row = out.loc[idx]
        headline = str(row.get(headline_col, ""))[:80]
        summary = clean_cell(row.get(summary_col, ""))[:150]
        lines.append(f"{pos}. 제목: {headline} | 요약: {summary}")

    user_prompt = (
        f"아래 {len(sel_idx)}건의 후보 중 가장 중요한 기사를 우선순위 순으로 "
        f"최대 {min(top_n, len(sel_idx))}건 고르세요:\n\n" + "\n".join(lines)
    )

    try:
        response = _get_client().chat.completions.create(
            model=SELECTION_GPT_MODEL,
            messages=[
                {"role": "system", "content": RANKING_SYSTEM_PROMPT.format(top_n=top_n)},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0,
            response_format={"type": "json_object"},
            timeout=45,
        )
        data = json.loads(response.choices[0].message.content.strip())
        ranking = data.get("ranking", [])
        rank = 0
        seen = set()
        for num in ranking:
            if not isinstance(num, int) or not (1 <= num <= len(sel_idx)) or num in seen:
                continue
            seen.add(num)
            rank += 1
            if rank > top_n:
                break
            out.at[sel_idx[num - 1], priority_col] = str(rank)
        log_info(f"🏅 우선순위 랭킹 완료: 선택 {len(sel_idx)}건 중 Top {rank}건 순위 부여")
    except Exception as e:
        log_error(f"⚠️ 우선순위 랭킹 실패 (우선순위 없이 계속 진행): {e}")
    return out


# ─────────────────────────────────────────────
# 하위 호환: 기존 함수명 유지
# ─────────────────────────────────────────────
def deduplicate_news_with_gpt_twopass(df: pd.DataFrame, **kwargs) -> pd.DataFrame:
    return deduplicate_articles(df)


def analyze_articles_batch(df: pd.DataFrame, **kwargs) -> pd.DataFrame:
    result = select_top30_with_gpt(df)
    result["중요도"] = 5
    return result

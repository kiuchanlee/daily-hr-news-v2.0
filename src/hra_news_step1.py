# src/hra_news_step1.py
# 중복 제거(TF-IDF + 임베딩) → 퓨샷 GPT 최종 10건 선별

import os
import sys
import html
import pandas as pd
from utils.logger import log_info, log_error
from utils.file_manager import get_today_folder, get_today_filename
from utils.gpt_utils import deduplicate_articles, select_top30_with_gpt, rank_top_priorities, MEDIA_PRIORITY_MAP
from utils.selection_validator import check_novelty_vs_history, WARNING_PREFIX as NOVELTY_WARNING_PREFIX
from utils.pipeline_config import MAX_SELECTED

# 도메인 → 한글 언론사명 매핑
DOMAIN_TO_KOREAN = {
    "www.chosun.com":      "조선일보",
    "biz.chosun.com":      "조선비즈",
    "weekly.chosun.com":   "주간조선",
    "www.joins.com":       "중앙일보",
    "www.donga.com":       "동아일보",
    "weekly.donga.com":    "주간동아",
    "www.khan.co.kr":      "경향신문",
    "weekly.khan.co.kr":   "주간경향",
    "www.hani.co.kr":      "한겨레",
    "www.hankyung.com":    "한국경제",
    "magazine.hankyung.com": "매거진한경",
    "www.mk.co.kr":        "매일경제",
    "magazine.mk.co.kr":   "매경이코노미",
    "mbn.mk.co.kr":        "매일경제",
    "www.edaily.co.kr":    "이데일리",
    "www.mt.co.kr":        "머니투데이",
    "www.fnnews.com":      "파이낸셜뉴스",
    "www.hankookilbo.com": "한국일보",
    "view.asiae.co.kr":    "아시아경제",
    "news.heraldcorp.com": "헤럴드경제",
    "heraldcorp.com":      "헤럴드경제",
    "www.sisain.co.kr":    "시사인",
    "www.insnews.co.kr":   "한국보험신문",
    "www.insjournal.co.kr":"보험저널",
    "insweek.co.kr":       "보험신보",
    "sports.donga.com":    "스포츠동아",
    "sports.khan.co.kr":   "경향스포츠",
}


def main():
    log_info("=" * 50)
    log_info("📄 Step 1 시작: 중복 제거 → 퓨샷 GPT 10건 선별")
    log_info("=" * 50)

    today_folder = get_today_folder()
    input_file  = os.path.join(today_folder, get_today_filename("step0_raw.csv"))
    output_file = os.path.join(today_folder, get_today_filename("step1_filtered.csv"))

    # ── 1. 파일 로드 ──────────────────────────────
    if not os.path.exists(input_file):
        log_error(f"❌ 입력 파일 없음: {input_file}")
        sys.exit(1)

    try:
        df = pd.read_csv(input_file, encoding="utf-8-sig")
    except Exception as e:
        log_error(f"❌ CSV 로드 실패: {e}")
        sys.exit(1)

    if df.empty or "URL" not in df.columns:
        log_info("⚠️ 처리할 데이터 0건 → 빈 결과 저장")
        empty_df = pd.DataFrame(columns=["키워드", "일자", "헤드라인",
                                          "네이버요약", "매체명", "URL", "row_id",
                                          "중요도", "최종선택", "선정이유"])
        empty_df.to_csv(output_file, index=False, encoding="utf-8-sig")
        return

    log_info(f"📥 로드 완료: {len(df)}건")

    # ── 2. 언론사명 한글 변환 ──────────────────────
    df["매체명"] = df["매체명"].map(DOMAIN_TO_KOREAN).fillna(df["매체명"])

    # ── 3. 헤드라인 HTML 태그 제거 ────────────────
    df["헤드라인"] = df["헤드라인"].apply(html.unescape)
    df["헤드라인"] = df["헤드라인"].str.replace(r"\[.*?\]", "", regex=True).str.strip()

    # ── 4. 인덱스 정리 ────────────────────────────
    df = df.reset_index(drop=True)

    # ── 5. TF-IDF + 임베딩 2단계 중복 제거 ────────
    df = deduplicate_articles(df)
    df = df.reset_index(drop=True)
    df["row_id"] = df.index

    # ── 6. 퓨샷 GPT 최종 30건 선별 ────────────────
    log_info(f"🤖 GPT 퓨샷 선별 실행 중... (후보: {len(df)}건 → 목표: 30건)")
    df_final = select_top30_with_gpt(df)

    # ── 6.5 novelty 검증: 최근 발송이력과 겹치는 선택분은 자동으로 걸러냄 ──
    # 경고가 붙은 행은 최종선택을 자동 해제한다 (2026-08-14 변경 — 기존엔 경고 태그만).
    # 완전 삭제는 아니어서: GPT추천/선정이유(경고 포함)는 그대로 남고 웹앱에 미선택
    # 상태로 표시되므로, 오탐이면 사람이 다시 체크해 복구할 수 있다. 웹앱은 이런 행에
    # '중복/기발송' 카드를 기본 선택해서 보여준다.
    try:
        selected_mask = df_final["최종선택"].astype(str).str.strip() == "V"
        if selected_mask.any():
            checked = check_novelty_vs_history(df_final[selected_mask])
            df_final.loc[checked.index, "선정이유"] = checked["선정이유"]
            warned_mask = df_final["선정이유"].astype(str).str.startswith(NOVELTY_WARNING_PREFIX)
            auto_dropped = int((warned_mask & selected_mask).sum())
            if auto_dropped:
                df_final.loc[warned_mask, "최종선택"] = ""
                log_info(f"🧹 novelty 자동 필터: 최근 유사기사 {auto_dropped}건 선택 해제 (웹앱에서 복구 가능)")
    except Exception as e:
        log_error(f"⚠️ novelty 검증 실패 (선별 결과는 그대로 유지): {e}")

    # ── 6.6 상위 MAX_SELECTED건 캡 ──────────────────
    # GPT가 너무 많이 선택하면(예: 60건) 매체 신뢰도 점수 기준 상위 MAX_SELECTED건만 "최종선택"을
    # 유지하고, 나머지는 최종선택을 비워서 step2에서 "제외후보"로 로그되게 한다.
    # (GPT추천 컬럼은 원래 추천 그대로 남아있어 — 나중에 선별품질로그 비교 기준으로 쓰임)
    selected_mask = df_final["최종선택"].astype(str).str.strip() == "V"
    selected_count = int(selected_mask.sum())
    if selected_count > MAX_SELECTED:
        sel_df = df_final[selected_mask].copy()
        sel_df["_score"] = sel_df["매체명"].map(MEDIA_PRIORITY_MAP).fillna(0)
        drop_idx = sel_df.sort_values("_score", ascending=False).index[MAX_SELECTED:]
        df_final.loc[drop_idx, "최종선택"] = ""
        df_final.loc[drop_idx, "선정이유"] = (
            df_final.loc[drop_idx, "선정이유"].fillna("").astype(str).str.strip() + " (건수 초과로 자동 제외)"
        ).str.strip()
        log_info(f"✂️ GPT 선택 {selected_count}건 → 상위 {MAX_SELECTED}건만 유지 ({len(drop_idx)}건 자동 제외)")

    # ── 6.7 우선순위 랭킹: 남은 선택분 안에서 "오늘의 핵심 Top 15" 순위 부여 ──
    # (승인 페이지 정렬 힌트용 — 실패해도 우선순위 컬럼만 비고 이후 흐름 무영향)
    try:
        df_final = rank_top_priorities(df_final, top_n=15)
    except Exception as e:
        log_error(f"⚠️ 우선순위 랭킹 단계 실패 (무시하고 계속): {e}")

    # ── 7. 저장 ───────────────────────────────────
    os.makedirs(today_folder, exist_ok=True)
    df_final.to_csv(output_file, index=False, encoding="utf-8-sig")
    log_info(f"✅ Step 1 완료: {len(df_final)}건 저장 → {output_file}")
    log_info("=" * 50)


if __name__ == "__main__":
    main()

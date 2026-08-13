# src/utils/selection_validator.py
# GPT가 선별한 오늘의 기사가 "최근에 이미 보낸 것과 거의 같은 사건"은 아닌지 검증한다.
# 이 모듈은 선정이유에 경고 태그를 붙이는 것까지만 하고, 경고 붙은 행의 최종선택 자동 해제는
# 호출부(hra_news_step1.py)가 수행한다 (2026-08-14부터 — 그 전엔 경고 태그만).
# 완전 삭제는 아니어서 오탐이면 사람이 웹앱에서 다시 체크해 복구할 수 있다.

import pandas as pd
from utils.logger import log_info, log_error
from utils.pipeline_config import SHEET_ID, SHEET_HISTORY, now_kst, clean_cell
from utils.gpt_utils import cluster_by_tfidf

NOVELTY_LOOKBACK_DAYS = 3
NOVELTY_SIMILARITY_THRESHOLD = 0.6
WARNING_PREFIX = "⚠️ 최근 유사기사 발송됨 — "


def _recent_history_headlines(lookback_days: int = NOVELTY_LOOKBACK_DAYS):
    """'발송이력' 탭에서 최근 N일치 헤드라인 목록을 읽어온다. 시트/데이터가 없으면 빈 리스트."""
    from datetime import datetime, timedelta
    from utils.google_sheet_utils import get_all_values

    try:
        values = get_all_values(SHEET_ID, SHEET_HISTORY)
    except Exception as e:
        log_error(f"⚠️ 발송이력 조회 실패 (novelty 검증 생략): {e}")
        return []

    if not values:
        return []

    body = values[1:] if values[0] and values[0][0] == "날짜" else values
    cutoff = now_kst() - timedelta(days=lookback_days)

    headlines = []
    for row in body:
        if not row or len(row) < 2:
            continue
        try:
            d = datetime.strptime(row[0], "%Y-%m-%d")
        except Exception:
            continue
        if d >= cutoff:
            headlines.append(row[1])
    return headlines


def check_novelty_vs_history(selected_df: pd.DataFrame, headline_col: str = "헤드라인",
                               reason_col: str = "선정이유") -> pd.DataFrame:
    """오늘 선택된 기사들을 최근 N일 발송이력과 TF-IDF 유사도로 비교.
    많이 비슷한 게 있으면 선정이유 앞에 경고 태그를 붙인다. (선택 해제는 호출부인
    step1이 이 태그를 보고 수행 — 웹앱에서 사람이 복구 가능)"""
    if selected_df.empty:
        return selected_df

    history_headlines = _recent_history_headlines()
    if not history_headlines:
        log_info("ℹ️ 최근 발송이력이 없어 novelty 검증을 생략합니다.")
        return selected_df

    combined = pd.DataFrame({
        "헤드라인": list(selected_df[headline_col]) + history_headlines
    })
    n_selected = len(selected_df)
    clusters = cluster_by_tfidf(combined, threshold=NOVELTY_SIMILARITY_THRESHOLD)

    flagged = 0
    out = selected_df.copy()
    for cluster in clusters:
        today_positions = [i for i in cluster if i < n_selected]
        history_positions = [i for i in cluster if i >= n_selected]
        if today_positions and history_positions:
            for pos in today_positions:
                idx = out.index[pos]
                existing = clean_cell(out.at[idx, reason_col])
                if not existing.startswith(WARNING_PREFIX):
                    out.at[idx, reason_col] = WARNING_PREFIX + existing
                    flagged += 1

    if flagged:
        log_info(f"⚠️ novelty 검증: 최근 {NOVELTY_LOOKBACK_DAYS}일 내 유사 기사로 의심되는 {flagged}건에 경고 태그 표시")
    else:
        log_info("✅ novelty 검증: 최근 발송분과 겹치는 기사 없음")
    return out

# src/hra_news_step1.py
# 중복 제거(TF-IDF + GPT) → GPT 분류 + 규칙 선별 (2026-11-12 재설계) [+ 추가 수집 모드]

import os
import sys
import html
import pandas as pd
from utils.logger import log_info, log_error
from utils.file_manager import get_today_folder, get_today_filename
from utils.gpt_utils import (deduplicate_articles, select_top30_with_gpt, rank_top_priorities, MEDIA_PRIORITY_MAP,
                             _dedup_selected, RESERVE_FLAG_COL, RESERVE_RANK_COL, SCORE_COL, CLASS_COL)
from utils.selection_validator import check_novelty_vs_history, WARNING_PREFIX as NOVELTY_WARNING_PREFIX
from utils.pipeline_config import MAX_SELECTED, MIN_SELECTED, APPEND_MODE, SHEET_ID, SHEET_RAW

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



def _load_existing_for_append():
    """추가 수집 모드: 현재 SHEET_RAW를 읽어 (유지할 기사 df, 기존 URL set) 반환.
    읽기 실패 시 예외를 그대로 올린다 — 유지 기사를 모른 채 진행하면 사람이 고른 걸 덮어쓰게 됨."""
    from utils.google_sheet_utils import read_sheet_as_dataframe
    existing = read_sheet_as_dataframe(SHEET_ID, SHEET_RAW)
    if existing is None or existing.empty or "URL" not in existing.columns:
        return pd.DataFrame(), set()
    existing_urls = set(existing["URL"].astype(str).str.strip())
    kept = existing[existing["최종선택"].astype(str).str.strip() == "V"].copy()
    return kept.reset_index(drop=True), existing_urls


def _drop_dups_against_kept(df_final: pd.DataFrame, kept_df: pd.DataFrame):
    """새로 선택된 기사 중 '유지 기사와 같은 사건'인 것을 선택 해제 (df_final을 직접 수정)."""
    new_mask = df_final["최종선택"].astype(str).str.strip() == "V"
    if not new_mask.any():
        return
    cols = ["헤드라인", "네이버요약", "매체명"]
    new_sel = df_final.loc[new_mask, cols].copy()
    new_sel["_orig"] = new_sel.index
    kept_part = kept_df.reindex(columns=cols).copy()
    kept_part["_orig"] = -1
    combined = pd.concat([kept_part, new_sel], ignore_index=True)
    protected = set(range(len(kept_part)))
    keep_idx = _dedup_selected(combined, protected_idx=protected)
    removed = [int(combined.at[i, "_orig"]) for i in combined.index
               if i not in keep_idx and i not in protected]
    if removed:
        df_final.loc[removed, "최종선택"] = ""
        df_final.loc[removed, RESERVE_FLAG_COL] = ""
        df_final.loc[removed, "선정이유"] = (df_final.loc[removed, "선정이유"].astype(str)
                                           + " (유지 기사와 같은 사건)")
        log_info(f"➕ 유지 기사와 같은 사건 {len(removed)}건 제외")


def main():
    log_info("=" * 50)
    log_info("📄 Step 1 시작: 중복 제거 → GPT 분류·규칙 선별" + (" [추가 수집 모드]" if APPEND_MODE else ""))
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

    # ── 4.5 추가 수집 모드: 시트에 이미 올라간 기사는 후보에서 뺀다 ──────
    # (사람이 체크해둔 건 그대로 유지, 체크 안 한 건 다시 나오면 안 되므로 URL 기준 전부 제외)
    kept_df = pd.DataFrame()
    if APPEND_MODE:
        kept_df, existing_urls = _load_existing_for_append()
        before = len(df)
        df = df[~df["URL"].astype(str).isin(existing_urls)].reset_index(drop=True)
        log_info(f"➕ 추가 수집 모드: 유지 {len(kept_df)}건 / 기존 시트 URL {len(existing_urls)}개 → "
                 f"후보 {before}건 중 {before - len(df)}건 제외, {len(df)}건으로 진행")
        kept_df.to_csv(os.path.join(today_folder, get_today_filename("step1_kept.csv")),
                       index=False, encoding="utf-8-sig")

    cap = max(0, MAX_SELECTED - len(kept_df))
    floor = max(0, MIN_SELECTED - len(kept_df))

    # ── 5. TF-IDF + 임베딩 2단계 중복 제거 ────────
    df = deduplicate_articles(df)
    df = df.reset_index(drop=True)
    df["row_id"] = df.index

    # ── 6. 분류 → 규칙 선별 (+하한 보충, 같은 사건 중복 정리) ──
    log_info(f"🤖 GPT 분류·선별 실행 중... (후보: {len(df)}건, 상한 {cap}건, 하한 {floor}건)")
    df_final = select_top30_with_gpt(df, min_selected=floor)
    for col in [RESERVE_FLAG_COL, SCORE_COL, CLASS_COL]:
        if col not in df_final.columns:
            df_final[col] = "" if col != SCORE_COL else 0

    # ── 6.5 novelty 검증: 최근 발송이력과 겹치는 선택분은 자동으로 걸러냄 ──
    # 경고가 붙은 행은 최종선택을 자동 해제한다 (2026-08-14 변경 — 기존엔 경고 태그만).
    # 완전 삭제는 아니어서: GPT추천/선정이유(경고 포함)는 그대로 남고 웹앱에 미선택
    # 상태로 표시되므로, 오탐이면 사람이 다시 체크해 복구할 수 있다.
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
            df_final.loc[warned_mask, RESERVE_FLAG_COL] = ""  # 기발송 유사기사는 대체 후보로도 안 씀
    except Exception as e:
        log_error(f"⚠️ novelty 검증 실패 (선별 결과는 그대로 유지): {e}")

    # ── 6.6 추가 수집 모드: 유지 기사와 같은 사건인 새 기사 제거 ──
    if APPEND_MODE and not kept_df.empty:
        _drop_dups_against_kept(df_final, kept_df)

    # ── 6.7 상한 캡: 관련도 → 매체 신뢰도 순으로 상위 cap건만 "최종선택" 유지 ──
    # 잘린 기사는 "보충후보"로 남아 step2의 본문 실패분 대체에 쓰인다.
    # (GPT추천 컬럼은 원래 추천 그대로 남아있어 — 나중에 선별품질로그 비교 기준으로 쓰임)
    selected_mask = df_final["최종선택"].astype(str).str.strip() == "V"
    selected_count = int(selected_mask.sum())
    if selected_count > cap:
        sel_df = df_final[selected_mask].copy()
        sel_df["_m"] = sel_df["매체명"].map(MEDIA_PRIORITY_MAP).fillna(0)
        sel_df["_s"] = pd.to_numeric(sel_df[SCORE_COL], errors="coerce").fillna(0)
        drop_idx = sel_df.sort_values(["_s", "_m"], ascending=False).index[cap:]
        df_final.loc[drop_idx, "최종선택"] = ""
        df_final.loc[drop_idx, RESERVE_FLAG_COL] = "Y"
        df_final.loc[drop_idx, "선정이유"] = (
            df_final.loc[drop_idx, "선정이유"].fillna("").astype(str).str.strip() + " (건수 초과로 자동 제외)"
        ).str.strip()
        log_info(f"✂️ 선택 {selected_count}건 → 상위 {cap}건만 유지 ({len(drop_idx)}건은 대체 후보로 보관)")

    # ── 6.8 대체 후보 예비순위: step2가 본문 수집 실패분을 이 순서대로 교체 ──
    pool_mask = (df_final["최종선택"].astype(str).str.strip() != "V") & (df_final[RESERVE_FLAG_COL] == "Y")
    df_final[RESERVE_RANK_COL] = ""
    if pool_mask.any():
        pool = df_final[pool_mask].copy()
        pool["_m"] = pool["매체명"].map(MEDIA_PRIORITY_MAP).fillna(0)
        pool["_s"] = pd.to_numeric(pool[SCORE_COL], errors="coerce").fillna(0)
        for rank, idx in enumerate(pool.sort_values(["_s", "_m"], ascending=False).index, 1):
            df_final.at[idx, RESERVE_RANK_COL] = str(rank)  # pandas 3: 문자열 컬럼엔 문자열만
        log_info(f"🗃️ 대체 후보 {int(pool_mask.sum())}건 예비순위 부여 (본문 미수집 시 순서대로 교체)")

    # ── 6.9 우선순위 랭킹: "오늘의 핵심 Top 15" ──
    # 추가 수집 모드는 유지 기사와 합친 뒤 step2에서 다시 매긴다.
    if not APPEND_MODE:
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

# src/hra_news_step3_send.py
# v2 신규 — GAS의 Main.gs/Summarize.gs/buildsendsheets.gs/DailySummary.gs/SendEmail.gs를
# 대체하는 "발송 파이프라인". Google Sheet에서 사람이 편집한 최종선택(V) 상태를 읽어서
# 요약→정렬→인트로문단→(선택)차트→SMTP 발송까지 처리한다.
#
# 실행 시점: (1) 수집 파이프라인 뒤 자동 체이닝 되지 않음 — 항상 별도로 트리거됨
#            (2) 모바일 승인 페이지에서 "승인" 버튼 → GAS가 이 워크플로우를 호출
#            (3) 18:00까지 승인이 없으면 GAS가 폴백으로 동일하게 호출
#            (4) 결과가 마음에 안 들 때 사람이 Sheet를 고친 뒤 GitHub Actions에서
#                수동으로 "Run workflow" 클릭해 재실행 (--dry-run으로 미리보기도 가능)
#
# 중복발송 방지: 오늘 날짜로 이미 "발송이력"에 기록이 있으면 --force 없이는 중단한다.

import argparse
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from utils.logger import log_info, log_error
from utils.pipeline_config import (
    SHEET_ID, SHEET_RAW, SHEET_MARKET, SHEET_HISTORY,
    EMAIL_RECIPIENTS, ENABLE_CHARTS, TEST_MODE, categorize_article, now_kst, NEWS_CATEGORY_LABELS,
)
from utils.google_sheet_utils import (
    read_sheet_as_dataframe, write_sheet_from_dataframe,
    read_market_values, sheet_has_date_entry, read_enabled_recipients,
)
from utils.summarize_utils import summarize_selected_articles, get_daily_summary_paragraph
from utils.gpt_utils import explain_final_decisions
from utils.email_utils import build_email_body, get_market_groups, send_html_email, get_formatted_date_for_tomorrow
from utils.feedback_archiver import (archive_daily_selection, update_fewshot_examples,
                                      log_selection_quality, archive_user_exclusions,
                                      update_keyword_approvals)
from hra_news_step2 import fetch_body_with_fallback, BODY_FETCH_WORKERS


def build_smtp_config_from_env() -> dict:
    return {
        "host": os.getenv("SMTP_HOST", ""),
        "port": int(os.getenv("SMTP_PORT", "587")),
        "use_tls": os.getenv("SMTP_USE_TLS", "true").lower() != "false",
        "user": os.getenv("SMTP_USER", ""),
        "password": os.getenv("SMTP_PASSWORD", ""),
        "sender": os.getenv("SMTP_SENDER", os.getenv("SMTP_USER", "")),
    }


def main():
    parser = argparse.ArgumentParser(description="HR 뉴스 발송 파이프라인 (Sheet → 요약 → 발송)")
    parser.add_argument("--dry-run", action="store_true", help="이메일 실제 발송 없이 미리보기만")
    parser.add_argument("--force", action="store_true", help="오늘 이미 발송 기록이 있어도 강제로 다시 발송")
    parser.add_argument("--target-date", default="", help="이메일 제목/헤더에 쓸 발송 대상일(YYYY-MM-DD). "
                         "비우면 기존처럼 '내일' 자동 계산. 발송이력 등 내부 기록엔 영향 없음(표시용).")
    args = parser.parse_args()

    log_info("=" * 50)
    log_info("📨 Step 3 시작: Sheet 읽기 → 요약 → 정렬 → 발송")
    log_info("=" * 50)

    if not SHEET_ID:
        log_error("❌ SHEET_ID 환경변수가 없습니다.")
        sys.exit(1)

    if TEST_MODE:
        log_info("🧪 테스트 모드: 중복발송 가드 무시 / 발송이력·퓨샷·선별품질로그 갱신 스킵 / "
                 "제목 [TEST] / 수신자는 첫 번째 주소만")

    today_str = now_kst().strftime("%Y-%m-%d")
    if not TEST_MODE and not args.force and sheet_has_date_entry(SHEET_ID, SHEET_HISTORY, today_str):
        log_error(f"⚠️ 오늘({today_str}) 이미 발송 기록이 있습니다. 중복발송 방지로 중단합니다. "
                   f"강제로 다시 보내려면 --force 옵션을 쓰세요.")
        sys.exit(0)

    # ── 1. Sheet에서 후보 전량 + 사람이 편집한 최종선택 읽기 ──
    df = read_sheet_as_dataframe(SHEET_ID, SHEET_RAW)
    if df.empty or "URL" not in df.columns:
        log_error("❌ Sheet에서 읽어온 데이터가 없습니다.")
        sys.exit(1)
    log_info(f"📥 Sheet 로드 완료: 후보 전량 {len(df)}건")

    selected_count = (df["최종선택"].astype(str).str.strip() == "V").sum()
    log_info(f"✅ 최종선택(V) 상태: {selected_count}건")

    # ── 1.2 본문 재수집 (Job1에서 실패/누락된 것만) ──────────────────
    # Job1(수집)과 Job2(발송)는 별도 트리거라, Job1에서 네트워크 문제로 본문 수집에
    # 실패해도 사람이 승인만 하면 그대로 발송 단계로 넘어온다. 예전엔 이런 건이 섞여
    # 있으면 요약도 비고 사람이 Job1을 다시 돌려야 했음(2026-10-20 사용자 지적). 발송
    # 직전에 실패/누락분만 한 번 더 시도해 그 수고를 줄인다 — 그래도 실패하면 해당
    # 건만 요약 생략(summarize_selected_articles가 "❌" 본문을 걸러냄)하고 계속 진행.
    # 2026-11-09: 이 시점엔 대상이 Job1 전체(수백 건) 대비 훨씬 적어서(보통 수십 건
    # 이내), 재시도를 더 강하게 해도 전체 소요시간에 영향이 적다 — Job1 기본값(2회,
    # 5/15초)보다 적극적으로(4회, 5/20초) 시도해 최종 복구율을 높인다.
    SELF_HEAL_RETRIES = 4
    SELF_HEAL_TIMEOUT = (5, 20)
    if "본문" in df.columns and not args.dry_run:
        sel_mask = df["최종선택"].astype(str).str.strip() == "V"
        body_series = df["본문"].fillna("").astype(str)
        retry_mask = sel_mask & ((body_series == "") | body_series.str.startswith("❌"))
        retry_idx = df.index[retry_mask].tolist()
        if retry_idx:
            log_info(f"🔁 본문 재수집 시도: {len(retry_idx)}건 (Job1에서 실패/누락된 본문)")
            with ThreadPoolExecutor(max_workers=BODY_FETCH_WORKERS) as executor:
                results = list(executor.map(
                    # 2026-11-12: 네이버 실패 시 언론사 원문 폴백 (원문URL 컬럼이 없는 구 시트는 네이버만)
                    lambda i: fetch_body_with_fallback(
                        str(df.at[i, "URL"]),
                        str(df.at[i, "원문URL"]) if "원문URL" in df.columns else "",
                        retries=SELF_HEAL_RETRIES, timeout=SELF_HEAL_TIMEOUT)[0],
                    retry_idx))
            recovered = 0
            for idx, body in zip(retry_idx, results):
                df.at[idx, "본문"] = body
                if not body.startswith("❌"):
                    recovered += 1
            log_info(f"🔁 본문 재수집 완료: {recovered}/{len(retry_idx)}건 복구"
                     + (f" (나머지 {len(retry_idx) - recovered}건은 여전히 실패 — 요약 생략)"
                        if recovered < len(retry_idx) else ""))
            write_sheet_from_dataframe(df, SHEET_ID, SHEET_RAW)

    # ── 1.5 최종 결정(사람이 확정한 선택/제외) 사유 분석 — 이유가 비어있는 행만 채움 ──
    if not args.dry_run:
        df = explain_final_decisions(df)
    else:
        log_info("[dry-run] 최종 결정 사유 분석은 건너뜁니다.")

    # ── 2. 요약 (이미 요약된 건 재사용, 새로 V된 것만 GPT 호출) ──
    df = summarize_selected_articles(df)
    write_sheet_from_dataframe(df, SHEET_ID, SHEET_RAW)  # 요약결과+선정이유를 Sheet에 다시 반영

    # ── 3. 발송 대상 뉴스 아이템 구성 + 카테고리 정렬 ──
    selected_df = df[df["최종선택"].astype(str).str.strip() == "V"].copy()
    selected_df["_order"] = selected_df.apply(
        lambda r: categorize_article(str(r.get("헤드라인", "")), str(r.get("선정이유", ""))), axis=1
    )
    # stable: 같은 카테고리 안에서는 시트 순서 유지 (승인 화면 정렬과 동일)
    selected_df = selected_df.sort_values("_order", kind="stable")

    news_items = [
        {
            "category": NEWS_CATEGORY_LABELS.get(row["_order"], "기타"),  # 인트로가 카드 순서를 따르게 하는 용도
            "headline": row.get("헤드라인", ""),
            "shortSummary": row.get("네이버요약", ""),
            "source": row.get("매체명", ""),
            "date": row.get("일자", ""),
            "url": row.get("URL", ""),
            "summary": row.get("GPT요약", ""),
        }
        for _, row in selected_df.iterrows()
    ]
    log_info(f"📋 발송 대상: {len(news_items)}건 (삼성→금융→대기업→정부→기타 순 정렬)")

    # ── 4. 인트로 문단 생성 ──
    daily_summary_paragraph = get_daily_summary_paragraph(news_items)

    # ── 5. 금융시장 데이터 ──
    try:
        market_data = read_market_values(SHEET_ID, SHEET_MARKET)
        market_groups = get_market_groups(market_data)
    except Exception as e:
        log_error(f"⚠️ 금융시장 데이터 조회 실패: {e} → 빈 값으로 진행")
        market_groups = {"market": [], "stock": []}

    inline_images = {}
    if ENABLE_CHARTS:
        from utils.chart_utils import get_chart_inline_images
        inline_images = get_chart_inline_images()

    # ── 6. 이메일 조립 + 발송 ──
    formatted_date, subject = get_formatted_date_for_tomorrow(args.target_date or None)
    # 수신자는 '수신자' 탭(웹앱에서 관리)을 우선하고, 없으면 EMAIL_RECIPIENTS로 폴백
    recipients = read_enabled_recipients(SHEET_ID, EMAIL_RECIPIENTS, kind="newsletter")
    if TEST_MODE:
        subject = f"[TEST] {subject}"
        recipients = recipients.split(",")[0].strip()  # 테스트는 첫 번째 수신자에게만
    log_info(f"📧 수신자: {recipients}")
    html_body = build_email_body(formatted_date, news_items, market_groups, daily_summary_paragraph)

    smtp_cfg = build_smtp_config_from_env()
    send_html_email(smtp_cfg, recipients, subject, html_body, inline_images, dry_run=args.dry_run)

    # ── 7. 아카이브 + 퓨샷 예시 자동 갱신 + 선별품질로그 (dry-run/테스트 모드면 건너뜀) ──
    if not args.dry_run and not TEST_MODE:
        archive_daily_selection(df)
        archive_user_exclusions(df)   # GPT 추천분 중 사람이 뺀 것 = 가장 값진 피드백, 기사 단위 보존
        update_keyword_approvals(df)  # Job1이 남긴 오늘자 키워드성과에 최종승인수 채우기
        update_fewshot_examples(df)
        log_selection_quality(df)
    else:
        log_info("[dry-run/테스트] 발송이력/퓨샷/선별품질로그 갱신을 건너뜁니다.")

    log_info("✅ Step 3 완료")
    log_info("=" * 50)


if __name__ == "__main__":
    main()

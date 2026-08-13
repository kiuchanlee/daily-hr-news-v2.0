# src/keyword_review.py
# 월 1회(또는 원할 때) 수동 실행하는 키워드 리뷰 — GPT가 다음을 제안한다:
#   - 추가 후보: 최근 승인된 기사들이 다루는 주제 중 현재 키워드가 못 덮는 것
#   - 정리 후보: 키워드성과 로그상 오래 성과가 없는 키워드
# 제안은 Sheet '키워드제안' 탭에 기록만 한다 — 실제 반영(키워드 탭 수정)은 사람이 보고 직접.
# (키워드는 수집의 뿌리라 자동 반영은 위험 — 제안/근거까지만 자동화)
#
# 실행: GitHub Actions의 "키워드 리뷰" 워크플로우(수동) 또는 로컬
#   python src/keyword_review.py

import json
import os
import sys

from utils.logger import log_info, log_error
from utils.pipeline_config import SHEET_ID, SHEET_HISTORY, now_kst
from utils.google_sheet_utils import get_all_values, get_or_create_worksheet, apply_table_borders
from utils.openai_client import get_client

REVIEW_LOOKBACK_DAYS = 30
SUGGESTION_SHEET = "키워드제안"

SYSTEM_PROMPT = """당신은 삼성화재 HR Analytics Center의 뉴스 수집 시스템을 관리하는 애널리스트입니다.
네이버 뉴스 검색에 쓰는 키워드 목록을 개선하는 것이 목표입니다.

입력으로 (1) 최근 승인되어 실제 발송된 기사 제목들, (2) 현재 키워드 목록과 최근 30일 성과
(후보수/GPT추천수 합계)가 주어집니다.

다음을 제안하세요:
- add: 승인된 기사들이 다루는 주제인데 현재 키워드로는 잘 안 잡힐 것 같은 신규 검색 키워드
  (네이버 뉴스 검색어로 바로 쓸 수 있는 2~10자 한국어, 최대 10개)
- remove: 성과가 계속 0이거나 주제가 겹쳐 불필요해 보이는 키워드 (최대 10개)
  ※ "GPT추천은 되는데 최종승인이 계속 0건"인 키워드는 사람 기준과 안 맞는다는 뜻이니 우선 검토

각 제안에 한 줄 근거를 붙이세요.
반드시 JSON으로만 출력: {"add": [{"keyword": "...", "reason": "..."}], "remove": [{"keyword": "...", "reason": "..."}]}
"""


def _recent_approved_headlines(days: int) -> list:
    from datetime import datetime, timedelta
    values = get_all_values(SHEET_ID, SHEET_HISTORY)
    cutoff = now_kst() - timedelta(days=days)
    heads = []
    for row in values:
        if not row or len(row) < 2 or row[0] == "날짜":
            continue
        try:
            d = datetime.strptime(str(row[0]).strip()[:10], "%Y-%m-%d")
        except Exception:
            continue
        if d >= cutoff:
            heads.append(str(row[1]).strip())
    return heads


def _keyword_stats(days: int) -> dict:
    """{키워드: (등장일수, 후보수합, GPT추천수합, 최종승인수합)} — '키워드성과' 탭 기준."""
    from datetime import datetime, timedelta
    try:
        values = get_all_values(SHEET_ID, "키워드성과")
    except Exception:
        return {}
    cutoff = now_kst() - timedelta(days=days)
    stats = {}
    for row in values:
        if not row or len(row) < 4 or row[0] == "날짜":
            continue
        try:
            d = datetime.strptime(str(row[0]).strip()[:10], "%Y-%m-%d")
            cand = int(str(row[2]).strip() or "0")
            gpt = int(str(row[3]).strip() or "0")
            # 최종승인수는 Job2가 나중에 채우므로 아직 빈 칸일 수 있다
            appr = int(str(row[4]).strip() or "0") if len(row) > 4 else 0
        except Exception:
            continue
        if d < cutoff:
            continue
        kw = str(row[1]).strip()
        n, c, g, a = stats.get(kw, (0, 0, 0, 0))
        stats[kw] = (n + 1, c + cand, g + gpt, a + appr)
    return stats


def _current_keywords() -> list:
    try:
        values = get_all_values(SHEET_ID, "키워드")
        return [str(r[0]).strip() for r in values
                if r and str(r[0]).strip() and str(r[0]).strip() != "키워드"]
    except Exception:
        return []


def main():
    if not SHEET_ID:
        log_error("❌ SHEET_ID 환경변수가 없습니다.")
        sys.exit(1)

    approved = _recent_approved_headlines(REVIEW_LOOKBACK_DAYS)
    keywords = _current_keywords()
    stats = _keyword_stats(REVIEW_LOOKBACK_DAYS)

    if not approved:
        log_error("⚠️ 최근 승인 기사가 없어 리뷰를 건너뜁니다 (발송이력 필요).")
        sys.exit(0)

    kw_lines = []
    for kw in keywords or sorted(stats.keys()):
        n, c, g, a = stats.get(kw, (0, 0, 0, 0))
        kw_lines.append(f"- {kw} (등장 {n}일, 후보 {c}건, GPT추천 {g}건, 최종승인 {a}건)")

    user_prompt = (
        f"[최근 {REVIEW_LOOKBACK_DAYS}일간 승인·발송된 기사 제목 {len(approved)}건]\n"
        + "\n".join(f"- {h}" for h in approved[:150])
        + f"\n\n[현재 키워드 {len(kw_lines)}개와 최근 성과]\n"
        + "\n".join(kw_lines)
    )

    log_info(f"🔎 키워드 리뷰: 승인기사 {len(approved)}건 / 키워드 {len(kw_lines)}개로 GPT 제안 요청")
    response = get_client().chat.completions.create(
        model="gpt-4o",
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.3,
        response_format={"type": "json_object"},
        timeout=90,
    )
    data = json.loads(response.choices[0].message.content.strip())

    today_str = now_kst().strftime("%Y-%m-%d")
    rows = [["구분", "키워드", "근거", "제안일"]]
    for item in data.get("add", []):
        rows.append(["추가 제안", str(item.get("keyword", "")), str(item.get("reason", "")), today_str])
    for item in data.get("remove", []):
        rows.append(["정리 제안", str(item.get("keyword", "")), str(item.get("reason", "")), today_str])

    ws = get_or_create_worksheet(SHEET_ID, SUGGESTION_SHEET)
    ws.clear()
    ws.update("A1", rows, value_input_option="USER_ENTERED")
    apply_table_borders(ws, header_row=1, n_data_rows=len(rows) - 1, n_cols=len(rows[0]))
    log_info(f"✅ 키워드 제안 {len(rows) - 1}건을 '{SUGGESTION_SHEET}' 탭에 기록 "
             f"(추가 {len(data.get('add', []))} / 정리 {len(data.get('remove', []))}) — "
             f"검토 후 '키워드' 탭에 직접 반영하세요.")


if __name__ == "__main__":
    main()

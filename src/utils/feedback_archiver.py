# src/utils/feedback_archiver.py
# 매일 최종 승인된 결과를 (1) Google Sheet "발송이력" 탭에 아카이브하고,
# (2) 퓨샷 학습용 예시(data/fewshot_examples.json)에 자동으로 반영한다.
#
# 규칙: 승인된 기사(최종선택=V) = 좋은 예시, 후보였지만 승인 안 된 기사 = 나쁜 예시.
# "승인"이라는 사람의 검증 행위 자체가 이미 품질 확인이므로, 별도 검토 단계 없이
# 바로 누적한다. 프롬프트가 무한정 길어지지 않도록 60일 지난 예시는 자동 정리한다.

import json
import os
from datetime import datetime, timedelta

from utils.logger import log_info, log_error
from utils.google_sheet_utils import append_rows
from utils.pipeline_config import SHEET_ID, SHEET_HISTORY

FEWSHOT_JSON_PATH = os.path.join("data", "fewshot_examples.json")
RETENTION_DAYS = 60


def _load_json() -> dict:
    if not os.path.exists(FEWSHOT_JSON_PATH):
        return {"good": [], "bad": []}
    try:
        with open(FEWSHOT_JSON_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        log_error(f"⚠️ fewshot_examples.json 로드 실패, 새로 시작: {e}")
        return {"good": [], "bad": []}


def _prune_old(entries: list, today: datetime) -> list:
    cutoff = today - timedelta(days=RETENTION_DAYS)
    kept = []
    for e in entries:
        try:
            d = datetime.strptime(e.get("date", ""), "%Y-%m-%d")
        except Exception:
            continue  # 날짜 형식이 깨진 예시는 버림
        if d >= cutoff:
            kept.append(e)
    return kept


def _dedup_keep_latest(entries: list) -> list:
    """헤드라인이 같은 예시가 여러 번 쌓이면 1건만 남긴다.
    날짜가 더 최근인 것을 우선하고, 같은 날짜면 나중에 처리된(리스트 뒤쪽) 것을 남긴다."""
    def sort_key(e):
        try:
            return datetime.strptime(e.get("date", ""), "%Y-%m-%d")
        except Exception:
            return datetime.min

    ordered = sorted(entries, key=sort_key)  # 오래된 것 -> 최신 것 순으로 정렬
    latest_by_headline = {}
    for e in ordered:
        latest_by_headline[e.get("headline", "")] = e  # 뒤에서 덮어써서 최신 것만 남음
    return list(latest_by_headline.values())


def update_fewshot_examples(df, selected_col="최종선택", headline_col="헤드라인", reason_col="선정이유"):
    """오늘 승인/미승인 결과를 fewshot_examples.json에 반영 (60일 롤링 보관)."""
    today = datetime.now()
    today_str = today.strftime("%Y-%m-%d")

    data = _load_json()
    good_new, bad_new = [], []

    for _, row in df.iterrows():
        headline = str(row.get(headline_col, "")).strip()
        if not headline:
            continue
        reason = str(row.get(reason_col, "") or "").strip()
        is_selected = str(row.get(selected_col, "")).strip() == "V"
        entry = {
            "headline": headline,
            "reason": reason or ("사용자 승인" if is_selected else "미승인(사용자가 최종 선택하지 않음)"),
            "date": today_str,
        }
        (good_new if is_selected else bad_new).append(entry)

    data["good"] = _prune_old(_dedup_keep_latest(data.get("good", []) + good_new), today)
    data["bad"] = _prune_old(_dedup_keep_latest(data.get("bad", []) + bad_new), today)

    os.makedirs(os.path.dirname(FEWSHOT_JSON_PATH), exist_ok=True)
    with open(FEWSHOT_JSON_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    log_info(
        f"📚 퓨샷 예시 갱신: 오늘 +good {len(good_new)}건 / +bad {len(bad_new)}건 "
        f"(누적 good {len(data['good'])}건 / bad {len(data['bad'])}건, {RETENTION_DAYS}일 보관)"
    )


def archive_daily_selection(df, selected_col="최종선택", headline_col="헤드라인",
                             source_col="매체명", url_col="URL", reason_col="선정이유"):
    """최종 승인분(V)만 Google Sheet의 '발송이력' 탭에 날짜와 함께 이어붙인다."""
    today_str = datetime.now().strftime("%Y-%m-%d")
    selected = df[df[selected_col].astype(str).str.strip() == "V"]
    if selected.empty:
        log_info("발송이력에 추가할 승인 기사가 없습니다.")
        return

    rows = []
    for _, row in selected.iterrows():
        rows.append([
            today_str,
            str(row.get(headline_col, "")),
            str(row.get(source_col, "")),
            str(row.get(url_col, "")),
            str(row.get(reason_col, "") or ""),
        ])

    try:
        append_rows(SHEET_ID, SHEET_HISTORY, rows)
        log_info(f"🗂️ 발송이력에 {len(rows)}건 아카이브 완료 ({today_str})")
    except Exception as e:
        log_error(f"⚠️ 발송이력 아카이브 실패: {e}")

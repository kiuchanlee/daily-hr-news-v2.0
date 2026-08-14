# src/notify_ready.py
# collect.yml(Job1) 완료 후 "오늘의 후보가 준비됐다"는 알림 메일을 짧게 발송한다.
# 실제 뉴스 리포트가 아니라, 모바일 승인 페이지를 열어 검수해달라는 짧은 안내문.
# 휴대폰 메일 앱이 push 알림을 띄워주는 것을 이용 — 별도의 앱/서버 없이 "알림"을 구현.

import html
import os
import sys
from datetime import datetime

from utils.logger import log_info, log_error
from utils.pipeline_config import EMAIL_RECIPIENTS, SHEET_ID, SHEET_RAW, now_kst, clean_cell
from utils.email_utils import send_html_email
from utils.google_sheet_utils import (read_sheet_as_dataframe, read_enabled_recipients,
                                       seed_recipients_if_missing)
from hra_news_step3_send import build_smtp_config_from_env


def get_candidates() -> list:
    """오늘 업로드된 후보 목록을 [(헤드라인, 매체명, 날짜, 미리보기, 최종선택여부), ...]로 반환.
    조회 실패 시 빈 리스트 (메일에는 건수 '?'로 표시)."""
    try:
        df = read_sheet_as_dataframe(SHEET_ID, SHEET_RAW)
        rows = []
        for _, row in df.iterrows():
            headline = str(row.get("헤드라인", "")).strip()
            if not headline:
                continue
            media = str(row.get("매체명", ""))
            date = clean_cell(row.get("일자", ""))[:10]
            preview = clean_cell(row.get("네이버요약", ""))
            is_selected = str(row.get("최종선택", "")).strip() == "V"
            rows.append((headline, media, date, preview, is_selected))
        return rows
    except Exception as e:
        log_error(f"⚠️ 후보 목록 조회 실패: {e}")
        return []


def build_notification_html(candidates: list, approval_url: str) -> str:
    today_str = now_kst().strftime("%Y-%m-%d")
    candidate_count = len(candidates) if candidates else "?"

    link_html = (
        f'<p style="margin:16px 0 0;"><a href="{approval_url}" '
        f'style="display:inline-block; padding:12px 20px; background-color:#2F5597; '
        f'color:#ffffff; text-decoration:none; border-radius:6px; font-weight:bold;">'
        f"승인 페이지 열기 →</a></p>"
        if approval_url else
        '<p style="margin:16px 0 0; color:#7488A6; font-size:13px;">'
        "(모바일 북마크에 등록해둔 승인 페이지에서 확인해주세요.)</p>"
    )

    if candidates:
        # GPT가 추천한(V) 것을 먼저, 나머지는 뒤에 — 승인 페이지와 동일한 정렬 규칙
        ordered = sorted(candidates, key=lambda c: not c[4])
        item_blocks = []
        for n, (headline, media, date, preview, is_v) in enumerate(ordered, 1):
            meta_bits = " · ".join(x for x in [html.escape(media), html.escape(date)] if x)
            preview_html = (
                f'<div style="font-size:12px; color:#9AA3B5; margin-top:2px;">{html.escape(preview[:120])}</div>'
                if preview else ""
            )
            item_blocks.append(f"""
              <div style="margin-bottom:10px; {"font-weight:bold;" if is_v else "color:#7488A6;"}">
                {"✅ " if is_v else ""}{n}. {html.escape(headline)}
                <div style="font-size:12px; color:#9AA3B5; font-weight:normal;">{meta_bits}</div>
                {preview_html}
              </div>""")
        # <ol>을 쓰면 브라우저/메일앱이 번호를 자동으로 또 붙여서 "1. 1. ..." 처럼 중복되므로,
        # 자동 넘버링이 없는 일반 블록으로 감싸고 번호는 텍스트에 직접 넣은 것만 쓴다.
        list_html = f'<div style="margin:14px 0 0; font-size:13px;">{"".join(item_blocks)}</div>'
    else:
        list_html = ""

    return f"""
    <div style="font-family:'Malgun Gothic',sans-serif; max-width:480px; margin:0 auto; padding:24px;
                border:1px solid #DCE1EC; border-radius:10px;">
      <p style="margin:0 0 8px; color:#2F5597; font-weight:bold; font-size:15px;">HRA센터 HR 뉴스봇</p>
      <p style="margin:0; font-size:16px; color:#0A1F44; font-weight:bold;">
        {today_str} 후보 기사 {candidate_count}건이 준비됐습니다.
      </p>
      <p style="margin:8px 0 0; font-size:13px; color:#4B5768;">
        확인 후 승인해주시면 발송되고, 18시까지 승인이 없으면 현재 선택 상태로 자동 발송됩니다.
        (✅ 표시가 GPT 추천분입니다)
      </p>
      {list_html}
      {link_html}
    </div>
    """


def main():
    candidates = get_candidates()
    candidate_count = len(candidates) if candidates else "?"
    approval_url = os.getenv("APPROVAL_PAGE_URL", "")

    if not EMAIL_RECIPIENTS:
        log_error("⚠️ EMAIL_RECIPIENTS가 없어 준비완료 알림을 건너뜁니다.")
        sys.exit(0)

    smtp_cfg = build_smtp_config_from_env()
    if not smtp_cfg.get("host") or not smtp_cfg.get("user"):
        log_error("⚠️ SMTP 설정이 없어 준비완료 알림을 건너뜁니다.")
        sys.exit(0)

    html = build_notification_html(candidates, approval_url)
    subject = f"[HR뉴스봇] 오늘의 후보 {candidate_count}건 준비완료 — 확인해주세요"
    # 첫 실행이라 '수신자' 탭이 없으면 현재 Secret 값으로 만들어 둔다 (웹앱에서 바로 편집 가능)
    seed_recipients_if_missing(SHEET_ID, EMAIL_RECIPIENTS)
    recipients = read_enabled_recipients(SHEET_ID, EMAIL_RECIPIENTS, kind="notify")
    if os.getenv("TEST_MODE", "").lower() == "true":
        subject = f"[TEST] {subject}"
        recipients = recipients.split(",")[0].strip()  # 테스트는 첫 번째 수신자에게만
    try:
        send_html_email(smtp_cfg, recipients, subject, html)
        log_info("✅ 준비완료 알림 메일 발송")
    except Exception as e:
        # 알림 실패는 전체 파이프라인을 실패시키지 않는다 (본 작업은 이미 끝났으므로).
        log_error(f"⚠️ 준비완료 알림 발송 실패 (무시하고 계속): {e}")


if __name__ == "__main__":
    main()

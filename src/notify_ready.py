# src/notify_ready.py
# collect.yml(Job1) 완료 후 "오늘의 후보가 준비됐다"는 알림 메일을 짧게 발송한다.
# 실제 뉴스 리포트가 아니라, 모바일 승인 페이지를 열어 검수해달라는 짧은 안내문.
# 휴대폰 메일 앱이 push 알림을 띄워주는 것을 이용 — 별도의 앱/서버 없이 "알림"을 구현.

import os
import sys
from datetime import datetime

from utils.logger import log_info, log_error
from utils.pipeline_config import EMAIL_RECIPIENTS, SHEET_ID, SHEET_RAW
from utils.email_utils import send_html_email
from utils.google_sheet_utils import read_sheet_as_dataframe
from hra_news_step3_send import build_smtp_config_from_env


def get_candidates() -> list:
    """오늘 업로드된 후보 목록을 [(헤드라인, 매체명, 최종선택여부), ...]로 반환.
    조회 실패 시 빈 리스트 (메일에는 건수 '?'로 표시)."""
    try:
        df = read_sheet_as_dataframe(SHEET_ID, SHEET_RAW)
        rows = []
        for _, row in df.iterrows():
            headline = str(row.get("헤드라인", "")).strip()
            if not headline:
                continue
            media = str(row.get("매체명", ""))
            is_selected = str(row.get("최종선택", "")).strip() == "V"
            rows.append((headline, media, is_selected))
        return rows
    except Exception as e:
        log_error(f"⚠️ 후보 목록 조회 실패: {e}")
        return []


def build_notification_html(candidates: list, approval_url: str) -> str:
    today_str = datetime.now().strftime("%Y-%m-%d")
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
        ordered = sorted(candidates, key=lambda c: not c[2])
        items_html = "".join(
            f'<li style="margin-bottom:6px; {"font-weight:bold;" if is_v else "color:#7488A6;"}">'
            f'{"✅ " if is_v else ""}{n}. {headline} <span style="font-size:12px; color:#9AA3B5;">({media})</span></li>'
            for n, (headline, media, is_v) in enumerate(ordered, 1)
        )
        list_html = f'<ol style="margin:14px 0 0; padding-left:20px; font-size:13px;">{items_html}</ol>'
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
    try:
        send_html_email(smtp_cfg, EMAIL_RECIPIENTS, subject, html)
        log_info("✅ 준비완료 알림 메일 발송")
    except Exception as e:
        # 알림 실패는 전체 파이프라인을 실패시키지 않는다 (본 작업은 이미 끝났으므로).
        log_error(f"⚠️ 준비완료 알림 발송 실패 (무시하고 계속): {e}")


if __name__ == "__main__":
    main()

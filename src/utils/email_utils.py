# src/utils/email_utils.py
# GAS의 SendEmail.gs + MarketTable.gs를 Python으로 이식.
# 차트(matplotlib) 섹션은 CONFIG.ENABLE_CHARTS가 True일 때만 포함 (v2 1차 버전은 비활성).

import html as html_lib
import smtplib
from datetime import datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.image import MIMEImage
from email.utils import formatdate

from utils.pipeline_config import COLORS, EMAIL_WIDTH, ENABLE_CHARTS, now_kst
from utils.logger import log_info, log_error

C = COLORS


_DAY_NAMES_KOR = ["일", "월", "화", "수", "목", "금", "토"]  # index 0=일(Sun) ... 6=토(Sat)


def _day_kor(date: datetime) -> str:
    """Python weekday()는 월=0..일=6 → 일=0..토=6 순서로 변환."""
    return _DAY_NAMES_KOR[(date.weekday() + 1) % 7]


def format_date_short(raw_date) -> str:
    if not raw_date:
        return ""
    try:
        date = datetime.strptime(str(raw_date)[:10], "%Y-%m-%d")
    except Exception:
        return str(raw_date)
    return f"{date.month}.{date.day}({_day_kor(date)})"


def format_summary_blocks(raw_summary: str, fallback_summary: str = "") -> str:
    """요약결과(■로 구분된 3문단)를 '• 소제목' + 들여쓴 부연설명 블록으로 변환.

    fallback_summary(2026-11-09 추가): raw_summary가 비어있을 때(본문 수집이 끝내 실패해
    GPT 요약 자체를 못 돌린 경우) 보여줄 대체 텍스트 — 네이버 검색 API가 제공하는 짧은
    설명(네이버요약)을 쓴다. 이게 없으면 카드에 헤드라인만 있고 본문이 통째로 빈 채로
    발송돼 보는 사람이 당황스러워하는 문제가 있었음(2026-11-09 사용자 지적)."""
    if not raw_summary:
        if not fallback_summary:
            return ""
        return f"""
      <div style="margin-bottom:18px;">
        <p style="margin:0; font-size:14px; color:{C['textBody']}; line-height:1.6;">{html_lib.escape(fallback_summary)}</p>
      </div>"""
    chunks = [s.strip() for s in str(raw_summary).split("■") if s.strip()]
    html_parts = []
    for chunk in chunks:
        lines = [l.strip() for l in chunk.split("\n") if l.strip()]
        subheading = lines[0] if lines else ""
        paragraph = " ".join(lines[1:])
        html_parts.append(f"""
      <div style="margin-bottom:18px;">
        <p style="margin:0 0 3px; font-size:15px; font-weight:bold; color:{C['primary']};">• {html_lib.escape(subheading)}</p>
        <p style="margin:0 0 0 1em; font-size:14px; color:{C['textBody']}; line-height:1.6;">{html_lib.escape(paragraph)}</p>
      </div>""")
    return "".join(html_parts)


def section_header(text: str, margin_top: int = 32) -> str:
    return f"""
    <table cellpadding="0" cellspacing="0" border="0" style="margin:{margin_top}px 16px 16px; font-family:{C['font']}; mso-table-lspace:0pt; mso-table-rspace:0pt;">
      <tr>
        <td style="width:4px; background-color:{C['primary']}; font-size:1px; line-height:1px;">&nbsp;</td>
        <td style="padding-left:10px; font-size:18px; font-weight:bold; color:{C['textDark']};">{html_lib.escape(text)}</td>
      </tr>
    </table>"""


def sub_block(label: str, content_html: str) -> str:
    return f"""
    <table width="100%" cellpadding="0" cellspacing="0" border="0" style="width:100%; max-width:100%; margin:0 16px 14px; border:1px solid {C['border']}; border-radius:8px; table-layout:fixed; mso-table-lspace:0pt; mso-table-rspace:0pt;">
      <tr>
        <td width="4" style="width:4px; background-color:{C['primary']}; font-size:1px; line-height:1px;">&nbsp;</td>
        <td style="padding:16px; background-color:#FAFBFD;">
          <p style="margin:0 0 14px 0; font-size:14px; font-weight:bold; color:{C['primary']};">{html_lib.escape(label)}</p>
          {content_html}
        </td>
      </tr>
    </table>"""


def build_news_card(item: dict, idx: int) -> str:
    return f"""
    <table width="100%" cellpadding="0" cellspacing="0" border="0" style="width:100%; max-width:100%; margin:0 16px 14px; border:1px solid {C['border']}; border-radius:8px; table-layout:fixed; mso-table-lspace:0pt; mso-table-rspace:0pt;">
      <tr>
        <td width="4" style="width:4px; background-color:{C['primary']}; font-size:1px; line-height:1px;">&nbsp;</td>
        <td style="padding:16px 18px; background-color:#FAFBFD;">
          <table width="100%" cellpadding="0" cellspacing="0" border="0" style="width:100%; max-width:100%; background-color:{C['primaryLight']}; border-radius:10px; margin-bottom:14px; table-layout:fixed; mso-table-lspace:0pt; mso-table-rspace:0pt;">
            <tr>
              <td width="40" style="width:40px; padding:12px 0 12px 12px; vertical-align:middle;">
                <table width="24" height="24" cellpadding="0" cellspacing="0" border="0" style="width:24px; height:24px; max-width:24px; mso-table-lspace:0pt; mso-table-rspace:0pt;">
                  <tr>
                    <td width="24" height="24" align="center" valign="middle" style="width:24px; height:24px; min-width:24px; max-width:24px; background-color:{C['primary']}; border-radius:6px; color:#ffffff; font-size:14px; font-weight:bold; line-height:24px; mso-line-height-rule:exactly;">{idx}</td>
                  </tr>
                </table>
              </td>
              <td style="padding:12px 10px; vertical-align:middle;">
                <p style="margin:0; font-size:16px; font-weight:bold; color:{C['textDark']}; line-height:1.4;">{html_lib.escape(str(item.get('headline', '')))}</p>
              </td>
              <td width="78" style="width:78px; padding:8px 8px 8px 0; vertical-align:middle;">
                <table cellpadding="0" cellspacing="0" border="0" width="100%" style="width:100%; max-width:100%; background-color:{C['primaryLighter']}; border-radius:6px; table-layout:fixed; mso-table-lspace:0pt; mso-table-rspace:0pt;">
                  <tr><td style="padding:6px 8px; text-align:center;">
                    <p style="margin:0; font-size:12px; color:#3A5A8C; font-weight:bold; white-space:nowrap;">{html_lib.escape(str(item.get('source', '')))}</p>
                    <p style="margin:2px 0 0; font-size:12px; color:#7488A6; white-space:nowrap;">{format_date_short(item.get('date'))}</p>
                  </td></tr>
                </table>
              </td>
            </tr>
          </table>
          {format_summary_blocks(item.get('summary', ''), item.get('shortSummary', ''))}
          <p style="margin:10px 0 0; text-align:right;">
            <a href="{html_lib.escape(str(item.get('url', '')))}" style="font-size:11.5px; color:{C['primary']}; text-decoration:none; font-weight:bold;"> 기사 원문 보기 →</a>
          </p>
        </td>
      </tr>
    </table>"""


def build_daily_summary_block(paragraph: str | None) -> str:
    """'SUMMARY' 배너 박스 HTML. **키워드**를 굵게+색상으로 변환. paragraph가 None이면 빈 문자열."""
    if not paragraph:
        return ""
    import re
    highlighted = re.sub(
        r"\*\*(.+?)\*\*",
        lambda m: f"<strong style=\"color:{C['primary']};\">{html_lib.escape(m.group(1))}</strong>",
        html_lib.escape(paragraph),
    )
    return f"""
    <table width="100%" cellpadding="0" cellspacing="0" border="0" style="width:100%; max-width:100%; margin:0 16px 20px; border:1px solid {C['border']}; border-radius:8px; table-layout:fixed; mso-table-lspace:0pt; mso-table-rspace:0pt;">
      <tr>
        <td width="4" style="width:4px; background-color:{C['primary']}; font-size:1px; line-height:1px;">&nbsp;</td>
        <td style="padding:18px; background-color:{C['primaryLight']};">
          <p style="margin:0; font-size:14px; color:{C['textDark']}; line-height:1.75;">{highlighted}</p>
        </td>
      </tr>
    </table>"""


def _to_float(v) -> float:
    """Sheet 셀 표시값을 숫자로 변환. 개별종목처럼 콤마가 섞인 '642,000'/'+12,000' 같은
    형식도 지원 (지수 섹션은 콤마 없이 '6358'처럼 표시되지만, 종목 섹션은 천단위 콤마가
    포함된 셀 서식이라 float()가 그냥은 실패했었음)."""
    return float(str(v).replace(",", "").strip())


def build_stat_tile(row, colspan=None, unit: str = "") -> str:
    item_name = str(row[1])
    try:
        price = f"{round(_to_float(row[2])):,}"
        change_val = _to_float(row[3])
        pct_val = _to_float(row[4])
    except (ValueError, IndexError):
        return ""
    # 단위 표기: 환율은 "1,416원/달러", 개별종목은 "43,300원" (unit 인자로 전달됨).
    # 지수(KOSPI/S&P500 등)는 단위 없음.
    if not unit and "환율" in item_name:
        unit = "원/달러"
    price = f"{price}{unit}"
    is_positive = change_val >= 0
    color = C["up"] if is_positive else C["down"]
    tint = C["upTint"] if is_positive else C["downTint"]
    sign = "+" if is_positive else "-"
    change_abs = f"{round(abs(change_val)):,}"
    pct_abs = f"{abs(pct_val):.1f}"
    colspan_attr = f' colspan="{colspan}"' if colspan else ""

    return f"""
    <td width="50%"{colspan_attr} style="width:50%; padding:6px;">
      <table width="100%" cellpadding="0" cellspacing="0" border="0" style="width:100%; max-width:100%; border:1px solid {C['border']}; border-radius:8px; table-layout:fixed; mso-table-lspace:0pt; mso-table-rspace:0pt;">
        <tr><td style="padding:16px; text-align:center; background-color:#ffffff;">
          <p style="margin:0 0 10px; font-size:14px; font-weight:bold; color:{C['primary']}; letter-spacing:0.3px;">{html_lib.escape(item_name)}</p>
          <p style="margin:0 0 8px; font-size:19px; font-weight:bold; color:{C['textDark']};">{price}</p>
          <span style="display:inline-block; font-size:12px; font-weight:bold; color:{color}; background-color:{tint}; padding:3px 10px; border-radius:10px;">{sign}{change_abs} ({pct_abs}%)</span>
        </td></tr>
      </table>
    </td>"""


def build_tile_grid(rows, unit: str = "") -> str:
    if not rows:
        return ""
    html_out = '<table width="100%" cellpadding="0" cellspacing="0" border="0" style="width:100%; max-width:100%; table-layout:fixed; mso-table-lspace:0pt; mso-table-rspace:0pt;">'
    for r in range(0, len(rows), 2):
        has_second = r + 1 < len(rows)
        html_out += "<tr>"
        html_out += build_stat_tile(rows[r], colspan=None if has_second else 2, unit=unit)
        if has_second:
            html_out += build_stat_tile(rows[r + 1], unit=unit)
        html_out += "</tr>"
    html_out += "</table>"
    return html_out


def build_stock_section(stock_rows) -> str:
    if not stock_rows:
        return ""
    first, rest = stock_rows[0], stock_rows[1:]
    out = f"""<table width="100%" cellpadding="0" cellspacing="0" border="0" style="width:100%; max-width:100%; table-layout:fixed; mso-table-lspace:0pt; mso-table-rspace:0pt;">
    <tr>{build_stat_tile(first, colspan=2, unit="원")}</tr>
  </table>"""
    out += build_tile_grid(rest, unit="원")  # 개별종목은 원 단위 표기
    return out


def get_market_groups(market_data: list) -> dict:
    """금융시장 시트 구조: [구분, 항목, 전일종가, 전월말比, 등락률]. GAS의 getMarketGroups_와 동일."""
    def extract(start, end):
        rows = []
        for i in range(start, min(end + 1, len(market_data))):
            if market_data[i] and len(market_data[i]) > 1 and market_data[i][1]:
                rows.append(market_data[i])
        return rows

    return {"market": extract(2, 5), "stock": extract(6, 10)}


def build_email_body(formatted_date: str, news_items: list, market_groups: dict, daily_summary_paragraph) -> str:
    W = EMAIL_WIDTH
    inner = f"""
    <table width="100%" cellpadding="0" cellspacing="0" border="0" style="width:100%; max-width:100%; background-color:#ffffff; font-family:{C['font']}; table-layout:fixed; mso-table-lspace:0pt; mso-table-rspace:0pt;">
      <tr>
        <td style="background-color:{C['primary']}; padding:36px 24px; text-align:center;">
          <p style="margin:0 0 8px; color:#A9C2E8; font-size:14px; letter-spacing:3px; font-weight:bold;">HRA센터</p>
          <p style="margin:0; color:#ffffff; font-size:24px; font-weight:bold;">HR 소식 및 금융시장 동향</p>
          <p style="margin:10px 0 0; color:#CFDCF0; font-size:14px;">{html_lib.escape(formatted_date)}</p>
        </td>
      </tr>
      <tr>
        <td style="padding:12px 24px 0; text-align:right;">
          <p style="margin:0; font-size:14px; color:{C['textMuted']}; font-style:italic;">* 본 자료는 AI를 기반으로 데이터를 수집 및 가공하여 작성되었습니다.</p>
        </td>
      </tr>
    </table>
    """

    inner += section_header("1. Summary", 24)
    inner += build_daily_summary_block(daily_summary_paragraph)

    inner += section_header("2. 인사·노무 관련 뉴스")
    if not news_items:
        inner += f"""
      <table width="100%" cellpadding="0" cellspacing="0" border="0" style="width:100%; max-width:100%; margin:0 16px 24px; font-family:{C['font']}; table-layout:fixed; mso-table-lspace:0pt; mso-table-rspace:0pt;">
        <tr><td style="padding:20px; text-align:center; color:{C['textMuted']}; font-size:13px; background-color:{C['primaryLight']}; border:1px solid {C['border']}; border-radius:8px;">
          발송할 뉴스가 없습니다.
        </td></tr>
      </table>"""
    else:
        for i, item in enumerate(news_items, 1):
            inner += build_news_card(item, i)

    inner += section_header("3. 금융시장 동향")
    inner += sub_block("[주가지수 및 환율]", build_tile_grid(market_groups.get("market", [])))
    inner += sub_block("[개별 종목]", build_stock_section(market_groups.get("stock", [])))
    if ENABLE_CHARTS:
        from utils.chart_utils import build_chart_grid_html
        inner += sub_block("[주요 지수 차트]", build_chart_grid_html())

    inner += f"""
    <table width="100%" cellpadding="0" cellspacing="0" border="0" style="width:100%; max-width:100%; font-family:{C['font']}; table-layout:fixed; mso-table-lspace:0pt; mso-table-rspace:0pt;">
      <tr><td style="border-top:1px solid #EEF1F8; padding:18px 24px; text-align:center;">
        <p style="margin:0; font-size:11px; color:#B0B8C9;">ⓒ Samsung Fire &amp; Marine Insurance · HRA Center</p>
      </td></tr>
    </table>
    """

    return f"""
    <table width="{W}" cellpadding="0" cellspacing="0" border="0" align="center" style="width:100%; max-width:{W}px; table-layout:fixed; mso-table-lspace:0pt; mso-table-rspace:0pt;">
      <tr><td>{inner}</td></tr>
    </table>"""


def get_formatted_date_for_tomorrow(override_date: str | None = None) -> tuple[str, str]:
    """GAS 원본과 동일하게 '내일(발송 대상일)' 날짜를 제목/헤더에 사용.

    override_date: "YYYY-MM-DD" 형식이면 그 날짜를 발송 대상일로 대신 사용한다
    (2026-11-09 추가). 작업이 늦어져 당일에 발송하게 되는 경우, 자동 계산되는 "내일"
    날짜가 실제 발송 대상일과 안 맞아 승인 화면에서 수동으로 고를 수 있게 한 것 —
    이 날짜는 이메일 제목/헤더 표시에만 쓰이고, 발송이력/중복발송가드/아카이브 등
    내부 기록은 영향받지 않는다(그쪽은 지금처럼 실제 실행일 기준 그대로).
    형식이 안 맞거나 비어있으면 조용히 기존 기본값(내일)으로 폴백한다."""
    target = now_kst() + timedelta(days=1)
    if override_date:
        try:
            target = datetime.strptime(override_date.strip(), "%Y-%m-%d")
        except ValueError:
            log_error(f"⚠️ target_date 형식 오류({override_date}) — 기본값(내일)으로 진행")
    day_kor = _day_kor(target)
    formatted = f"{target.month}월 {target.day}일 ({day_kor})"
    subject = f"[{target.month}/{target.day}({day_kor})] HR 소식 및 금융시장 동향"
    return formatted, subject


def send_html_email(smtp_cfg: dict, recipients: str, subject: str, html_body: str, inline_images: dict | None = None, dry_run: bool = False):
    """SMTP로 HTML 이메일 발송. inline_images: {"chartImage0": bytes, ...} (cid로 참조됨).
    dry_run=True면 실제 발송 없이 로그만 남김 (재발송 워크플로우의 --dry-run용)."""
    if dry_run:
        log_info(f"[dry-run] 이메일 발송 생략 — 제목: {subject}, 수신자: {recipients}")
        return

    msg = MIMEMultipart("related")
    msg["Subject"] = subject
    msg["From"] = smtp_cfg.get("sender", smtp_cfg.get("user", ""))
    msg["To"] = recipients
    msg["Date"] = formatdate(localtime=True)

    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText(html_body, "html", "utf-8"))
    msg.attach(alt)

    for cid, img_bytes in (inline_images or {}).items():
        img = MIMEImage(img_bytes)
        img.add_header("Content-ID", f"<{cid}>")
        img.add_header("Content-Disposition", "inline", filename=f"{cid}.png")
        msg.attach(img)

    host = smtp_cfg["host"]
    port = smtp_cfg.get("port", 587)
    use_tls = smtp_cfg.get("use_tls", True)

    with smtplib.SMTP(host, port, timeout=20) as server:
        if use_tls:
            server.starttls()
        if smtp_cfg.get("user") and smtp_cfg.get("password"):
            server.login(smtp_cfg["user"], smtp_cfg["password"])
        recipient_list = [r.strip() for r in recipients.split(",") if r.strip()]
        server.sendmail(msg["From"], recipient_list, msg.as_string())

    log_info(f"✅ 이메일이 발송되었습니다. (수신: {recipients})")

# src/utils/chart_utils.py
# GAS의 markettable.gs 중 차트 부분(getChartInlineImages_)을 matplotlib로 대체하기 위한 모듈.
#
# ⚠️ 미완성 상태: "금융시장" 시트에서 어느 range가 4개 차트(삼성화재 주가/원달러 환율/
#   KOSPI/S&P500)의 시계열 히스토리 데이터인지 아직 확인하지 못했다. GAS 원본은 시트에
#   이미 그려진 차트 객체를 이미지로 캡처했을 뿐, 그 차트가 참조하는 원본 데이터 range는
#   이 코드만 봐서는 알 수 없었다.
#
# 사용법: MARKET_HISTORY_RANGES를 실제 시트 구조에 맞게 채운 뒤,
#         pipeline_config.ENABLE_CHARTS = True 로 바꾸면 활성화된다.
#         (values: [(날짜, 값), ...] 형태의 gspread range를 반환한다고 가정)

import io
from utils.pipeline_config import CHART_NAMES, SHEET_ID, SHEET_MARKET
from utils.google_sheet_utils import gc
from utils.logger import log_error

# 예시 placeholder — 실제 시트에서 시계열이 있는 range로 교체 필요
MARKET_HISTORY_RANGES = {
    "삼성화재 주가": None,
    "원/달러 환율": None,
    "KOSPI": None,
    "S&P500": None,
}


def _fetch_history(range_a1: str):
    if not range_a1:
        return None
    try:
        sheet = gc.open_by_key(SHEET_ID)
        worksheet = sheet.worksheet(SHEET_MARKET)
        return worksheet.get(range_a1)
    except Exception as e:
        log_error(f"⚠️ 차트 히스토리 데이터 조회 실패({range_a1}): {e}")
        return None


def _render_line_chart(dates, values, title: str) -> bytes:
    import matplotlib
    matplotlib.use("Agg")  # GitHub Actions 등 헤드리스 환경용
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(4, 2.4), dpi=150)
    ax.plot(dates, values, color="#2F5597", linewidth=1.8)
    ax.set_title(title, fontsize=10)
    ax.tick_params(axis="x", labelsize=6, rotation=45)
    ax.tick_params(axis="y", labelsize=7)
    fig.tight_layout()

    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


def get_chart_inline_images() -> dict:
    """반환: {"chartImage0": bytes, "chartImage1": bytes, ...}. 데이터 없으면 빈 dict."""
    images = {}
    for i, name in enumerate(CHART_NAMES):
        range_a1 = MARKET_HISTORY_RANGES.get(name)
        rows = _fetch_history(range_a1)
        if not rows:
            continue
        try:
            dates = [r[0] for r in rows]
            values = [float(r[1]) for r in rows]
            images[f"chartImage{i}"] = _render_line_chart(dates, values, name)
        except Exception as e:
            log_error(f"⚠️ 차트 생성 실패({name}): {e}")
    return images


def build_chart_grid_html() -> str:
    """이메일 본문에 들어갈 2x2 차트 그리드 HTML. 이미지 자체는 send_html_email의
    inline_images로 별도 첨부되고, 여기서는 cid 참조만 만든다."""
    from utils.pipeline_config import COLORS
    C = COLORS
    cells = []
    for i, name in enumerate(CHART_NAMES):
        cells.append(f"""
    <td width="50%" style="width:50%; padding:6px;">
      <table width="100%" cellpadding="0" cellspacing="0" border="0" style="width:100%; max-width:100%; border:1px solid {C['border']}; border-radius:8px; table-layout:fixed; mso-table-lspace:0pt; mso-table-rspace:0pt;">
        <tr><td style="padding:14px; text-align:center; background-color:#ffffff;">
          <p style="margin:0 0 8px; font-size:14px; font-weight:bold; color:{C['primary']}; letter-spacing:0.3px;">{name}</p>
          <img src="cid:chartImage{i}" style="max-width:100%; margin-top:0;">
        </td></tr>
      </table>
    </td>""")
    rows_html = f"<tr>{cells[0]}{cells[1]}</tr><tr>{cells[2]}{cells[3]}</tr>" if len(cells) >= 4 else "".join(cells)
    return f"""<table width="100%" cellpadding="0" cellspacing="0" border="0" style="width:100%; max-width:100%; table-layout:fixed; mso-table-lspace:0pt; mso-table-rspace:0pt;">{rows_html}</table>"""

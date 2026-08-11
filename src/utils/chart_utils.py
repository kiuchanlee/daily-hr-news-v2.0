# src/utils/chart_utils.py
# GAS의 markettable.gs 중 차트 부분(getChartInlineImages_)을 matplotlib로 대체.
#
# 데이터 소스: "금융시장" 시트가 아니라 별도의 "차트" 시트(SHEET_CHART)에 있음.
# 구조: 삼성화재/원달러환율/KOSPI/S&P500이 각각 (Date, Close) 2열씩, A~H열에 순서대로 나열됨
# (헤더가 1행, 데이터는 2행부터). 원본은 이 시트를 GOOGLEFINANCE 수식으로 채워서 유지했음 —
# 새 테스트 Sheet에도 동일한 수식(또는 값)을 채워야 차트가 그려짐. 데이터가 비어 있으면
# 조용히 빈 dict를 반환하므로(에러 아님), 이메일에는 해당 차트 섹션만 생략됨.

import io
from utils.pipeline_config import CHART_NAMES, SHEET_ID, SHEET_CHART
from utils.google_sheet_utils import gc
from utils.logger import log_error

# CHART_NAMES 순서(삼성화재 주가/원달러환율/KOSPI/S&P500)에 맞춘 A1 range.
# 200행이면 넉넉히 몇 달치 — 실제 데이터가 더 적으면 빈 셀은 자동으로 걸러냄.
MARKET_HISTORY_RANGES = {
    "삼성화재 주가": "A3:B200",
    "원/달러 환율": "C3:D200",
    "KOSPI": "E3:F200",
    "S&P500": "G3:H200",
}


def _is_numeric(s) -> bool:
    try:
        float(str(s).replace(",", ""))
        return True
    except ValueError:
        return False


def _clean_rows(rows):
    # 빈 셀/헤더 텍스트("Date","Close" 등)/짝 안 맞는 행 제거 — 종가 값이 실제 숫자인 행만 사용
    return [r for r in (rows or []) if len(r) >= 2 and str(r[0]).strip() and _is_numeric(r[1])] or None


def _fetch_all_histories() -> dict:
    """4개 차트의 range를 한 번의 batch_get API 호출로 가져온다.
    (각각 open_by_key+worksheet+get을 따로 부르면 API 호출이 늘어나서 할당량에
    걸려 뒤쪽 차트가 조용히 실패하는 경우가 있었음 — 한 번에 묶어서 안정성 확보.)"""
    names = list(MARKET_HISTORY_RANGES.keys())
    ranges = list(MARKET_HISTORY_RANGES.values())
    try:
        sheet = gc.open_by_key(SHEET_ID)
        worksheet = sheet.worksheet(SHEET_CHART)
        results = worksheet.batch_get(ranges)
    except Exception as e:
        log_error(f"⚠️ 차트 히스토리 데이터 조회 실패: {e}")
        return {}
    return {name: _clean_rows(rows) for name, rows in zip(names, results)}


def _format_man(v) -> str:
    """10000으로 나눠 '만' 단위로 표기 (예: 700000 → '70만', 675000 → '67.5만')."""
    man = v / 10000
    if abs(man - round(man)) < 1e-9:
        return f"{int(round(man))}만"
    return f"{man:.1f}만"


def _render_line_chart(dates, values, title: str) -> bytes:
    # title은 이미지에 안 그림 — 헤드리스 리눅스 러너엔 한글 폰트가 없어서 깨진 글자(□□□)로
    # 나오는데, 어차피 HTML 쪽(build_chart_grid_html)에 차트명이 이미 표시되므로 생략해도 무방.
    import matplotlib
    matplotlib.use("Agg")  # GitHub Actions 등 헤드리스 환경용
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter, MaxNLocator

    fig, ax = plt.subplots(figsize=(4.4, 2.8), dpi=150)

    x_idx = list(range(len(dates)))
    ax.plot(x_idx, values, color="#2F5597", linewidth=1.8, marker="o", markersize=3.5)

    # x축 라벨이 많으면 겹치므로, 최대 6~7개 정도만 남기고 나머지는 숨김
    step = max(1, len(dates) // 6)
    tick_idx = x_idx[::step]
    ax.set_xticks(tick_idx)
    ax.set_xticklabels([dates[i] for i in tick_idx], rotation=45, fontsize=12)

    ax.tick_params(axis="y", labelsize=14)
    ax.yaxis.set_major_locator(MaxNLocator(nbins=6))  # 축 눈금 자동으로 적당히 나눔
    if title == "삼성화재 주가":
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: _format_man(v)))  # 만원 단위 (70만, 67.5만)
    else:
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:,.0f}"))  # 1,000단위 콤마
    fig.tight_layout()

    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


def get_chart_inline_images() -> dict:
    """반환: {"chartImage0": bytes, "chartImage1": bytes, ...}. 데이터 없으면 빈 dict."""
    from utils.logger import log_info

    histories = _fetch_all_histories()
    images = {}
    for i, name in enumerate(CHART_NAMES):
        rows = histories.get(name)
        if not rows:
            log_info(f"ℹ️ 차트 데이터 없음({name}) → 이 차트는 건너뜀 (range: {MARKET_HISTORY_RANGES.get(name)})")
            continue
        try:
            dates = [r[0] for r in rows]
            values = [float(str(r[1]).replace(",", "")) for r in rows]
            images[f"chartImage{i}"] = _render_line_chart(dates, values, name)
            log_info(f"✅ 차트 생성 완료({name}): {len(values)}개 포인트")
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

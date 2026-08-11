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

# CHART_NAMES 순서(삼성화재 주가/원달러환율/KOSPI/S&P500)에 맞춘, "차트" 시트 안에서의
# (날짜열, 종가열) 0-based 컬럼 인덱스. A=0,B=1,C=2,D=3,E=4,F=5,G=6,H=7.
CHART_COLUMNS = {
    "삼성화재 주가": (0, 1),
    "원/달러 환율": (2, 3),
    "KOSPI": (4, 5),
    "S&P500": (6, 7),
}
DATA_START_ROW = 3  # 1행: 계열명(삼성화재/환율/kospi/snp), 2행: Date/Close 헤더, 3행부터 실데이터


def _is_numeric(s) -> bool:
    try:
        float(str(s).replace(",", ""))
        return True
    except ValueError:
        return False


def _fetch_all_histories() -> dict:
    """'차트' 시트 전체를 한 번에 통째로 읽어서(get_all_values), Python에서 직접
    열 위치로 잘라낸다. range별로 따로/batch_get으로 조회했을 때 일부만 빈 값이
    돌아오는 문제가 있어서, 가장 단순하고 예측 가능한 방식으로 바꿈."""
    from utils.logger import log_info

    try:
        sheet = gc.open_by_key(SHEET_ID)
        worksheet = sheet.worksheet(SHEET_CHART)
        grid = worksheet.get_all_values()
    except Exception as e:
        log_error(f"⚠️ 차트 히스토리 데이터 조회 실패: {e}")
        return {}

    # 진단용: 실제로 뭘 읽어왔는지 그대로 로그에 남김 (원인 파악 후 제거해도 됨)
    log_info(f"🔍 [디버그] '{SHEET_CHART}' 시트 총 {len(grid)}행 로드됨. 1~5행 원본: {grid[:5]}")

    data_rows = grid[DATA_START_ROW - 1:]  # 3행부터 (0-based 인덱스 2부터)
    histories = {}
    for name, (date_col, close_col) in CHART_COLUMNS.items():
        rows = []
        for row in data_rows:
            if len(row) <= close_col:
                continue
            date_v, close_v = row[date_col], row[close_col]
            if str(date_v).strip() and _is_numeric(close_v):
                rows.append([date_v, close_v])
        histories[name] = rows or None
    return histories


def _format_man(v) -> str:
    """10000으로 나눠 '만' 단위로 표기 (예: 700000 → '70만', 675000 → '67.5만')."""
    man = v / 10000
    if abs(man - round(man)) < 1e-9:
        return f"{int(round(man))}만"
    return f"{man:.1f}만"


_korean_font_ready = False


def _setup_korean_font():
    """matplotlib이 한글(예: '만')을 깨진 글자(□) 없이 그리도록 나눔고딕 폰트를 등록.
    send.yml에서 `apt-get install fonts-nanum`으로 폰트 파일 자체는 이미 설치해두고,
    여기서는 matplotlib의 폰트 매니저에 그 파일을 추가하고 기본 폰트로 지정만 한다.
    폰트 파일이 없는 환경(로컬 등)에서는 조용히 넘어가고 기존처럼 한글 없는 텍스트만 정상 표시."""
    global _korean_font_ready
    if _korean_font_ready:
        return
    import glob
    import matplotlib.font_manager as fm
    import matplotlib.pyplot as plt

    candidates = glob.glob("/usr/share/fonts/truetype/nanum/*.ttf")
    if candidates:
        for path in candidates:
            fm.fontManager.addfont(path)
        font_name = fm.FontProperties(fname=candidates[0]).get_name()
        plt.rcParams["font.family"] = font_name
    plt.rcParams["axes.unicode_minus"] = False  # 한글 폰트 사용 시 마이너스 기호 깨짐 방지
    _korean_font_ready = True


def _render_line_chart(dates, values, title: str) -> bytes:
    # title은 이미지에 안 그림 — HTML 쪽(build_chart_grid_html)에 차트명이 이미 표시되므로
    # 이미지 안에는 중복으로 안 넣음 (한글 폰트는 아래에서 별도로 설정함).
    import matplotlib
    matplotlib.use("Agg")  # GitHub Actions 등 헤드리스 환경용
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter, MaxNLocator

    _setup_korean_font()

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
            col = CHART_COLUMNS.get(name)
            log_info(f"ℹ️ 차트 데이터 없음({name}) → 이 차트는 건너뜀 (열 인덱스: {col})")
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

# src/utils/chart_utils.py
# GAS의 markettable.gs 중 차트 부분(getChartInlineImages_)을 matplotlib로 대체.
#
# 데이터 소스: Google Sheet의 "차트" 탭(GOOGLEFINANCE)이 KOSPI/S&P500에서 간헐적으로
# 빈 값/#N/A를 반환하는 문제가 있어(세 가지 다른 조회 방식으로 확인해도 재현됨),
# yfinance(Yahoo Finance)를 직접 호출하는 방식으로 교체했다. 우리 코드가 재시도를
# 직접 제어할 수 있고, Sheet 서식/수식 상태에 의존하지 않는다.
# 개별 티커가 실패해도 그 차트만 조용히 생략하고(에러 아님) 나머지는 정상 발송됨.

import io
import time
from utils.pipeline_config import CHART_NAMES
from utils.logger import log_error, log_info

# CHART_NAMES 순서(삼성화재 주가/원달러환율/KOSPI/S&P500)에 맞춘 yfinance 티커.
# 한국 거래소 종목/지수는 .KS 접미사(개별종목) 또는 ^접두사(지수)로 조회.
CHART_TICKERS = {
    "삼성화재 주가": "000810.KS",
    "원/달러 환율": "KRW=X",
    "KOSPI": "^KS11",
    "S&P500": "^GSPC",
}
HISTORY_PERIOD = "1mo"  # 최근 약 1개월치 (2026-08-13, 2mo에서 축소 — 사용자 요청)
MAX_RETRIES = 2


def _fetch_ticker_history(ticker: str):
    """yfinance로 (날짜문자열, 종가) 리스트를 가져온다. 일시적 오류에 대비해 짧게 재시도."""
    import yfinance as yf

    last_error = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            hist = yf.Ticker(ticker).history(period=HISTORY_PERIOD)
            if hist is None or hist.empty:
                raise ValueError("빈 응답")
            # %-m/%-d 같은 플랫폼 종속 strftime 플래그 대신 직접 조립 (Windows에서도 동일하게 동작)
            rows = [
                (f"{idx.month}/{idx.day}" if hasattr(idx, "month") else str(idx), float(close))
                for idx, close in hist["Close"].items()
            ]
            return rows
        except Exception as e:
            last_error = e
            if attempt < MAX_RETRIES:
                time.sleep(2)
    log_error(f"⚠️ yfinance 조회 실패({ticker}), {MAX_RETRIES}회 재시도 후 포기: {last_error}")
    return None


def _fetch_all_histories() -> dict:
    histories = {}
    for name, ticker in CHART_TICKERS.items():
        rows = _fetch_ticker_history(ticker)
        histories[name] = rows
        if rows:
            log_info(f"✅ 히스토리 조회 완료({name}/{ticker}): {len(rows)}개 포인트")
    return histories


def _write_histories_to_sheet(histories: dict):
    """yfinance로 받아온 값을 '차트' 시트에 그대로 기록해 기록을 남긴다 (기존 A~H열 구조 유지:
    삼성화재/환율/KOSPI/S&P500이 각각 Date,Close 2열씩). 이건 우리가 이미 가져온 고정값을
    그대로 쓰는 것이라, GOOGLEFINANCE 수식 자체의 변동성 문제와는 무관 — 실패해도(예: 시트
    접근 권한 문제) 이메일 발송에는 영향 없도록 항상 예외를 삼킨다."""
    try:
        from utils.pipeline_config import SHEET_ID, SHEET_CHART
        from utils.google_sheet_utils import gc

        names = list(CHART_TICKERS.keys())
        max_len = max((len(histories.get(n) or []) for n in names), default=0)
        if max_len == 0:
            log_info("ℹ️ 차트 데이터가 전부 없어서 '차트' 시트 기록을 건너뜁니다.")
            return

        header1 = []
        header2 = []
        for n in names:
            label = n.replace(" 주가", "").replace("원/달러 ", "")
            header1 += [label, ""]
            header2 += ["Date", "Close"]

        data_rows = []
        for i in range(max_len):
            row = []
            for n in names:
                rows = histories.get(n) or []
                if i < len(rows):
                    row += [rows[i][0], rows[i][1]]
                else:
                    row += ["", ""]
            data_rows.append(row)

        grid = [header1, header2] + data_rows

        sheet = gc.open_by_key(SHEET_ID)
        worksheet = sheet.worksheet(SHEET_CHART)
        worksheet.clear()
        worksheet.update("A1", grid, value_input_option="USER_ENTERED")
        log_info(f"🗂️ '{SHEET_CHART}' 시트에 yfinance 값 기록 완료 ({max_len}행)")
    except Exception as e:
        log_error(f"⚠️ '차트' 시트 기록 실패 (이메일 발송에는 영향 없음): {e}")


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
    if tick_idx[-1] != x_idx[-1]:  # 가장 최근(오늘) 날짜가 thinning으로 빠지면 항상 다시 포함
        # 바로 앞 라벨과 너무 가까우면(예: 원/달러처럼 데이터 포인트 수가 딱 안 맞아떨어지는
        # 경우) 겹쳐 보이므로, 그 경우엔 앞 라벨을 빼고 최신 날짜로 교체한다.
        min_gap = max(1, step // 2)
        if len(tick_idx) > 1 and (x_idx[-1] - tick_idx[-1]) < min_gap:
            tick_idx = tick_idx[:-1]
        tick_idx = tick_idx + [x_idx[-1]]
    ax.set_xticks(tick_idx)
    ax.set_xticklabels([dates[i] for i in tick_idx], rotation=45, fontsize=13)  # +10% (12→13)

    ax.tick_params(axis="y", labelsize=15)  # +10% (14→15)
    value_fmt = _format_man if title == "삼성화재 주가" else (lambda v: f"{v:,.0f}")
    if title == "삼성화재 주가":
        # 눈금을 5만원 배수로 고정 — MaxNLocator가 2.5만 같은 어중간한 간격을 고르면
        # "67.5만"처럼 소수점 라벨이 생기는 문제 방지 (5만/10만 단위만 표기)
        from matplotlib.ticker import MultipleLocator
        ax.yaxis.set_major_locator(MultipleLocator(50000))
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: _format_man(v)))  # 만원 단위 (70만)
    else:
        ax.yaxis.set_major_locator(MaxNLocator(nbins=6))  # 축 눈금 자동으로 적당히 나눔
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:,.0f}"))  # 1,000단위 콤마

    # 최고점/최저점 값 라벨. 위아래로 그릴 공간을 미리 넉넉히 확보해서(y축 여백) 그래프
    # 밖으로 잘리거나 선/마커와 겹치지 않게 한다.
    ymin, ymax = min(values), max(values)
    yr = (ymax - ymin) or (abs(ymax) * 0.05 or 1)
    y_lo, y_hi = ymin - yr * 0.12, ymax + yr * 0.18
    if title == "삼성화재 주가":
        # y축 범위를 5만원 배수 경계로 스냅 — MultipleLocator(50000) 눈금이 범위 안에
        # 1개만 걸려 축이 허전해지는 것 방지 + 최저점 라벨이 축 아래로 잘리는 것 방지
        import math
        y_lo = math.floor(y_lo / 50000) * 50000
        y_hi = math.ceil(y_hi / 50000) * 50000
    ax.set_ylim(y_lo, y_hi)

    max_i = values.index(ymax)
    min_i = values.index(ymin)
    ax.annotate(value_fmt(values[max_i]), (x_idx[max_i], values[max_i]),
                textcoords="offset points", xytext=(0, 9), ha="center",
                fontsize=13, fontweight="bold", color="#C0392B")  # +20% (11→13)
    if min_i != max_i:
        ax.annotate(value_fmt(values[min_i]), (x_idx[min_i], values[min_i]),
                    textcoords="offset points", xytext=(0, -14), ha="center",
                    fontsize=13, fontweight="bold", color="#2F5597")  # +20% (11→13)

    # 보조 그리드라인 (x/y축 눈금 기준, 데이터 선보다 뒤로 깔림)
    ax.grid(True, axis="both", color="#D9D9D9", linewidth=0.6, alpha=0.7)
    ax.set_axisbelow(True)

    fig.tight_layout()

    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


def get_chart_inline_images() -> dict:
    """반환: {"chartImage0": bytes, "chartImage1": bytes, ...}. 데이터 없으면 빈 dict."""
    histories = _fetch_all_histories()
    _write_histories_to_sheet(histories)
    images = {}
    for i, name in enumerate(CHART_NAMES):
        rows = histories.get(name)
        if not rows:
            log_info(f"ℹ️ 차트 데이터 없음({name}) → 이 차트는 건너뜀 ({CHART_TICKERS.get(name)})")
            continue
        try:
            dates = [r[0] for r in rows]
            values = [r[1] for r in rows]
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

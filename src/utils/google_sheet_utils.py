
# src/utils/google_sheet_utils.py

from gspread_dataframe import set_with_dataframe, get_as_dataframe
from google.oauth2.service_account import Credentials
import gspread
from datetime import datetime, timedelta
from utils.pipeline_config import now_kst
from utils.logger import log_error  # logger는 pipeline_config만 참조하므로 순환 임포트 없음

SCOPES = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
creds = Credentials.from_service_account_file("creds.json", scopes=SCOPES)
gc = gspread.authorize(creds)


def apply_table_borders(worksheet, header_row: int, n_data_rows: int, n_cols: int,
                         header_span: int = 1):
    """데이터가 채워진 범위에만 격자 테두리를 그리고, 그 아래 남은 범위의 테두리는 지운다.

    왜 필요한가: 코드가 매일 쓰는 행 수가 달라지는데(29건/50건 등), 시트에 테두리를 고정으로
    그려두면 데이터가 적은 날엔 빈 칸에도 표가 남아 실제보다 커 보인다. 반대로 안 그리면
    행이 늘어난 날 표가 안 따라온다. 그래서 쓸 때마다 실제 행 수에 맞춰 다시 그린다.

    ⚠️ 이 함수는 Sheets API의 updateBorders만 사용하므로 **테두리 외의 서식은 건드리지 않는다**
    (헤더 굵게, 셀 배경색, 글꼴, 숫자 서식, 열 너비 등은 그대로 유지됨).
    조건부 서식으로는 테두리를 지정할 수 없어서 API로 처리하는 것.

    header_row: 1-based 헤더 시작 행 / header_span: 헤더가 차지하는 행 수(차트 탭은 2)
    실패해도 데이터는 이미 저장된 뒤이므로 예외를 삼키고 경고만 남긴다."""
    try:
        thin = {"style": "SOLID", "color": {"red": 0.75, "green": 0.75, "blue": 0.75}}
        thick = {"style": "SOLID_THICK", "color": {"red": 0.4, "green": 0.4, "blue": 0.4}}
        none = {"style": "NONE"}
        sid = worksheet.id

        def rng(start_row_0, end_row_0, end_col_0):
            return {"sheetId": sid, "startRowIndex": start_row_0, "endRowIndex": end_row_0,
                    "startColumnIndex": 0, "endColumnIndex": end_col_0}

        header_start = header_row - 1                     # 0-based
        table_end = header_start + header_span + n_data_rows
        max_rows = max(worksheet.row_count, table_end + 1)
        max_cols = max(worksheet.col_count, n_cols)

        requests = []
        # ① 표 아래(그리고 오른쪽 여분 열)의 테두리 제거 — 행이 줄었을 때 옛 표가 남지 않게
        if table_end < max_rows:
            requests.append({"updateBorders": {
                "range": rng(table_end, max_rows, max_cols),
                "top": none, "bottom": none, "left": none, "right": none,
                "innerHorizontal": none, "innerVertical": none}})
        if n_cols < max_cols:
            requests.append({"updateBorders": {
                "range": {"sheetId": sid, "startRowIndex": header_start, "endRowIndex": table_end,
                          "startColumnIndex": n_cols, "endColumnIndex": max_cols},
                "top": none, "bottom": none, "left": none, "right": none,
                "innerHorizontal": none, "innerVertical": none}})

        # ② 헤더+데이터 전체에 격자
        if table_end > header_start and n_cols > 0:
            requests.append({"updateBorders": {
                "range": rng(header_start, table_end, n_cols),
                "top": thin, "bottom": thin, "left": thin, "right": thin,
                "innerHorizontal": thin, "innerVertical": thin}})
            # ③ 헤더 행만 굵은 테두리로 강조 (②보다 뒤에 와야 덮어씀)
            requests.append({"updateBorders": {
                "range": rng(header_start, header_start + header_span, n_cols),
                "top": thick, "bottom": thick, "left": thick, "right": thick}})

        if requests:
            worksheet.spreadsheet.batch_update({"requests": requests})
    except Exception as e:
        log_error(f"⚠️ 표 테두리 적용 실패 (데이터는 정상 저장됨): {e}")


def upload_to_google_sheet(df, sheet_id, sheet_name):
    sheet = gc.open_by_key(sheet_id)
    worksheet = sheet.worksheet(sheet_name)
    worksheet.batch_clear(["A3:Z"])
    set_with_dataframe(worksheet, df, row=3, col=1)
    worksheet.update("A2", [[f"업데이트 시각: {now_kst().strftime('%Y-%m-%d %H:%M:%S')} (KST)"]])
    apply_table_borders(worksheet, header_row=3, n_data_rows=len(df), n_cols=len(df.columns))
    print("✅ Google 스프레드시트 저장 완료!")


def read_sheet_as_dataframe(sheet_id, sheet_name, header_row=3):
    """지정 시트를 DataFrame으로 읽어온다. header_row는 1-based (기존 레이아웃: 헤더가 3행).
    step3_send.py가 사람이 모바일 페이지에서 편집한 '최종선택' 상태를 다시 읽어올 때 사용."""
    sheet = gc.open_by_key(sheet_id)
    worksheet = sheet.worksheet(sheet_name)
    df = get_as_dataframe(worksheet, header=header_row - 1, evaluate_formulas=True)
    df = df.dropna(how="all")

    # 값이 하나도 없는 컬럼은 gspread_dataframe이 all-NaN(float64 숫자형)으로 읽어온다.
    # 그 상태에서 문자열을 넣으면(예: 비어있던 'GPT요약'에 요약문 대입) 최신 pandas가
    # dtype 불일치로 TypeError를 내며 죽는다 — 2026-08-14 실제 발송 실패 원인.
    # (step2가 컬럼 순서 고정을 위해 GPT요약/사용자제외사유를 빈 컬럼으로 미리 만들면서
    #  드러난 문제. 이 파이프라인의 시트 컬럼은 전부 텍스트라 빈 컬럼은 ""로 정규화한다.)
    for col in df.columns:
        if df[col].isna().all():
            df[col] = ""
    return df


def write_sheet_from_dataframe(df, sheet_id, sheet_name, header_row=3):
    """읽어온 df를 (요약결과 등 새 컬럼 포함해서) 같은 위치에 다시 써넣는다."""
    sheet = gc.open_by_key(sheet_id)
    worksheet = sheet.worksheet(sheet_name)
    worksheet.batch_clear([f"A{header_row}:Z"])
    set_with_dataframe(worksheet, df, row=header_row, col=1)
    apply_table_borders(worksheet, header_row=header_row, n_data_rows=len(df), n_cols=len(df.columns))


def get_all_values(sheet_id, sheet_name):
    """지정 시트의 원본 값(list of lists)을 통째로 읽어온다."""
    sheet = gc.open_by_key(sheet_id)
    worksheet = sheet.worksheet(sheet_name)
    return worksheet.get_all_values()


def read_market_values(sheet_id, sheet_name):
    """금융시장 시트의 원본 값(list of lists)을 읽어온다. GAS의 marketSheet.getDataRange().getValues()와 동일."""
    return get_all_values(sheet_id, sheet_name)


def read_enabled_recipients(sheet_id, fallback: str = "", kind: str = "newsletter") -> str:
    """'수신자' 탭에서 해당 메일 종류에 체크된 이메일만 골라 쉼표 문자열로 반환.

    kind: "notify"(후보 준비완료 알림 — 승인 담당자) / "newsletter"(최종 뉴스레터 — 구독자)
    두 메일은 받아야 할 사람이 달라서 컬럼(B=알림메일, C=뉴스레터)을 분리해 관리한다.

    구버전 2컬럼 시트("이메일","사용여부")는 V인 사람을 양쪽 다 수신으로 간주 — 웹앱에서
    한 번 저장하면 3컬럼 형식으로 전환된다.

    탭이 없거나 체크된 사람이 하나도 없으면 fallback(EMAIL_RECIPIENTS Secret)을 그대로 쓴다
    — 시트 문제로 아무에게도 안 가는 사고를 막기 위한 안전장치.
    (웹앱은 종류별 '최소 1명 체크'를 강제하므로 정상 사용 중에는 이 폴백이 발동하지 않는다)"""
    from utils.pipeline_config import SHEET_RECIPIENTS, RECIPIENT_KIND_NOTIFY
    try:
        values = get_all_values(sheet_id, SHEET_RECIPIENTS)
    except Exception:
        return fallback  # 탭 없음 = 아직 웹앱에서 설정 안 함 → Secret 사용

    col = 1 if kind == RECIPIENT_KIND_NOTIFY else 2
    emails = []
    for row in values:
        if not row:
            continue
        email = str(row[0]).strip()
        if not email or "@" not in email:   # 헤더('이메일')와 빈/잘못된 값 제외
            continue
        if len(row) <= 2:
            # 구버전(이메일/사용여부): V면 알림·뉴스레터 양쪽 수신으로 간주
            enabled = len(row) > 1 and str(row[1]).strip().upper() == "V"
        else:
            enabled = str(row[col]).strip().upper() == "V"
        if enabled:
            emails.append(email)

    if not emails:
        log_error(f"⚠️ '{SHEET_RECIPIENTS}' 탭에 '{kind}' 수신자가 없어 기존 설정값으로 발송합니다.")
        return fallback
    return ", ".join(emails)


def seed_recipients_if_missing(sheet_id, default_recipients: str):
    """'수신자' 탭이 아직 없으면 EMAIL_RECIPIENTS 값으로 만들어 둔다 (전원 체크 상태).
    이렇게 해두면 사용자가 웹앱을 처음 열었을 때 빈 목록이 아니라 현재 수신자가 보이고,
    거기서 바로 체크를 해제하거나 추가할 수 있다. 실패해도 발송에는 영향 없음."""
    from utils.pipeline_config import SHEET_RECIPIENTS, RECIPIENTS_HEADER
    try:
        gc.open_by_key(sheet_id).worksheet(SHEET_RECIPIENTS)
        return  # 이미 있으면 사용자가 편집한 상태이므로 절대 덮어쓰지 않는다
    except gspread.exceptions.WorksheetNotFound:
        pass
    except Exception:
        return

    emails = [e.strip() for e in str(default_recipients or "").split(",") if "@" in e]
    if not emails:
        return
    try:
        ws = get_or_create_worksheet(sheet_id, SHEET_RECIPIENTS, rows=50, cols=4)
        # 최초 생성 시엔 기존 동작(전원이 둘 다 받음)을 그대로 재현 — 이후 웹앱에서 분리
        grid = [RECIPIENTS_HEADER] + [[e, "V", "V"] for e in emails]
        ws.update("A1", grid, value_input_option="USER_ENTERED")
        apply_table_borders(ws, header_row=1, n_data_rows=len(emails), n_cols=3)
        log_error(f"ℹ️ '{SHEET_RECIPIENTS}' 탭을 생성했습니다 ({len(emails)}명, 알림·뉴스레터 모두 수신). "
                  f"이후에는 승인 웹앱에서 관리하세요.")
    except Exception as e:
        log_error(f"⚠️ '{SHEET_RECIPIENTS}' 탭 생성 실패 (발송에는 영향 없음): {e}")


def get_or_create_worksheet(sheet_id, sheet_name, rows=200, cols=20):
    """시트가 없으면 새로 만들어서 반환 (발송이력 아카이브 탭용)."""
    sheet = gc.open_by_key(sheet_id)
    try:
        return sheet.worksheet(sheet_name)
    except gspread.exceptions.WorksheetNotFound:
        return sheet.add_worksheet(title=sheet_name, rows=rows, cols=cols)


def append_rows(sheet_id, sheet_name, rows):
    """워크시트 맨 아래에 행을 이어붙인다 (발송이력 아카이브용). 시트 없으면 생성."""
    worksheet = get_or_create_worksheet(sheet_id, sheet_name)
    worksheet.append_rows(rows, value_input_option="USER_ENTERED")


def sheet_has_date_entry(sheet_id, sheet_name, date_str, date_col_index=0) -> bool:
    """발송이력 탭에 오늘 날짜 행이 이미 있는지 확인 (중복발송 방지 가드).
    시트가 아직 없으면 False (아직 한 번도 발송 안 한 것)."""
    try:
        worksheet = gc.open_by_key(sheet_id).worksheet(sheet_name)
    except gspread.exceptions.WorksheetNotFound:
        return False
    values = worksheet.get_all_values()
    return any(row and len(row) > date_col_index and row[date_col_index] == date_str for row in values)


def replace_today_and_append(sheet_id, sheet_name, header: list, today_str: str, new_rows: list,
                              date_col_index: int = 0, retention_days: int | None = None,
                              replace_only_where: tuple | None = None):
    """발송이력처럼 "오늘 여러 번 다시 보내도 오늘 것은 최종 1벌만 남기고, 이전 날짜 기록은
    그대로 누적 유지"해야 하는 시트에 쓴다. 헤더가 없으면 새로 붙인다.
    (전체를 다시 읽어서 오늘자 행만 걸러내고 새로 쓰는 방식 — 발송이력처럼 소량 데이터라
    매번 통째로 다시 쓰는 게 개별 행 삭제보다 훨씬 단순하고 안전함.)
    retention_days: 지정하면 그보다 오래된 행은 정리 (키워드성과처럼 매일 수백 행씩 쌓여
    무한히 커지면 곤란한 로그용 — 발송이력/선별품질로그는 None으로 전체 보존).
    replace_only_where: (컬럼인덱스, 값)을 주면 오늘 행 중 그 컬럼이 해당 값인 것만 교체하고
    나머지 오늘 행은 보존한다. 제외후보 탭처럼 한 날짜에 서로 다른 출처(Job1의 'GPT미추천',
    Job2의 '사용자제외')가 각각 기록되어, 뒤에 쓰는 쪽이 앞 기록을 지우면 안 되는 경우에 쓴다."""
    worksheet = get_or_create_worksheet(sheet_id, sheet_name)
    existing = worksheet.get_all_values()

    # 기존 헤더 판별: 첫 셀이 헤더의 첫 컬럼명(예: "날짜")과 같으면 헤더로 간주하고 건너뜀.
    # (전체 일치 비교였을 때는 컬럼을 추가/변경할 때마다 구버전 헤더 행이 데이터로 오인되어
    #  한 줄 잔재로 남는 문제가 있었음 — 첫 셀만 비교하면 헤더 확장에도 안전)
    body = existing[1:] if existing and existing[0] and str(existing[0][0]).strip() == str(header[0]).strip() else existing

    def _is_today(row):
        return bool(row) and len(row) > date_col_index and row[date_col_index] == today_str

    def _should_replace(row):
        if not _is_today(row):
            return False
        if replace_only_where is None:
            return True
        col_i, want = replace_only_where
        return len(row) > col_i and str(row[col_i]).strip() == str(want).strip()

    kept_old_rows = [row for row in body if not _should_replace(row)]

    if retention_days is not None:
        from utils.pipeline_config import now_kst as _now_kst
        cutoff_str = (_now_kst() - timedelta(days=retention_days)).strftime("%Y-%m-%d")
        kept_old_rows = [
            row for row in kept_old_rows
            if row and len(row) > date_col_index and str(row[date_col_index]).strip()[:10] >= cutoff_str
        ]

    grid = [header] + kept_old_rows + new_rows
    worksheet.clear()
    worksheet.update("A1", grid, value_input_option="USER_ENTERED")
    apply_table_borders(worksheet, header_row=1, n_data_rows=len(grid) - 1, n_cols=len(header))

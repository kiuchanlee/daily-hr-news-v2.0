
# src/utils/google_sheet_utils.py

from gspread_dataframe import set_with_dataframe, get_as_dataframe
from google.oauth2.service_account import Credentials
import gspread
from datetime import datetime, timedelta
from utils.pipeline_config import now_kst

SCOPES = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
creds = Credentials.from_service_account_file("creds.json", scopes=SCOPES)
gc = gspread.authorize(creds)


def upload_to_google_sheet(df, sheet_id, sheet_name):
    sheet = gc.open_by_key(sheet_id)
    worksheet = sheet.worksheet(sheet_name)
    worksheet.batch_clear(["A3:Z"])
    set_with_dataframe(worksheet, df, row=3, col=1)
    worksheet.update("A2", [[f"업데이트 시각: {now_kst().strftime('%Y-%m-%d %H:%M:%S')} (KST)"]])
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


def get_all_values(sheet_id, sheet_name):
    """지정 시트의 원본 값(list of lists)을 통째로 읽어온다."""
    sheet = gc.open_by_key(sheet_id)
    worksheet = sheet.worksheet(sheet_name)
    return worksheet.get_all_values()


def read_market_values(sheet_id, sheet_name):
    """금융시장 시트의 원본 값(list of lists)을 읽어온다. GAS의 marketSheet.getDataRange().getValues()와 동일."""
    return get_all_values(sheet_id, sheet_name)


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

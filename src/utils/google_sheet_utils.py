
# src/utils/google_sheet_utils.py

from gspread_dataframe import set_with_dataframe, get_as_dataframe
from google.oauth2.service_account import Credentials
import gspread
from datetime import datetime

SCOPES = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
creds = Credentials.from_service_account_file("creds.json", scopes=SCOPES)
gc = gspread.authorize(creds)


def upload_to_google_sheet(df, sheet_id, sheet_name):
    sheet = gc.open_by_key(sheet_id)
    worksheet = sheet.worksheet(sheet_name)
    worksheet.batch_clear(["A3:Z"])
    set_with_dataframe(worksheet, df, row=3, col=1)
    worksheet.update("A2", [[f"업데이트 시각: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"]])
    print("✅ Google 스프레드시트 저장 완료!")


def read_sheet_as_dataframe(sheet_id, sheet_name, header_row=3):
    """지정 시트를 DataFrame으로 읽어온다. header_row는 1-based (기존 레이아웃: 헤더가 3행).
    step3_send.py가 사람이 모바일 페이지에서 편집한 '최종선택' 상태를 다시 읽어올 때 사용."""
    sheet = gc.open_by_key(sheet_id)
    worksheet = sheet.worksheet(sheet_name)
    df = get_as_dataframe(worksheet, header=header_row - 1, evaluate_formulas=True)
    df = df.dropna(how="all")
    return df


def write_sheet_from_dataframe(df, sheet_id, sheet_name, header_row=3):
    """읽어온 df를 (요약결과 등 새 컬럼 포함해서) 같은 위치에 다시 써넣는다."""
    sheet = gc.open_by_key(sheet_id)
    worksheet = sheet.worksheet(sheet_name)
    worksheet.batch_clear([f"A{header_row}:Z"])
    set_with_dataframe(worksheet, df, row=header_row, col=1)


def read_market_values(sheet_id, sheet_name):
    """금융시장 시트의 원본 값(list of lists)을 읽어온다. GAS의 marketSheet.getDataRange().getValues()와 동일."""
    sheet = gc.open_by_key(sheet_id)
    worksheet = sheet.worksheet(sheet_name)
    return worksheet.get_all_values()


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

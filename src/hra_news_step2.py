# src/hra_news_step2.py - 본문 수집 + Google Sheets 업로드
# v2 변경점: 최종선택=V 인 기사만이 아니라, 중복제거를 통과한 후보 전량의 본문을
#           크롤링하고 Sheet에 업로드한다. (탈락 기사도 나중에 모바일 승인 페이지에서
#           V로 재선택할 수 있으려면, 그 시점에 본문이 이미 있어야 하기 때문)

import os
import pandas as pd
import requests
from bs4 import BeautifulSoup
from tqdm import tqdm
from utils.logger import log_info, log_error
from utils.file_manager import get_today_folder, get_today_filename
from utils.google_sheet_utils import upload_to_google_sheet
from utils.pipeline_config import SHEET_RAW


def get_naver_news_body(url: str) -> str:
    """네이버 뉴스 URL에서 본문 텍스트 추출. 실패 시 오류 메시지 반환."""
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    try:
        res = requests.get(url, headers=headers, timeout=10)
        soup = BeautifulSoup(res.text, "html.parser")
        content = soup.select_one("#dic_area, #newsct_article, .article_body")
        return content.get_text(separator="\n", strip=True) if content else "❌ 본문 미검출"
    except Exception as e:
        return f"❌ 수집 실패: {e}"


def main():
    log_info("=" * 50)
    log_info("📰 Step 2 시작: 본문 수집(후보 전량) → Google Sheets 업로드")
    log_info("=" * 50)

    today_folder = get_today_folder()
    input_file  = os.path.join(today_folder, get_today_filename("step1_filtered.csv"))
    output_file = os.path.join(today_folder, get_today_filename("step2_final.csv"))

    # ── 1. 파일 로드 ──────────────────────────────
    if not os.path.exists(input_file):
        log_error(f"❌ 입력 파일 없음: {input_file}")
        return

    df = pd.read_csv(input_file, encoding="utf-8-sig")
    if df.empty or "URL" not in df.columns:
        log_error("❌ 처리할 데이터 없음")
        return

    log_info(f"📥 로드 완료: 전체 {len(df)}건")

    # ── 2. 본문 수집: 중복제거 통과한 후보 전량 크롤링 ──
    # (v1과 달리 최종선택=V 여부와 무관하게 전부 수집한다.
    #  탈락 기사도 모바일 승인 페이지에서 나중에 V로 되살릴 수 있어야 하므로.)
    df["본문"] = ""

    if "최종선택" in df.columns:
        selected_count = (df["최종선택"] == "V").sum()
        log_info(f"🔎 GPT 추천 선택: {selected_count}건 / 전체 후보 {len(df)}건")
    log_info(f"🔎 본문 수집 대상: 후보 전량 {len(df)}건")

    bodies = {}
    for idx, row in tqdm(df.iterrows(), total=len(df), desc="본문 수집"):
        bodies[idx] = get_naver_news_body(str(row["URL"]))

    for idx, body in bodies.items():
        df.at[idx, "본문"] = body

    log_info(f"✅ 본문 수집 완료: {len(bodies)}건")

    # ── 3. Google Sheets 업로드: 후보 전량 업로드 ──────
    # V/빈칸 여부와 무관하게 전부 올려서, 모바일 승인 페이지에서
    # 사람이 자유롭게 V를 추가/제거할 수 있게 한다.
    sheet_id = os.getenv("SHEET_ID")
    if sheet_id:
        try:
            upload_df = df.drop(columns=["row_id", "중요도"], errors="ignore")
            upload_to_google_sheet(upload_df, sheet_id, SHEET_RAW)
            log_info(f"📤 Google Sheets 업로드 완료: {len(upload_df)}건 (후보 전량)")
        except Exception as e:
            log_error(f"❌ 시트 업로드 실패: {e}")
    else:
        log_error("⚠️ SHEET_ID 환경변수 없음 → 시트 업로드 건너뜀")

    # ── 4. 전체 행(선택+탈락) CSV 저장 ──────────────
    df.to_csv(output_file, index=False, encoding="utf-8-sig")
    log_info(f"✅ Step 2 완료: 전체 {len(df)}건 저장 → {output_file}")
    log_info("=" * 50)


if __name__ == "__main__":
    main()

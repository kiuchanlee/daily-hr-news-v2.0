# src/hra_news_step2.py - 본문 수집 + Google Sheets 업로드
# v2 2차 변경점(2026-08-11): 후보 전량이 아니라 "최종선택=V"(GPT 추천, 최대 MAX_SELECTED건)만
#           본문을 크롤링하고 SHEET_RAW에 업로드한다. GPT가 추천하지 않은(또는 캡 초과로
#           빠진) 나머지는 본문 크롤링 없이 SHEET_EXCLUDED 탭에 헤드라인만 로그해둔다.
#           (트레이드오프: 제외된 기사를 모바일 승인 페이지에서 되살리는 기능은 없어짐 —
#            SHEET_EXCLUDED 탭에서 수동으로만 확인 가능. 대신 크롤링 비용/시간이 줄어듦.)

import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import pandas as pd
import requests
from bs4 import BeautifulSoup
from tqdm import tqdm
from utils.logger import log_info, log_error
from utils.file_manager import get_today_folder, get_today_filename
from utils.google_sheet_utils import (upload_to_google_sheet, replace_today_and_append, read_sheet_as_dataframe,
                                      append_rows, get_or_create_worksheet)
from utils.gpt_utils import rank_top_priorities, RESERVE_FLAG_COL, RESERVE_RANK_COL, SCORE_COL
from utils.pipeline_config import (SHEET_RAW, SHEET_EXCLUDED, now_kst, clean_cell,
                                    EXCLUDED_HEADER, EXCLUDED_KIND_COL, EXCLUDED_KIND_GPT,
                                    KEYWORD_PERF_SHEET, KEYWORD_PERF_HEADER, get_keyword_category,
                                    APPEND_MODE, HIDDEN_COL)

# 본문 요청 실패 시 재시도 횟수. 2026-10-18 로그 확인 결과 실패의 대부분이
# requests/urllib3의 연결 계열 예외(ConnectionError/Timeout, 메시지가
# "HTTPSConnectionPool(...)"로 시작)였음 — GitHub Actions 러너 IP에 대한
# 네이버 측 연결 레벨 차단/지연으로 추정(HTTP 403 같은 정상 응답이 아니라
# 연결 자체가 거부/지연됨). 기존엔 재시도가 전혀 없어 일시적 지연도 바로
# 실패 처리되던 것을 완화.
BODY_FETCH_RETRIES = 2
BODY_FETCH_TIMEOUT = (5, 15)  # (connect, read) — 네이버 응답이 느려질 때 read 쪽에 더 여유를 둠

# 본문 수집 동시 처리 개수. 2026-10-20: 이 루프가 원래 순차 처리였는데, 재시도 로직
# 추가(최대 3회 시도 × 최대 20초) 후 실패율이 높은 날(50%대)엔 Job1 전체가 10분→40분
# 으로 느려짐 — 실패한 URL 하나하나가 순서대로 최대 66초씩 걸려 누적된 것. 네이버
# 뉴스 검색 API(Step0)와 달리 이 엔드포인트는 호출량 제한 공지가 없어 Step0과 동일한
# 동시성(8)으로 병렬화.
BODY_FETCH_WORKERS = int(os.getenv("BODY_FETCH_WORKERS") or "8")

# 본문 미수집 대체 수집 최대 회차 (대체 후보도 실패하면 다음 후보로 다시 교체)
BACKFILL_MAX_ROUNDS = 3


def get_naver_news_body(url: str, retries: int = BODY_FETCH_RETRIES, timeout=BODY_FETCH_TIMEOUT) -> str:
    """네이버 뉴스 URL에서 본문 텍스트 추출. 실패 시 오류 메시지 반환.

    연결/타임아웃 계열 실패는 일시적일 수 있어 짧게 재시도하고, 실패 원인(HTTP
    상태코드 / 예외 종류 / 셀렉터 불일치)을 구분해 로그로 남긴다 — 이전에는 원인
    구분 없이 예외 메시지만 셀에 저장돼 운영 중 원인 파악이 불가능했음.

    retries/timeout(2026-11-09 추가): step3_send.py의 발송 직전 재수집(자가복구)은
    대상이 수십 건 수준으로 훨씬 적어서(전체 수집 대비), 더 적극적으로 재시도해도
    전체 소요시간에 영향이 적다 — 거기서는 기본값보다 강하게 호출한다.
    """
    # 2026-10-21: 기존 User-Agent가 "...AppleWebKit/537.36"에서 끊겨 있었음 — 실제 브라우저라면
    # 뒤에 "(KHTML, like Gecko) Chrome/<버전> Safari/537.36"가 더 붙는데 이게 빠진 불완전한
    # 문자열이었고, Accept/Accept-Language 등 다른 헤더도 전혀 없어 봇으로 식별되기 쉬운
    # 요청 형태였음(실측 실패율 50%대, 전부 ReadTimeout — 서버가 응답을 끊는 게 아니라
    # 아예 안 주는 패턴). 원인을 완전히 없앤다는 보장은 없지만, 완전한 UA와 일반 브라우저가
    # 보내는 기본 헤더를 갖춰 최소한의 봇 시그니처는 없애둔다.
    headers = {
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
        "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
        "Referer": "https://search.naver.com/",
    }
    for attempt in range(retries + 1):
        is_last_attempt = attempt == retries
        try:
            res = requests.get(url, headers=headers, timeout=timeout)
            if res.status_code != 200:
                if not is_last_attempt:
                    time.sleep(2 * (attempt + 1))
                    continue
                log_error(f"⚠️ 본문 수집 실패(HTTP {res.status_code}, {attempt + 1}회 시도): {url}")
                return f"❌ 수집 실패: HTTP {res.status_code}"

            soup = BeautifulSoup(res.text, "html.parser")
            content = soup.select_one("#dic_area, #newsct_article, .article_body")
            if content:
                return content.get_text(separator="\n", strip=True)
            log_error(f"⚠️ 본문 미검출(셀렉터 불일치): {url}")
            return "❌ 본문 미검출"

        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            if not is_last_attempt:
                time.sleep(2 * (attempt + 1))
                continue
            log_error(f"⚠️ 본문 수집 실패(연결/타임아웃, {attempt + 1}회 시도): {url} - {type(e).__name__}: {e}")
            return f"❌ 수집 실패: {type(e).__name__}: {e}"
        except Exception as e:
            log_error(f"⚠️ 본문 수집 실패(기타 예외): {url} - {type(e).__name__}: {e}")
            return f"❌ 수집 실패: {type(e).__name__}: {e}"



# ── 원문(언론사) 페이지 폴백 (2026-11-12) ─────────────────────────────────
# 2026-11-12 실데이터: 본문 미수집 3건 모두 n.news.naver.com ReadTimeout(3회 시도) — 네이버가
# Actions 러너 IP 요청을 지연/차단하는 패턴. 같은 기사의 언론사 원문 URL(네이버 API originallink)은
# 다른 서버라 이 차단 영향을 받지 않으므로, 네이버 실패 시 원문에서 범용 추출을 시도한다.
# 언론사마다 HTML 구조가 달라 trafilatura(범용 본문 추출기)를 쓰고, 미설치/실패 시
# "<p> 문단이 가장 많은 블록" 휴리스틱으로 한 번 더 시도한다.
ORIGINAL_MIN_CHARS = 200  # 이보다 짧으면 메뉴·광고 조각으로 보고 실패 처리
_BROWSER_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}


def _largest_paragraph_block(html_text: str) -> str:
    soup = BeautifulSoup(html_text, "html.parser")
    for tag in soup(["script", "style", "nav", "header", "footer", "aside", "form"]):
        tag.decompose()
    article = soup.find("article")
    candidates = [article] if article else []
    candidates += soup.find_all(["div", "section"])
    best, best_len = "", 0
    for node in candidates:
        if node is None:
            continue
        paras = [p.get_text(" ", strip=True) for p in node.find_all("p", recursive=True)]
        text = "\n".join(p for p in paras if len(p) >= 20)
        if len(text) > best_len:
            best, best_len = text, len(text)
    return best


def get_original_body(url: str, timeout=(5, 15)) -> str:
    """언론사 원문 URL에서 본문 추출. 실패 시 '❌'로 시작하는 문자열."""
    if not url or not str(url).startswith("http"):
        return "❌ 원문URL 없음"
    try:
        res = requests.get(url, headers=_BROWSER_HEADERS, timeout=timeout)
        if res.status_code != 200:
            return f"❌ 원문 수집 실패: HTTP {res.status_code}"
        # 일부 언론사는 charset 헤더 없이 EUC-KR — requests 기본값(ISO-8859-1)이면 추정값 사용
        if not res.encoding or res.encoding.lower() == "iso-8859-1":
            res.encoding = res.apparent_encoding
        html_text = res.text
    except Exception as e:
        return f"❌ 원문 수집 실패: {type(e).__name__}"

    text = ""
    try:
        import trafilatura
        text = trafilatura.extract(html_text, include_comments=False, include_tables=False) or ""
    except Exception:
        text = ""
    if len(text) < ORIGINAL_MIN_CHARS:
        text = _largest_paragraph_block(html_text)
    if len(text) < ORIGINAL_MIN_CHARS:
        return "❌ 원문 본문 미검출"
    return text


def fetch_body_with_fallback(url: str, original_url: str = "", retries: int = BODY_FETCH_RETRIES,
                             timeout=BODY_FETCH_TIMEOUT) -> tuple:
    """네이버 본문 → 실패 시 언론사 원문. 반환 (본문, 출처: 'naver'|'original'|'fail')."""
    body = get_naver_news_body(url, retries=retries, timeout=timeout)
    if not str(body).startswith("❌"):
        return body, "naver"
    orig = str(original_url or "").strip()
    if orig and orig.lower() != "nan" and orig != str(url).strip():
        alt = get_original_body(orig)
        if not alt.startswith("❌"):
            log_info(f"  ↪️ 원문 폴백 성공: {orig}")
            return alt, "original"
        log_error(f"⚠️ 원문 폴백도 실패({alt}): {orig}")
    return body, "fail"


def _merge_with_existing_sheet(sheet_id: str, new_df: pd.DataFrame) -> pd.DataFrame:
    """추가 수집 모드: 현재 시트의 체크된 기사(유지) + 체크 안 된 기사(숨김=Y) + 새 기사를 합친다.
    체크 안 된 기사를 지우지 않고 숨기는 이유: Job2의 퓨샷 bad 예시·사용자제외 기록이 시트의
    '추천됐지만 미선택' 행에서 나오므로, 지우면 사람이 뺀 판단이 학습에서 사라진다.
    우선순위(Top 15)는 유지+신규 전체에 대해 다시 매긴다.
    2026-11-24: 신규 기사는 체크 해제(최종선택 빈칸)로 올린다 — 전부 V로 올리면 웹앱이 전체선택처럼 보여
    사람이 고른 기사와 구별되지 않았음(사용자 지적). 순위는 체크를 풀기 전에 매긴다(rank_top_priorities가 V만 보므로)."""
    existing = read_sheet_as_dataframe(sheet_id, SHEET_RAW)
    new_count = 0
    if existing is None or existing.empty:
        merged = new_df.copy()
    else:
        existing = existing.loc[:, [c for c in existing.columns if not str(c).startswith("Unnamed")]].copy()
        sel = existing["최종선택"].astype(str).str.strip() == "V"
        if HIDDEN_COL not in existing.columns:
            existing[HIDDEN_COL] = ""
        existing.loc[~sel, HIDDEN_COL] = "Y"
        existing.loc[sel, HIDDEN_COL] = ""
        new_df = new_df.copy()
        new_df[HIDDEN_COL] = ""
        merged = pd.concat([existing[sel], new_df, existing[~sel]], ignore_index=True, sort=False)
        new_count = len(new_df)
        log_info(f"➕ 추가 수집 병합: 유지 {int(sel.sum())}건 + 신규 {new_count}건(체크 해제로 추가) "
                 f"(체크 해제 {int((~sel).sum())}건은 웹앱에서 숨김, 학습용으로 시트엔 보존)")
    merged = merged.fillna("")
    try:
        merged = rank_top_priorities(merged, top_n=15)
    except Exception as e:
        log_error(f"⚠️ 추가 수집 후 우선순위 재랭킹 실패 (무시): {e}")
    if new_count:
        n_kept = int(sel.sum())
        merged.loc[n_kept:n_kept + new_count - 1, "최종선택"] = ""  # concat 순서: 유지 → 신규 → 숨김
    return merged

def main():
    log_info("=" * 50)
    log_info("📰 Step 2 시작: 본문 수집(GPT 추천분만) → Google Sheets 업로드")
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

    # ── 2. 본문 수집: 최종선택=V만 크롤링 (네이버 → 원문 폴백) ──
    df["본문"] = ""
    if "최종선택" not in df.columns:
        df["최종선택"] = "V"
    if "원문URL" not in df.columns:
        df["원문URL"] = ""

    def _is_selected():
        return df["최종선택"].astype(str).str.strip() == "V"

    source_counts = {"naver": 0, "original": 0, "fail": 0}

    def _crawl(indices):
        def _fetch_one(idx):
            return idx, fetch_body_with_fallback(str(df.at[idx, "URL"]), str(df.at[idx, "원문URL"]))
        with ThreadPoolExecutor(max_workers=BODY_FETCH_WORKERS) as executor:
            for idx, (body, src) in tqdm(executor.map(_fetch_one, indices), total=len(indices), desc="본문 수집"):
                df.at[idx, "본문"] = body
                source_counts[src] += 1

    selected_idx = df.index[_is_selected()].tolist()
    log_info(f"🔎 본문 수집 대상: 선택분 {len(selected_idx)}건 / 전체 후보 {len(df)}건 "
             f"(제외분 {len(df) - len(selected_idx)}건은 크롤링하지 않음)")
    _crawl(selected_idx)

    # ── 2.5 대체 수집: 본문을 끝내 못 가져온 기사는 빼고 예비순위 순으로 교체 ──
    # (대체 후보 = step1이 '보충후보'로 남긴 기사: 건수 초과로 잘린 것 + 관련도 3)
    # 대체 후보가 없으면 실패 기사를 그대로 둔다 — 건수를 줄이는 것보다 네이버 요약이라도 보여주는 게 낫다.
    rank_series = pd.to_numeric(df.get(RESERVE_RANK_COL, pd.Series(index=df.index, dtype=float)), errors="coerce")
    tried = set(selected_idx)
    replaced_total = 0
    for round_no in range(1, BACKFILL_MAX_ROUNDS + 1):
        failed = [i for i in df.index[_is_selected()] if str(df.at[i, "본문"]).startswith("❌")]
        if not failed:
            break
        pool = [i for i in rank_series.dropna().sort_values().index if i not in tried]
        if not pool:
            log_info(f"🔁 대체 수집: 본문 실패 {len(failed)}건이 남았지만 대체 후보 소진 → 실패 기사 유지(네이버 요약 표시)")
            break
        n = min(len(failed), len(pool))
        out_idx, in_idx = failed[:n], pool[:n]
        df.loc[out_idx, "최종선택"] = ""
        df.loc[out_idx, "선정이유"] = df.loc[out_idx, "선정이유"].fillna("").astype(str) + " (본문 미수집 → 대체됨)"
        df.loc[in_idx, "최종선택"] = "V"
        df.loc[in_idx, "GPT추천"] = "V"
        df.loc[in_idx, "확신도"] = df.loc[in_idx, "확신도"].fillna("").astype(str).replace("", "하")
        df.loc[in_idx, "선정이유"] = df.loc[in_idx, "선정이유"].fillna("").astype(str) + " (본문 미수집 대체 투입)"
        tried.update(in_idx)
        log_info(f"🔁 대체 수집 {round_no}회차: 본문 실패 {n}건 → 예비 후보 {n}건으로 교체")
        _crawl(in_idx)
        replaced_total += n

    fail_count = sum(1 for i in df.index[_is_selected()] if str(df.at[i, "본문"]).startswith("❌"))
    log_info(f"✅ 본문 수집 완료: 네이버 {source_counts['naver']} / 원문 폴백 {source_counts['original']} / "
             f"실패 {source_counts['fail']} (대체 교체 {replaced_total}건, 최종 선택분 중 미수집 {fail_count}건)")
    if fail_count:
        log_error(f"⚠️ 최종 선택분 중 본문 미수집 {fail_count}건 — 원인별 상세는 위 로그 참고")
    selected_mask = _is_selected()

    # ── 3. Google Sheets 업로드: 선택분만 (추가 수집 모드면 유지분+숨김분과 합침) ──
    sheet_id = os.getenv("SHEET_ID")
    if sheet_id:
        try:
            upload_df = df[selected_mask].drop(columns=["구분", "row_id", "중요도", SCORE_COL,
                                                        RESERVE_FLAG_COL, RESERVE_RANK_COL], errors="ignore")
            if APPEND_MODE:
                upload_df = _merge_with_existing_sheet(sheet_id, upload_df)

            # 컬럼 순서 고정 (2026-08-13 사용자 지정): 수집 필드 → GPT 판단 필드 → 사람/발송 필드.
            # 요약결과(step3가 채움)/사용자제외사유(웹앱이 채움)는 여기서 빈 컬럼으로 미리 만들어
            # 자리를 잡아둔다 — 안 만들면 나중에 그 컬럼들이 맨 뒤에 붙어 순서가 매번 달라짐.
            SHEET_COLUMN_ORDER = ["키워드", "일자", "헤드라인", "네이버요약", "매체명", "URL",
                                   "확신도", "우선순위", "선정이유", "GPT추천", "최종선택",
                                   "본문", "GPT요약", "사용자제외사유"]
            for col in SHEET_COLUMN_ORDER:
                if col not in upload_df.columns:
                    upload_df[col] = ""
            extra_cols = [c for c in upload_df.columns if c not in SHEET_COLUMN_ORDER]
            upload_df = upload_df[SHEET_COLUMN_ORDER + extra_cols]

            upload_to_google_sheet(upload_df, sheet_id, SHEET_RAW)
            log_info(f"📤 Google Sheets 업로드 완료: {len(upload_df)}건"
                     + (" (유지+신규+숨김)" if APPEND_MODE else " (선택분만)"))
        except Exception as e:
            log_error(f"❌ 시트 업로드 실패: {e}")

        # ── 3.5 제외후보 로그: GPT가 추천 안 했거나(또는 캡 초과로 제외된) 후보를 가볍게 기록 ──
        try:
            excluded_df = df[~selected_mask]
            today_str = now_kst().strftime("%Y-%m-%d")
            # GPT추천여부/확신도: 나중에 "GPT가 추천했지만 캡 초과로 잘린 것"과
            # "애초에 추천 안 된 것"을 구분해 recall 분석할 수 있게 영구 기록
            excl_rows = [
                [today_str, str(r.get("헤드라인", "")), str(r.get("매체명", "")),
                 str(r.get("URL", "")), clean_cell(r.get("선정이유", "")),
                 clean_cell(r.get("GPT추천", "")), clean_cell(r.get("확신도", "")),
                 EXCLUDED_KIND_GPT]
                for _, r in excluded_df.iterrows()
            ]
            # 오늘 행 중 'GPT미추천'분만 교체 — Job2가 기록한 '사용자제외' 행은 보존.
            # 0건이어도 교체를 수행해야 같은 날 재수집 시 옛 행이 남지 않는다
            # (그날 마지막 실행 = 최종본 원칙).
            if APPEND_MODE:
                # 추가 수집은 그날 첫 수집 기록을 지우면 안 되므로 교체 대신 덧붙인다
                if excl_rows:
                    get_or_create_worksheet(sheet_id, SHEET_EXCLUDED)
                    append_rows(sheet_id, SHEET_EXCLUDED, excl_rows)
            else:
                replace_today_and_append(sheet_id, SHEET_EXCLUDED, EXCLUDED_HEADER, today_str, excl_rows,
                                          replace_only_where=(EXCLUDED_KIND_COL, EXCLUDED_KIND_GPT))
            log_info(f"🗂️ 제외후보 {len(excl_rows)}건 로그 완료 ({SHEET_EXCLUDED} 탭, "
                     + ("추가 수집분 덧붙임)" if APPEND_MODE else "오늘자는 최종본으로 교체)"))
        except Exception as e:
            log_error(f"⚠️ 제외후보 로그 실패 (무시하고 계속): {e}")

        # ── 3.6 키워드성과 로그: 키워드별 "후보수/GPT추천수"를 매일 기록 ──
        # step0의 자동 휴면(최근 30일 GPT추천 0건 키워드 제외)과 월간 키워드 리뷰의 원천 데이터.
        # 테스트 모드에서는 기록하지 않음 (10개 키워드만 도는 왜곡된 수치가 섞이면 안 됨).
        # 추가 수집 모드도 기록하지 않음 — 이미 본 URL을 뺀 부분 후보라, 그날 첫 수집 기록을
        # 교체하면 키워드별 후보수가 실제보다 작게 남아 자동 휴면 판단이 왜곡된다.
        if os.getenv("TEST_MODE", "").lower() != "true" and not APPEND_MODE:
            try:
                today_str = now_kst().strftime("%Y-%m-%d")
                grouped = df.groupby(df["키워드"].astype(str).str.strip())
                perf_rows = []
                for kw, g in grouped:
                    if not kw:
                        continue
                    gpt_count = int((g["GPT추천"].fillna("").astype(str).str.strip() == "V").sum()) \
                        if "GPT추천" in g.columns else 0
                    # 최종승인수는 이 시점에 알 수 없음 — Job2가 승인 확정 후 채운다
                    # (feedback_archiver.update_keyword_approvals)
                    # 카테고리(2026-11-09): 노사/인사발령 등 주제별 비중을 시트에서 바로 집계할 수
                    # 있도록 pipeline_config.KEYWORD_CATEGORIES 기준 분류를 같이 기록.
                    perf_rows.append([today_str, kw, str(len(g)), str(gpt_count), "", get_keyword_category(kw)])
                if perf_rows:
                    replace_today_and_append(sheet_id, KEYWORD_PERF_SHEET, KEYWORD_PERF_HEADER,
                                              today_str, perf_rows, retention_days=60)
                    log_info(f"📈 키워드성과 {len(perf_rows)}개 키워드 기록 (60일 보관)")
            except Exception as e:
                log_error(f"⚠️ 키워드성과 로그 실패 (무시하고 계속): {e}")
    else:
        log_error("⚠️ SHEET_ID 환경변수 없음 → 시트 업로드 건너뜀")

    # ── 4. 전체 행(선택+제외) CSV 저장 (로컬 디버깅/재실행용) ──
    df.to_csv(output_file, index=False, encoding="utf-8-sig")
    log_info(f"✅ Step 2 완료: 전체 {len(df)}건 저장 → {output_file}")
    log_info("=" * 50)


if __name__ == "__main__":
    main()

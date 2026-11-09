# src/utils/feedback_archiver.py
# 매일 최종 승인된 결과를 (1) Google Sheet "발송이력" 탭에 아카이브하고,
# (2) 퓨샷 학습용 예시(data/fewshot_examples.json)에 자동으로 반영한다.
#
# 규칙: 승인된 기사(최종선택=V) = 좋은 예시, 후보였지만 승인 안 된 기사 = 나쁜 예시.
# "승인"이라는 사람의 검증 행위 자체가 이미 품질 확인이므로, 별도 검토 단계 없이
# 바로 누적한다. 프롬프트가 무한정 길어지지 않도록 60일 지난 예시는 자동 정리한다.

import json
import os
from datetime import datetime, timedelta  # timedelta: 퓨샷 보관기한 및 7일 이동평균 계산에 사용

import pandas as pd  # 우선순위 컬럼 숫자 파싱(to_numeric)에 사용

from utils.logger import log_info, log_error
from utils.google_sheet_utils import replace_today_and_append
from utils.pipeline_config import SHEET_ID, SHEET_HISTORY, now_kst, clean_cell

HISTORY_HEADER = ["날짜", "헤드라인", "매체명", "URL", "선정이유", "GPT추천여부", "확신도", "우선순위"]
SHEET_QUALITY_LOG = "선별품질로그"
# 2026-08-14 컬럼 정리: SHEET_RAW("API수집결과")에 GPT추천 통과분만 올라오는 구조라
# "전체후보"≡"GPT추천수", "유지"≡"최종승인수", "사용자추가"≡0 으로 항상 중복/무의미했던
# 3개 컬럼을 제거했다.
#
# 2026-08-19 지표 재설계: "정확도(승인/추천)"·"7일평균정확도"·"TOP15일치율"을 제거하고
# 아래 4개(일치율@n / 7일평균일치율 / 자동화시오발송 / 순위권밖승인)로 교체했다.
# 이유는 log_selection_quality()의 주석 참고 — 요약하면 옛 지표들은 분모가 고정값이라
# GPT 실력과 무관하게 거의 안 움직였다.
# ⚠️ 컬럼을 다시 바꿀 때: 아래 조회는 인덱스가 아니라 헤더 이름으로 찾으므로 순서 변경에
#    안전하지만, 시트에 이미 쌓인 과거 행은 옛 순서 그대로라 헤더만 바꾸면 어긋나 보인다.
#    (2026-08-19 교체 시점의 과거 행도 5번째 이후 칸이 옛 지표값이라 새 헤더와 의미가
#     맞지 않는다 — 앞 4개 컬럼은 그대로 정렬되므로, 옛 지표 칸은 시트에서 직접 비우면 된다.)
AGREEMENT_COL = "일치율@n"  # 7일 이동평균 조회가 이 이름으로 컬럼을 찾으므로 헤더와 반드시 동일해야 함
QUALITY_LOG_HEADER = ["날짜", "GPT추천수", "최종승인수", "사용자제외(GPT과다추천)",
                      AGREEMENT_COL, "7일평균일치율", "자동화시오발송", "순위권밖승인", "실험설정"]

FEWSHOT_JSON_PATH = os.path.join("data", "fewshot_examples.json")
RETENTION_DAYS = 60


def _load_json() -> dict:
    if not os.path.exists(FEWSHOT_JSON_PATH):
        return {"good": [], "bad": []}
    try:
        with open(FEWSHOT_JSON_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        log_error(f"⚠️ fewshot_examples.json 로드 실패, 새로 시작: {e}")
        return {"good": [], "bad": []}


def _prune_old(entries: list, today: datetime) -> list:
    cutoff = today - timedelta(days=RETENTION_DAYS)
    kept = []
    for e in entries:
        try:
            d = datetime.strptime(e.get("date", ""), "%Y-%m-%d")
        except Exception:
            continue  # 날짜 형식이 깨진 예시는 버림
        if d >= cutoff:
            kept.append(e)
    return kept


def _dedup_keep_latest(entries: list) -> list:
    """헤드라인이 같은 예시가 여러 번 쌓이면 1건만 남긴다.
    날짜가 더 최근인 것을 우선하고, 같은 날짜면 나중에 처리된(리스트 뒤쪽) 것을 남긴다."""
    def sort_key(e):
        try:
            return datetime.strptime(e.get("date", ""), "%Y-%m-%d")
        except Exception:
            return datetime.min

    ordered = sorted(entries, key=sort_key)  # 오래된 것 -> 최신 것 순으로 정렬
    latest_by_headline = {}
    for e in ordered:
        latest_by_headline[e.get("headline", "")] = e  # 뒤에서 덮어써서 최신 것만 남음
    return list(latest_by_headline.values())


# 웹앱 제외사유 카드(Trigger.gs의 EXCLUDE_REASON_CARDS_)를 퓨샷 학습용 설명으로 확장하는 표.
# 카드만 저장하면 "[기업 범위 밖]"처럼 너무 짧아 GPT가 무슨 기준인지 배우기 어렵다 —
# 선별 프롬프트의 제외 규칙과 같은 표현으로 풀어써서 학습 신호를 명확하게 만든다.
# ⚠️ Trigger.gs의 카드 문구를 바꾸면 여기 키도 같이 바꿔야 매칭된다.
EXCLUDE_CARD_EXPLANATIONS = {
    "HR이 핵심 아님": "기사의 핵심 주제가 인사·조직·노사·채용·보상이 아님 (HR 관련 내용은 곁가지로만 언급됨)",
    "중복/기발송": "최근 발송한 기사와 같은 사건이라 중복",
    "기업 범위 밖": "재계 10대 그룹·금융권이 아닌 중소·중견기업이거나 지자체·공공기관 사안이라 대상 범위 밖",
    "칼럼·광고·행사성": "사실 보도가 아닌 칼럼·기고·사설이거나 광고성·행사/공모전 안내",
    "기타": "기타 사유",
}


def _expand_user_exclude_reason(user_reason: str) -> str:
    """웹앱이 저장한 "[카드명] 세부내용"을 퓨샷 학습용 설명으로 확장.
    예) "[기업 범위 밖] 지방 중소기업 사례"
      → "재계 10대 그룹·금융권이 아닌 ... 대상 범위 밖 (지방 중소기업 사례)"
    카드 없이 자유 텍스트만 있으면 그대로 사용."""
    s = clean_cell(user_reason)
    if not s:
        return ""
    for card, explanation in EXCLUDE_CARD_EXPLANATIONS.items():
        prefix = f"[{card}]"
        if s.startswith(prefix):
            detail = s[len(prefix):].strip()
            return f"{explanation} ({detail})" if detail else explanation
    return s


def _strip_novelty_warning(reason: str) -> str:
    """선정이유 앞에 붙은 "⚠️ 최근 유사기사 발송됨 — " 경고를 떼어낸다.
    이 문구는 선정 근거가 아니라 시스템의 검증 결과 주석이라, good 예시에 그대로 남으면
    GPT가 "최근 발송분과 비슷한 기사 = 좋은 예시"로 정반대 학습을 하게 된다
    (2026-08-14 사용자 지적). 사람이 경고를 보고도 승인했다는 사실 자체는 최종선택=V로
    이미 표현되므로, 예시 문구에서는 실제 A~E 근거만 남긴다."""
    s = clean_cell(reason)
    prefix = "⚠️ 최근 유사기사 발송됨 — "
    return s[len(prefix):].strip() if s.startswith(prefix) else s


def _norm_headline(h: str) -> str:
    """헤드라인 비교용 정규화 (공백/특수문자 제거 — gpt_utils.cluster_by_tfidf와 동일 규칙)."""
    import re
    return re.sub(r"[\s\W]+", "", clean_cell(h))


def _resolve_good_bad_conflicts(good: list, bad: list) -> tuple:
    """같은 사건이 good과 bad 양쪽에 들어있는 모순을 정리한다.

    발생 원인: "같은 사건은 대표 1건만 선택" 규칙 때문에, 내용상 좋은 기사도 중복이라는
    이유만으로 bad에 남는다. 이런 예시가 '제외 예시 ❌'로 프롬프트에 들어가면 GPT가
    "이 주제는 뽑지 마라"는 잘못된 교훈을 배울 수 있다.

    규칙:
    - good과 유사한(TF 코사인 ≥ 0.5) 일반 bad → bad에서 제거
      (내용이 나빠서가 아니라 그날 중복이었을 뿐이므로. use_idf=False: 예시 수십 건 규모의
       소량 코퍼스에서는 IDF 가중치가 같은 사건 간 유사도를 심하게 깎아 오히려 부정확했음 —
       실측: 같은 사건 표현 차이가 idf=True에서 0.457, False에서 0.575)
    - 단 user_provided bad는 사람의 명시적 판단이므로 유지하고, 정규화 헤드라인이 완전히
      같은 good이 있으면 그 good 쪽을 제거 (사람의 최신 판단이 우선)
    - 벡터화 실패(데이터 극소량 등) 시 정규화 헤드라인 완전일치만 검사하는 폴백
    """
    if not good or not bad:
        return good, bad

    # user_provided bad와 정규화 완전일치하는 good 제거 (사람 판단 우선)
    user_bad_norms = {_norm_headline(e["headline"]) for e in bad if e.get("user_provided")}
    good = [e for e in good if _norm_headline(e.get("headline")) not in user_bad_norms]
    if not good:
        return good, bad

    normal_bad = [e for e in bad if not e.get("user_provided")]
    user_bad = [e for e in bad if e.get("user_provided")]
    if not normal_bad:
        return good, bad

    good_norms = [_norm_headline(e["headline"]) for e in good]
    bad_norms = [_norm_headline(e["headline"]) for e in normal_bad]
    try:
        from sklearn.feature_extraction.text import TfidfVectorizer
        vec = TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4), use_idf=False)
        m = vec.fit_transform(bad_norms + good_norms)
        bad_m, good_m = m[:len(bad_norms)], m[len(bad_norms):]
        max_sim = (bad_m @ good_m.T).max(axis=1).toarray().ravel()
        kept, dropped = [], 0
        for e, sim in zip(normal_bad, max_sim):
            if sim >= 0.5:
                dropped += 1
            else:
                kept.append(e)
        if dropped:
            log_info(f"🧹 good과 같은 사건인 bad 예시 {dropped}건 정리 (중복 제외분이 '나쁜 예시'로 오학습되는 것 방지)")
        return good, kept + user_bad
    except Exception:
        good_set = set(good_norms)
        kept = [e for e in normal_bad if _norm_headline(e["headline"]) not in good_set]
        return good, kept + user_bad


def update_fewshot_examples(df, selected_col="최종선택", headline_col="헤드라인", reason_col="선정이유",
                             user_reason_col="사용자제외사유", gpt_recommended_col="GPT추천"):
    """오늘 승인/미승인 결과를 fewshot_examples.json에 반영 (60일 롤링 보관).
    이유(reason)는 gpt_utils._select_batch가 선택/제외 모두에 대해 포함기준(A~E) 근거를
    남겨두므로, 대부분 그 실제 판단 근거가 쓰인다 — 아래 폴백 문구는 GPT 이유가 비어있는
    예외 상황(예: 사람이 GPT 추천과 무관하게 직접 체크박스를 추가/해제한 경우)에만 쓰인다.

    사용자가 웹앱에서 직접 입력한 제외 사유(user_reason_col, 선택 입력)가 있으면,
    GPT 자동 사유보다 우선한다 — "왜 안 골랐는지"에 대한 가장 직접적인 신호이기 때문.
    이 컬럼이 없는(구버전) Sheet에서는 조용히 건너뛴다.

    bad 예시 판정 (2026-08-12 개선, 옵션 A): 예전에는 그날의 모든 미선택 행을 전부 bad로
    잡아서(예: good 28건 : bad 567건) 노이즈가 컸다. 이제는 "GPT가 실제로 추천했는데
    최종 미선택된" 행 — 즉 GPT가 진짜 헷갈려한 경계 사례 — 만 bad로 좁힌다. GPT가 애초에
    추천조차 안 한(관련성 낮아 걸러진) 기사는 정보값이 낮으므로 bad에서 제외한다.
    다만 사용자가 사유를 직접 입력한 경우는 GPT추천 여부와 무관하게 항상 bad로 남긴다 —
    사람이 일부러 사유까지 남긴 건 확실히 의미 있는 신호이기 때문. GPT추천 컬럼이 없는
    (이전 버전) Sheet에서는 이 좁히기를 적용할 수 없으므로 예전처럼 전체 미선택을 bad로 본다."""
    today = now_kst()
    today_str = today.strftime("%Y-%m-%d")

    data = _load_json()
    good_new, bad_new = [], []
    has_user_reason_col = user_reason_col in df.columns
    has_gpt_col = gpt_recommended_col in df.columns

    for _, row in df.iterrows():
        headline = str(row.get(headline_col, "")).strip()
        if not headline:
            continue
        gpt_reason = clean_cell(row.get(reason_col, ""))
        user_reason = clean_cell(row.get(user_reason_col, "")) if has_user_reason_col else ""
        is_selected = str(row.get(selected_col, "")).strip() == "V"

        if is_selected:
            # 경고 접두어는 선정 근거가 아니라 시스템 주석이라 good 예시에서는 떼어낸다
            reason = _strip_novelty_warning(gpt_reason) or "사용자 승인(GPT 미추천분을 직접 추가)"
            good_new.append({"headline": headline, "reason": reason, "date": today_str})
            continue

        # 미선택 행 — bad로 남길지 판정 (옵션 A)
        gpt_recommended = has_gpt_col and str(row.get(gpt_recommended_col, "")).strip() == "V"
        if has_gpt_col and not gpt_recommended and not user_reason:
            continue  # GPT가 애초에 추천 안 한 무관 기사 → 정보값 낮아 bad 예시로 안 남김

        # 내용 판단이 아닌 제외 사유는 bad 예시로 남기지 않는다 — GPT가 "이 주제는
        # 나쁘다"는 잘못된 교훈을 배우는 것 방지. (시트/발송이력에는 그대로 남아 통계 가능)
        #  - 캡 초과("건수 초과로 자동 제외"): 수량 제한일 뿐
        #  - 유사기사 경고(⚠️ 접두어) / [중복/기발송] 카드: 내용이 나쁜 게 아니라
        #    최근에 이미 보낸 주제라는 뜻 — user_provided여도 퓨샷에서는 제외
        if "건수 초과로 자동 제외" in gpt_reason and not user_reason:
            continue
        if gpt_reason.startswith("⚠️ 최근 유사기사 발송됨") or user_reason.startswith("[중복/기발송]"):
            continue

        # 사용자가 카드로 고른 사유는 "[기업 범위 밖]"처럼 짧아서 그대로 두면 학습 신호가
        # 약하다 → 선별 프롬프트와 같은 표현으로 풀어쓰고, 세부 입력이 있으면 괄호로 덧붙임
        reason = (_expand_user_exclude_reason(user_reason)
                  or _strip_novelty_warning(gpt_reason)
                  or "사용자 제외(GPT 추천분을 승인 단계에서 제외)")
        entry = {"headline": headline, "reason": reason, "date": today_str}
        if user_reason:
            entry["user_provided"] = True  # 사람이 직접 사유를 입력한 예시임을 표시 (신뢰도 높은 신호)
        bad_new.append(entry)

    # 같은 날 여러 번 발송해도 "그날 최종 상태"만 남기려면, 오늘자 기존 항목을 양쪽에서
    # 먼저 비우고 이번 결과로 다시 채워야 한다. (시트 로그들이 replace_today_and_append로
    # 오늘 행을 교체하는 것과 같은 원칙 — 퓨샷만 병합이라 어긋나 있었음)
    # 안 그러면: 1차 발송에서 승인(good) → 체크 해제 후 2차 발송(bad) 했을 때 옛 good이
    # 남아, _resolve_good_bad_conflicts가 그 good을 우선시해 최신 판단이 뒤집힌다.
    def _drop_today(entries):
        return [e for e in entries if str(e.get("date", "")).strip() != today_str]

    data["good"] = _prune_old(_dedup_keep_latest(_drop_today(data.get("good", [])) + good_new), today)
    data["bad"] = _prune_old(_dedup_keep_latest(_drop_today(data.get("bad", [])) + bad_new), today)
    data["good"], data["bad"] = _resolve_good_bad_conflicts(data["good"], data["bad"])

    os.makedirs(os.path.dirname(FEWSHOT_JSON_PATH), exist_ok=True)
    with open(FEWSHOT_JSON_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    log_info(
        f"📚 퓨샷 예시 갱신: 오늘 +good {len(good_new)}건 / +bad {len(bad_new)}건 "
        f"(누적 good {len(data['good'])}건 / bad {len(data['bad'])}건, {RETENTION_DAYS}일 보관)"
    )


def archive_daily_selection(df, selected_col="최종선택", headline_col="헤드라인",
                             source_col="매체명", url_col="URL", reason_col="선정이유"):
    """최종 승인분(V)만 Google Sheet의 '발송이력' 탭에 날짜와 함께 기록한다.
    같은 날 여러 번 발송해도(테스트 재발송 등) 오늘 것은 최종 1벌만 남고, 이전 날짜의
    누적 기록은 그대로 유지된다 (replace_today_and_append).
    GPT추천여부/확신도: API수집결과는 매일 지워지는 스테이징이라, GPT 판단의 영구 기록은
    여기(발송이력)와 제외후보 탭이 유일 — 나중에 확신도별 정확도 분석의 원천 데이터."""
    today_str = now_kst().strftime("%Y-%m-%d")
    selected = df[df[selected_col].astype(str).str.strip() == "V"]
    if selected.empty:
        log_info("발송이력에 추가할 승인 기사가 없습니다.")
        return

    rows = []
    for _, row in selected.iterrows():
        rows.append([
            today_str,
            str(row.get(headline_col, "")),
            str(row.get(source_col, "")),
            str(row.get(url_col, "")),
            clean_cell(row.get(reason_col, "")),
            clean_cell(row.get("GPT추천", "")),
            clean_cell(row.get("확신도", "")),
            clean_cell(row.get("우선순위", "")),  # 당시 GPT 랭킹 — 랭킹 vs 사람 선택 일치율 분석용
        ])

    try:
        replace_today_and_append(SHEET_ID, SHEET_HISTORY, HISTORY_HEADER, today_str, rows)
        log_info(f"🗂️ 발송이력에 {len(rows)}건 아카이브 완료 ({today_str}, 오늘자는 최종본으로 갱신)")
    except Exception as e:
        log_error(f"⚠️ 발송이력 아카이브 실패: {e}")


def _recent_agreement_average(today, today_agreement, days=7):
    """선별품질로그 탭의 과거 행에서 최근 N일 '일치율@n' 이동평균을 계산.
    오늘 값(today_agreement)도 평균에 포함.

    옛 지표(정확도(승인/추천))만 있는 과거 행은 건너뛴다 — 일치율@n은 기사 단위 순위 정보가
    있어야 구할 수 있고 로그에는 집계값만 남아서 소급 재계산이 불가능하다. 그래서 교체 직후
    며칠은 표본이 적고, 새 지표가 7일 쌓이면 제 값에 도달한다.
    ⚠️ 이 값은 로그/관찰용이다 — 자동 승인 등 어떤 동작도 이 값으로 트리거하지 않는다
    (자동화 게이트 판단은 데이터가 충분히 쌓인 뒤 별도 단계에서)."""
    from utils.google_sheet_utils import get_all_values

    cutoff = today - timedelta(days=days - 1)
    ratios = [today_agreement] if today_agreement is not None else []
    try:
        values = get_all_values(SHEET_ID, SHEET_QUALITY_LOG)
        if not values:
            raise ValueError("빈 시트")
        # 컬럼 위치를 헤더 이름으로 찾는다 — 인덱스 하드코딩이면 컬럼을 추가/삭제할 때마다
        # 조용히 엉뚱한 값을 읽게 된다 (2026-08-14 컬럼 정리로 실제로 인덱스가 밀렸음)
        header = [str(h).strip() for h in values[0]]
        try:
            col_i = header.index(AGREEMENT_COL)
        except ValueError:
            log_info(f"ℹ️ 선별품질로그에 '{AGREEMENT_COL}' 컬럼이 아직 없음 → 오늘 값만으로 계산")
            raise ValueError("헤더 불일치")

        for row in values[1:]:
            if len(row) <= col_i:
                continue
            try:
                d = datetime.strptime(str(row[0]).strip()[:10], "%Y-%m-%d")
            except Exception:
                continue
            if d < cutoff or d.date() == today.date():  # 오늘 행은 위에서 이미 포함(중복 방지)
                continue
            # 시트에는 "75.0%" 형태로 저장되므로 % 기호를 떼고 되돌린다
            cell = str(row[col_i]).strip().rstrip("%")
            if not cell:
                continue
            try:
                ratios.append(float(cell) / 100)
            except ValueError:
                continue
    except Exception as e:
        log_info(f"ℹ️ 과거 선별품질로그 조회 실패 → 오늘 값만으로 계산: {e}")

    if not ratios:
        return None
    return sum(ratios) / len(ratios)


def archive_user_exclusions(df, selected_col="최종선택", headline_col="헤드라인",
                             source_col="매체명", url_col="URL", reason_col="선정이유",
                             gpt_col="GPT추천", user_reason_col="사용자제외사유"):
    """GPT는 추천했지만 사람이 승인 단계에서 제외한 기사를 '제외후보' 탭에 기사 단위로 남긴다.

    왜 필요한가: Job1이 쓰는 제외후보에는 "GPT가 애초에 추천 안 한 것"만 들어가고, 사람이
    웹앱에서 뺀 것은 그 이후(Job2)에 결정되어 어디에도 기사 단위 영구 기록이 없었다
    (2026-08-14 사용자 지적). API수집결과는 다음날 덮어써지고 퓨샷 JSON은 60일 롤링이라,
    "내가 왜 뺐는지"를 나중에 되짚을 원본이 사라지는 구조였다."""
    from utils.pipeline_config import (SHEET_EXCLUDED, EXCLUDED_HEADER,
                                        EXCLUDED_KIND_COL, EXCLUDED_KIND_USER)

    today_str = now_kst().strftime("%Y-%m-%d")
    gpt_v = df[gpt_col].astype(str).str.strip() == "V" if gpt_col in df.columns else True
    final_v = df[selected_col].astype(str).str.strip() == "V"
    excluded = df[gpt_v & ~final_v] if gpt_col in df.columns else df[~final_v]

    # 제외분이 0건이어도 early return 하지 않는다 — 같은 날 앞선 발송에서 제외했다가 다시
    # 승인한 경우, 옛 '사용자제외' 행이 남아 최종 상태와 어긋나기 때문. 빈 목록으로 교체해
    # 오늘자 기록을 비운다 (그날 마지막 발송 상태 = 최종본 원칙).
    rows = []
    for _, row in excluded.iterrows():
        user_reason = clean_cell(row.get(user_reason_col, ""))
        rows.append([
            today_str,
            str(row.get(headline_col, "")),
            str(row.get(source_col, "")),
            str(row.get(url_col, "")),
            # 사용자가 카드/세부로 남긴 사유가 있으면 그걸 우선 기록 (없으면 GPT 선정이유)
            user_reason or clean_cell(row.get(reason_col, "")),
            clean_cell(row.get(gpt_col, "")) if gpt_col in df.columns else "",
            clean_cell(row.get("확신도", "")),
            EXCLUDED_KIND_USER,
        ])

    try:
        # 오늘 행 중 '사용자제외'분만 교체 — Job1이 쓴 'GPT미추천' 행은 건드리지 않는다
        replace_today_and_append(SHEET_ID, SHEET_EXCLUDED, EXCLUDED_HEADER, today_str, rows,
                                  replace_only_where=(EXCLUDED_KIND_COL, EXCLUDED_KIND_USER))
        log_info(f"🗂️ 제외후보에 사용자 제외분 {len(rows)}건 기록 ({today_str}, 오늘자는 최종본으로 교체)")
    except Exception as e:
        log_error(f"⚠️ 사용자 제외분 기록 실패 (무시하고 계속): {e}")


def update_keyword_approvals(df, keyword_col="키워드", selected_col="최종선택"):
    """Job1이 기록해둔 오늘자 '키워드성과' 행에 최종승인수를 채워 넣는다.

    왜 Job2에서 하나: 후보수/GPT추천수는 수집 시점(Job1)에 정해지지만 최종승인은 사람이
    웹앱에서 확정한 뒤(Job2)에야 알 수 있다. 승인수까지 있어야 "추천은 되는데 실제로는
    한 번도 안 뽑히는 키워드"를 구분할 수 있다 (2026-08-14 사용자 지적).

    주의: SHEET_RAW에는 캡을 통과한 GPT 추천분만 있으므로, Job1 행에는 있는데 여기 없는
    키워드는 승인 0건으로 채운다. Job1 행이 아예 없으면(수집 없이 발송만 한 경우) 건너뛴다."""
    from utils.pipeline_config import KEYWORD_PERF_SHEET, KEYWORD_PERF_HEADER
    from utils.google_sheet_utils import get_all_values

    if keyword_col not in df.columns:
        log_info(f"ℹ️ '{keyword_col}' 컬럼이 없어 키워드성과 승인수 갱신을 건너뜁니다.")
        return

    today_str = now_kst().strftime("%Y-%m-%d")
    final_v = df[selected_col].fillna("").astype(str).str.strip() == "V"
    approved_by_kw = (
        df[final_v][keyword_col].map(clean_cell).value_counts().to_dict()
    )

    try:
        values = get_all_values(SHEET_ID, KEYWORD_PERF_SHEET)
    except Exception as e:
        log_error(f"⚠️ 키워드성과 조회 실패 (승인수 갱신 건너뜀): {e}")
        return

    today_rows = [r for r in values if r and len(r) >= 4 and str(r[0]).strip() == today_str]
    if not today_rows:
        log_info("ℹ️ 오늘자 키워드성과 행이 없어 승인수 갱신을 건너뜁니다 (수집 없이 발송만 한 경우).")
        return

    updated = []
    for r in today_rows:
        kw = clean_cell(r[1])
        # r[5](카테고리)는 2026-11-09 추가 — 구버전 행(그 전날 수집분)엔 없을 수 있어 len 체크.
        category = clean_cell(r[5]) if len(r) > 5 else ""
        updated.append([today_str, kw, clean_cell(r[2]), clean_cell(r[3]),
                        str(approved_by_kw.get(kw, 0)), category])

    try:
        replace_today_and_append(SHEET_ID, KEYWORD_PERF_SHEET, KEYWORD_PERF_HEADER,
                                  today_str, updated, retention_days=60)
        total_approved = sum(approved_by_kw.values())
        log_info(f"📈 키워드성과 승인수 갱신: {len(updated)}개 키워드 / 승인 {total_approved}건 반영")
    except Exception as e:
        log_error(f"⚠️ 키워드성과 승인수 갱신 실패 (무시하고 계속): {e}")


def log_selection_quality(df, gpt_col="GPT추천", selected_col="최종선택"):
    """GPT가 처음 추천한 것(gpt_col)과 사람이 최종 승인한 것(selected_col)을 비교해
    '선별품질로그' 탭에 하루 한 줄씩 남긴다. GPT 추천 정확도가 시간이 지나면서 실제로
    개선되고 있는지 눈으로 검증할 수 있는 지표. GPT추천 컬럼이 없는(이전 버전 Sheet) 경우엔
    비교 불가하므로 조용히 건너뜀.

    핵심 지표는 일치율@n = (GPT 상위 n개 ∩ 승인) ÷ n, n = 그날 최종승인 건수.
    "사람이 손대지 않고 GPT 상위 n개를 그대로 발송했다면 내 선택과 몇 % 같았나"를 뜻하며,
    완전자동화(4단계) 진입 판단에 그대로 쓰이는 값이다. 자세한 근거는 아래 주석 참고."""
    if gpt_col not in df.columns:
        log_info(f"ℹ️ '{gpt_col}' 컬럼이 없어 선별품질로그를 건너뜁니다 (신규 Sheet부터 기록됨).")
        return

    today = now_kst()
    today_str = today.strftime("%Y-%m-%d")
    gpt_v = df[gpt_col].astype(str).str.strip() == "V"
    final_v = df[selected_col].astype(str).str.strip() == "V"

    gpt_count = int(gpt_v.sum())
    final_count = int(final_v.sum())
    removed = int((gpt_v & ~final_v).sum())           # 사람이 제외 (GPT가 과다 추천한 것)

    # ── 랭킹 일치 지표 (2026-08-19 재설계, 사용자 지적으로) ──────────────────────
    # 버린 지표 ①"정확도(승인/추천) = 최종승인수÷GPT추천수": 분모는 추천 캡(50)으로 고정이고
    #   분자는 사용자의 승인 습관(늘 10~15건)으로 고정이라 항상 20~30%에 갇혔다. 승인 12건이
    #   GPT 순위 1~12위 그대로인 날(완벽)과 30~50위에서 겨우 찾아낸 날(엉망)이 똑같이 24%로
    #   찍혀서, GPT 실력 변화를 전혀 잡아내지 못했다. 7일평균정확도도 그 값의 평균이라 동일.
    # 버린 지표 ②"TOP15일치율 = 상위15위 중 승인 ÷ 15": 분모가 15로 고정인데 승인은 10~15건
    #   으로 날마다 달라서 "날마다 만점이 달라지는" 문제가 있었다 (10건 승인한 날은 GPT가
    #   완벽해도 10/15=67%가 천장). 날짜 간 비교가 불가능한 지표였다.
    #
    # 새 지표: n = 그날 승인 건수로 두고 GPT 상위 n개와 승인 n개를 "같은 개수끼리" 비교한다.
    #   완전 일치 시 항상 100%가 되어 날짜 비교가 가능해지고, 의미도 명확하다 —
    #   "GPT 상위 n개를 그대로 발송했다면 내 선택과 몇 % 같았나".
    # 함께 남기는 정수 2개 (n이 12쯤이라 비율보다 개수가 직관적):
    #   자동화시오발송 = n − 일치수 : 자동 발송했다면 사용자 기준과 달랐을 건수.
    #                                0~1건으로 안정되면 자동화 가능하다는 신호.
    #   순위권밖승인   = 승인분 중 순위가 없는(= GPT가 Top15 밖으로 밀어낸) 건수.
    #                                매일 0이면 50건까지 검토하는 안전망이 값을 못 만들고 있다는
    #                                뜻이라 검토 범위를 줄여도 되고, 2~4건이면 50건 유지 근거가 된다.
    # ⚠️ 이 지표들은 모두 "추천 50건 안에서의 랭킹 품질"만 본다. GPT가 애초에 50위 밖으로
    #    내친 기사를 사용자가 원했을지는 여전히 측정 불가(사용자가 보는 게 50건뿐) —
    #    기존 recall 사각지대와 같은 한계이며 이 변경으로 해결되지 않는다.
    agreement = None
    auto_miss = ""
    outside_rank = ""
    if "우선순위" in df.columns:
        # 빈 셀(NaN)과 비숫자는 to_numeric(errors="coerce")로 NaN 처리 → notna()가 순위 보유 여부.
        # (문자열 `!= ""` 비교는 NaN이 True가 되어 순위 없는 행까지 세어버린다 — 2026-08-14 버그)
        ranks = pd.to_numeric(df["우선순위"], errors="coerce")
        ranked = ranks.notna()
        ranked_count = int(ranked.sum())
        outside_rank = int((final_v & ~ranked).sum())
        # 비교 개수 k: 승인 건수와 순위 부여 건수 중 작은 쪽. GPT가 Top15까지만 순위를 매기므로
        # 승인이 15건을 넘는 날엔 k=15가 되고, 랭킹 실패로 순위가 없는 날엔 k=0이 되어 건너뛴다.
        k = min(final_count, ranked_count)
        if k > 0:
            # 값 비교(ranks <= k)가 아니라 "가장 작은 k개"를 취한다 — GPT 응답 이상으로 순위가
            # 1..n 연속이 아닐 때도 항상 정확히 k개를 비교하게 하기 위함.
            topk_idx = ranks[ranked].sort_values().index[:k]
            match = int(final_v.loc[topk_idx].sum())
            agreement = match / k
            auto_miss = k - match

    agreement_str = f"{agreement:.1%}" if agreement is not None else ""
    avg7 = _recent_agreement_average(today, agreement, days=7)
    avg7_str = f"{avg7:.1%}" if avg7 is not None else ""

    # 실험설정: 그날의 정확도가 "어떤 설정에서" 나온 값인지 매일 함께 기록 — 설정을 바꾼
    # 전후로 정확도가 실제로 움직이는지 나중에 대조할 수 있게 하는 A/B 실험 장치.
    # (환경변수만 바꾸면 다음 실행부터 자동으로 새 설정이 태그됨)
    experiment_config = (
        f"model={os.getenv('SELECTION_GPT_MODEL') or 'gpt-4o'}"
        f";fewshot_cap={os.getenv('FEWSHOT_EXAMPLES_CAP') or '40'}"
        f";예시선택=유사도"
    )

    row = [today_str, str(gpt_count), str(final_count), str(removed),
           agreement_str, avg7_str, str(auto_miss), str(outside_rank), experiment_config]
    try:
        replace_today_and_append(SHEET_ID, SHEET_QUALITY_LOG, QUALITY_LOG_HEADER, today_str, [row])
        log_info(
            f"📊 선별품질로그 기록: GPT추천 {gpt_count} / 최종승인 {final_count} "
            f"/ 사용자제외 {removed} / 일치율@n {agreement_str or 'n/a'} / 7일평균 {avg7_str or 'n/a'} "
            f"/ 자동화시오발송 {auto_miss if auto_miss != '' else 'n/a'}건 "
            f"/ 순위권밖승인 {outside_rank if outside_rank != '' else 'n/a'}건"
        )
    except Exception as e:
        log_error(f"⚠️ 선별품질로그 기록 실패: {e}")

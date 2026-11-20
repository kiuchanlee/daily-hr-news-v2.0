# src/utils/summarize_utils.py
# GAS의 Summarize.gs + DailySummary.gs를 Python으로 이식.
# ⚠️ 프롬프트 문구는 원본 그대로 유지 — 프롬프트 개선은 별도 작업으로 진행.

import time
from utils.logger import log_info, log_error
from utils.openai_client import get_client
from utils.pipeline_config import SUMMARY_GPT_MODEL

SUMMARY_PROMPT_TEMPLATE = """
너는 뉴스 요약 전문 Assistant야.
뉴스 본문을 아래 구조로 요약해줘.

[핵심 개념 - 반드시 이해할 것]
- 소제목 3개는 그 자체로 하나의 흐름을 이루는 '뼈대 문장'이며, 3개를 이어 읽으면 기사 전체가 요약된다.
- 각 소제목 아래 문단은 그 뼈대 문장에 '이어서' 더 깊은 세부 내용을 설명하는 '살'이다.
- 즉 소제목 3줄만 읽어도 기사의 흐름과 결론이 매끄럽게 파악되어야 한다.

[출력 형식] - 반드시 이 구조를 지킬 것
■ 소제목 문장1
소제목에 이어서 세부 내용을 설명하는 서술형 문단 (2~3문장)
■ 소제목 문장2
소제목에 이어서 세부 내용을 설명하는 서술형 문단 (2~3문장)
■ 소제목 문장3
소제목에 이어서 세부 내용을 설명하는 서술형 문단 (2~3문장)

[소제목(■) 작성 규칙 - 가장 중요]

1. 종결: 서술어('~했다','~한다')가 아니라 '단어형(명사형) 종결'로 끝낼 것
   (예: "~설립", "~주장", "~예고", "~강화", "~추진", "~부상")

2. 소제목은 반드시 '실제 일어난 사실'이어야 하며, '주제/카테고리/프레이밍 어구'로 쓰지 말 것
   - 판별법: 소제목만 보고 "그래서 무슨 일이 있었는데?"라는 의문이 들면 잘못된 것

3. 배경·이유는 별도 소제목으로 만들지 말고, 관련된 소제목 하나에 흡수시킬 것

4. '이미 하고 있거나 완료한 일' 다음에 다시 '목표/예정'으로 되돌아가는 모순 금지

5. 연결어(또한, 한편, 이에, 반면, 그러나 등)는 '논리 관계에 정확히 맞을 때만' 사용.

6. 인과 관계에서는 원인을 먼저, 결과를 나중에 배치할 것 (원인→결과 순서)

7. 주체 반복 금지: 3개 소제목이 같은 주체(기업·기관)를 다루면 주체명은 첫 소제목에만 쓰고,
   2·3번째는 "이를 바탕으로", "앞으로" 같은 이음말로 자연스럽게 이어받을 것

8. 3개 소제목의 논리 흐름: ①현상·배경 → ②전개·핵심 → ③결과·전망·과제

9. 각 소제목은 30~50자 권장

[문단 작성 규칙 - 반복 금지]
- 문단은 소제목에서 '이미 말한 내용을 반복하지 말고', 소제목에 이어서 그다음 세부 내용을 설명할 것
- 2~3문장의 서술형이며, 모든 문장은 '~습니다' 또는 '~입니다'체로 끝낼 것
- 능동태 사용, 어려운 용어는 쉽게 풀어쓸 것

[그룹핑 원칙]
- 소제목 하나 = 하나의 행위주체 또는 하나의 논점을 담는 완결 단위
- 같은 주체를 여러 소제목으로 쪼개지 말 것

[정렬 원칙 - 주제 성격에 맞출 것]
- 각 사 동향형(여러 기업이 같은 흐름): 행위자 순 (자사/자그룹 → 동종 선도사 → 업계 일반)
- 이슈 추적형(하나의 제도·사건): 인과/시간 순 (배경·계기 → 핵심 → 쟁점·전망)

[내용 원칙]
- 3개 소제목은 MECE하게: 서로 겹치지 않고 본문 핵심을 빠짐없이 다룰 것
- 중복 정보는 줄이고 핵심에 집중
- 감정·의견·추측 금지, 뉴스 본문에 있는 사실만 사용

[출력 시 주의]
- 위 형식만 출력하고 머리말·맺음말·설명은 붙이지 말 것
- 소제목 마커는 '■' 하나만 사용 (□, -, * 등 금지)
- 소제목과 문단 사이에 빈 줄을 넣지 말 것

다음 뉴스 본문을 위 형식으로 요약해줘:

{content}
"""


def call_gpt_summary(content: str) -> str:
    """기사 본문을 GPT로 3문단(■소제목) 요약. GAS Summarize.gs의 callGPTAPI와 동일 프롬프트."""
    prompt = SUMMARY_PROMPT_TEMPLATE.format(content=content)
    for attempt in range(2):
        try:
            response = get_client().chat.completions.create(
                model=SUMMARY_GPT_MODEL,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.5,
            )
            return response.choices[0].message.content.strip()
        except Exception as e:
            if attempt < 1:
                log_info(f"  ⏳ 요약 재시도 ({type(e).__name__})")
                time.sleep(2)
            else:
                log_error(f"⚠️ 요약 실패: {e}")
                return "요약 실패"


def summarize_selected_articles(df, content_col="본문", selected_col="최종선택", summary_col="GPT요약"):
    """최종선택=V이고 아직 요약 안 된 기사만 GPT로 요약. df를 그대로 수정해서 반환.
    (GAS의 summarizeImportantArticlesFromSheet와 동일하게, 이미 요약된 건 재호출하지 않음
     → 시트에서 V를 추가/제거만 한 뒤 재실행해도 비용이 최소화됨)"""
    if summary_col not in df.columns:
        df[summary_col] = ""
    # 시트에서 읽어온 빈 컬럼은 float64(all-NaN)일 수 있어, 문자열 대입 전에 object로 정규화
    # (read_sheet_as_dataframe에서도 정규화하지만, 다른 경로로 들어온 df에도 안전하도록 이중 방어)
    df[summary_col] = df[summary_col].fillna("").astype(object)

    targets = df[
        (df[selected_col] == "V")
        & (df[summary_col].fillna("") == "")
        & (df[content_col].fillna("") != "")
        & (~df[content_col].fillna("").str.startswith("❌"))  # 본문 수집 실패분은 GPT 호출 낭비 방지
    ]
    log_info(f"총 {len(targets)}개의 중요 기사 요약을 시작합니다.")

    for idx, row in targets.iterrows():
        preview = str(row[content_col])[:10].replace("\n", " ")
        log_info(f"  진행 중... 본문 시작: \"{preview}...\"")
        summary = call_gpt_summary(str(row[content_col]))
        df.at[idx, summary_col] = summary
        time.sleep(1.5)  # Rate limit 방지

    log_info("모든 요약 작업이 완료되었습니다.")
    return df


DAILY_SUMMARY_PROMPT_TEMPLATE = """
너는 사내 HR 뉴스레터의 오늘자 인트로를 작성하는 에디터야.

아래는 오늘 발송되는 뉴스 {total}건이야. 뉴스레터 본문에 실리는 카드 순서 그대로이고,
카테고리별로 묶여 있어 (각 기사는 헤드라인 + ■ 로 구분된 3문단 요약):
{list}

이 뉴스들을 읽고, 뉴스레터 맨 위에 들어갈 인트로 문단을 작성해줘.
각 기사의 3문단 요약을 참고해서, 헤드라인만으로는 알 수 없는 구체적인 내용(왜/어떻게/누가 반응했는지)까지 반영할 것.

[핵심 원칙 - 가장 중요]
- 인트로는 "오늘 이런 카테고리를 다뤘어요"라는 목차 안내가 아니라, "오늘 실제로 이런 일이 있었어요"라는 정보 전달이어야 한다.
- 판별법: 문장만 읽고 "그래서 무슨 내용인데?"라는 의문이 들면 잘못된 것.
- 3문단 요약 안의 구체적 사실(수치, 기관명, 반응)을 적극 활용해 인트로를 더 정보성 있게 만들 것

[전체 구조 - 순서가 가장 중요]
- 위에 주어진 카테고리 순서({order})를 절대 바꾸지 말고, 그 순서대로 카테고리당 정확히 1문장씩 쓸 것
- 각 카테고리 문장에는 그 카테고리의 대표 기사 1~2건의 실제 내용을 담을 것 (기사가 여러 건이면 앞 번호 기사를 우선)
- 다른 카테고리의 기사를 끌어와 섞지 말 것
- 마지막 문장: "총 {total}건의 HR 소식을 전해드립니다" 형태로 마무리
- 전체 150~250자 내외

[문장 규칙]
- 모든 문장은 '~습니다' 또는 '~입니다'체로 끝낼 것
- 서술어는 "전해드립니다", "담았습니다"처럼 소개하는 어투를 쓸 것
- 강조하고 싶은 핵심 키워드(회사명, 정책명, 이슈명)에는 **키워드** 형태로 마크(** **)를 감쌀 것 (2~4개 정도)
- 감정적 수식어(놀랍게도 등)나 과장된 표현 금지, 담백하고 간결하게
- 인사말(예: "즐거운 하루 되세요")은 절대 넣지 말 것

[출력 시 주의]
- 위 문단만 출력하고, 머리말·따옴표·설명은 절대 붙이지 말 것
"""


def get_daily_summary_paragraph(news_items: list) -> str | None:
    """헤드라인+3문단 요약결과 목록을 GPT에 보내 브리핑 문단을 받아온다. 실패 시 None."""
    if not news_items:
        return None

    # news_items는 이미 카드 순서(삼성→금융→대기업→정부→기타)로 정렬되어 들어온다.
    # 카테고리별로 묶어 번호(=카드 번호)와 함께 넘겨, 인트로가 같은 순서로 서술하게 한다.
    groups: list[tuple[str, list[str]]] = []
    for i, item in enumerate(news_items, 1):
        cat = item.get("category") or "기타"
        body = item.get("summary") or item.get("shortSummary") or ""
        if not groups or groups[-1][0] != cat:
            groups.append((cat, []))
        groups[-1][1].append(f"{i}. {item['headline']}\n{body}")
    blocks = [f"[{cat}]\n" + "\n\n".join(arts) for cat, arts in groups]
    prompt = DAILY_SUMMARY_PROMPT_TEMPLATE.format(
        list="\n\n".join(blocks),
        order=" → ".join(cat for cat, _ in groups),
        total=len(news_items),
    )

    try:
        response = get_client().chat.completions.create(
            model=SUMMARY_GPT_MODEL,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.6,
        )
        text = response.choices[0].message.content.strip()
        return text or None
    except Exception as e:
        log_error(f"⚠️ 오늘의 요약 생성 실패: {e}")
        return None

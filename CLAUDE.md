# daily-hr-news-v2.0 — 프로젝트 컨텍스트 (Claude Code용)

이 문서는 이 저장소를 다시 열어볼 때(사람이든 AI든) 왜 지금 이렇게 만들어져 있는지 빠르게
이해하도록 정리한 것. `README.md`는 "어떻게 쓰는지", 이 문서는 "왜 이렇게 만들었는지 + 이미
겪은 함정"에 집중한다.

## 이 프로젝트가 왜 생겼는가
기존 `daily-hr-news-scraping`(GitHub Actions) + Google Apps Script 파이프라인에 두 가지
문제가 있었음:
1. 스케줄링이 원하는 시간에 항상 돌지 않음 (GitHub Actions cron은 GitHub 스스로 "best effort"라고
   문서화 — 부하 시 수 분~수십 분 지연 가능)
2. 선별된 기사 품질이 낮았고, few-shot 프롬프트를 손으로 조금 고쳐도 개선 루프가 없었음

원본 저장소는 **절대 건드리지 않고**(에러 리스크 회피), 이 저장소를 새로 만들어 Python
단일 코드베이스로 재구축. GAS는 "시간기반 트리거 + 모바일 승인 웹앱"으로만 역할을 축소.

## 아키텍처 핵심 결정
- **Job1(수집)/Job2(발송) 분리**: 느린 수집(크롤링+GPT 선별, 수 분)과 빠른 발송(요약+조립+SMTP)을
  분리해서, "결과가 마음에 안 들면 Sheet에서 재선택 → Job2만 재실행"이 가능하게 함. 이게
  GAS 단일 스크립트 대비 유지한 핵심 장점.
- **Sheet에 후보 전량 업로드**: GPT가 추천 안 한 기사도 나중에 사람이 되살릴 수 있어야 해서,
  중복제거를 통과한 후보 전체(선택 여부 무관)를 본문까지 크롤링해서 올림.
- **GAS Web App을 fetch() 대신 google.script.run으로**: HtmlService 웹앱은
  `script.googleusercontent.com` 샌드박스 iframe에서 열려서, `fetch()`로 자기 자신의 exec URL을
  호출하면 크로스 오리진으로 취급돼 브라우저가 막는 경우가 잦았음("Failed to fetch"). 공식
  API인 `google.script.run`으로 전환해서 해결.
- **차트 데이터를 Sheet(GOOGLEFINANCE) 대신 yfinance로**: 아래 "겪은 버그" 참고.
- **선별 이유를 선택/제외 모두에 남김**: 퓨샷 학습 재료(good/bad)의 품질을 위해, GPT가 제외한
  이유도 구체적으로 남기도록 프롬프트를 확장 (`gpt_utils._select_batch`).

## 겪은 주요 버그와 해결책 (재발 방지용)

### 1. GitHub Actions에서 `creds.json`이 계속 깨짐
`cat <<'JSON' > creds.json \n ${{ secrets.X }} \n JSON` 형태로 멀티라인 JSON Secret을
heredoc에 직접 삽입하면 앞부분이 깨지는 문제가 반복 발생 (원인: Secret 값 자체가 복사 시
맨 앞 `{`를 놓친 상태로 저장된 것으로 추정). **해결**: `env:`로 매핑 후 `printf '%s' "$VAR" > file`
방식으로 전환. Secret을 다시 저장할 때도 파일 전체(중괄호 포함)를 정확히 복사했는지 항상 재확인.

### 2. GAS 승인 페이지의 중첩 백틱(`) 문법 오류
큰 템플릿 리터럴(```const html = `...`;```) 안에서 클라이언트 JS 코드가 또 백틱 템플릿 리터럴을
쓰면(예: `` `현재 단계: ${x}` ``), 안쪽 백틱이 바깥 문자열을 조기 종료시켜 "Unexpected identifier"
구문 오류가 남. **해결**: GAS로 보내는 클라이언트 스크립트 안에서는 템플릿 리터럴을 쓰지 않고
문자열 `+` 이어붙이기만 사용.

### 3. GOOGLEFINANCE 기반 차트가 KOSPI/S&P500만 간헐적으로 빈 값
Google Sheet "차트" 탭의 GOOGLEFINANCE 배열 수식이 삼성화재/원달러환율은 항상 잘 나오는데
KOSPI/S&P500만 계속 비어서 옴. `.get()`, `batch_get()`, `get_all_values()` 통짜 읽기 세 가지
전혀 다른 조회 방식으로도 재현 → Sheet/조회방식 문제가 아니라 GOOGLEFINANCE 자체의 변동성으로
결론. **해결**: `yfinance`로 완전히 교체 (`chart_utils.py`). 티커: 삼성화재=`000810.KS`,
환율=`KRW=X`, KOSPI=`^KS11`, S&P500=`^GSPC`.

### 4. 개별종목 시세 타일이 안 보임
"금융시장" Sheet에서 지수(KOSPI 등)는 `6358`처럼 콤마 없이, 종목(삼성화재 등)은 `642,000`처럼
콤마 포함 서식으로 표시됨. `float("642,000")`이 그냥 실패해서 해당 타일이 조용히 빈 문자열을
반환하고 있었음. **해결**: `email_utils._to_float()`가 콤마를 제거하고 변환.

### 5. 차트 이미지의 한글이 깨짐(□□□)
GitHub Actions Ubuntu 러너의 matplotlib 기본 폰트(DejaVu Sans)에 한글 글리프가 없음.
**해결**: `send.yml`에 `apt-get install fonts-nanum` 추가 + `chart_utils._setup_korean_font()`가
matplotlib 폰트 매니저에 나눔고딕을 등록.

### 6. "발송 완료"인데 승인 페이지에 "발송 실패" 팝업
`send.yml`의 **부가** 스텝(fewshot_examples.json 자동 커밋 `git push`)이 경합으로 실패하면,
실제 이메일은 이미 정상 발송됐어도 GitHub Actions run 전체의 conclusion이 `failure`로 찍힘 →
승인 페이지가 그 conclusion만 보고 "실패" 팝업을 띄움. **해결**: 그 스텝에
`continue-on-error: true` 추가 (부가 기능 실패가 본 작업 결과 판정에 영향 주지 않게).

### 7. Google Sheets가 날짜/시트 이름을 예상과 다르게 다룸
- `일자` 컬럼에 "YYYY-MM-DD" 문자열을 넣어도 Sheets가 자동으로 날짜 타입 셀로 인식해버려서,
  GAS가 `getValues()`로 읽으면 JS `Date` 객체가 나오고, 그대로 문자열화하면
  `"Mon Aug 10 2026 00:00:00 GMT+0900..."`처럼 의미없는 값이 됨. → `formatDateCell_()`로
  Date 객체면 다시 `yyyy-MM-dd`로 포맷.
- 시트 탭 이름이 코드의 상수와 정확히 일치해야 함 (예: `네이버API(첨부파일용)` → 지금은
  `API수집결과`로 변경) — 안 맞으면 `WorksheetNotFound` 예외가 나는데, gspread 예외 메시지가
  탭 이름만 담고 있어서 에러 로그가 짧고 헷갈림 (`❌ 시트 업로드 실패: <탭이름>` 처럼 보임).

## 2026-08-11 2차 개선: JOB1 결과물을 "GPT 추천분만"으로 축소
초기 설계는 "중복제거 통과한 후보 전량을 크롤링해서 Sheet에 올리고, 사람이 웹앱에서 GPT가
놓친 기사도 자유롭게 되살릴 수 있게" 하는 것이었음. 실제 운영해보니 후보 전량 크롤링 비용/시간이
아깝고, 사람이 결국 GPT 추천분 안에서만 승인/제외를 결정하는 흐름이 더 명확하다는 판단으로
방향을 바꿈:
- `hra_news_step1.py`: GPT 선별(+novelty 검증) 후, 선택 건수가 `MAX_SELECTED`(기본 50)를
  넘으면 매체 신뢰도 점수(`gpt_utils.MEDIA_PRIORITY_MAP`) 기준 상위 건만 "최종선택"을 유지.
  `GPT추천` 컬럼은 캡 적용 전 원래 추천 그대로 보존(선별품질로그 비교용).
- `hra_news_step2.py`: 본문 크롤링 + `API수집결과` 업로드 대상을 "최종선택=V"인 행만으로 축소.
  V가 아닌 행(GPT 미추천 + 캡 초과분)은 크롤링 없이 `제외후보` 탭에 헤드라인/매체명/URL/이유만
  가볍게 로그.
- **트레이드오프(의도적, 사용자 승인됨)**: GPT가 애초에 추천하지 않은 기사를 모바일 웹앱에서
  되살려 승인하는 기능이 사라짐. `제외후보` 탭에서 사람이 수동으로 열어볼 수는 있지만, 자동
  복구 UI는 없음. 대신 웹앱 목록이 항상 50건 이하로 짧아지고, 크롤링 비용/시간이 줄어듦.
- `gas/Trigger.gs`: 승인 페이지의 Job1/Job2 상태줄에 각각 "다시 수집" / "승인 및 발송" 버튼을
  인라인으로 추가 (기존엔 statusBox 하단에 재수집 버튼만 있었고, 승인/발송은 폼 맨 아래에만 있었음).

## 남아있는 설계상 트레이드오프 (의도적 선택)
- **JOB1 결과물 범위 축소**: 바로 위 섹션 참고 — GPT 미추천 후보는 웹앱에서 되살릴 수 없음.
- **novelty 검증은 강제 제외하지 않음**: TF-IDF 헤드라인 유사도만으로 판단해서 오탐 위험이
  있음 — 경고 태그만 붙이고 최종 판단은 사람에게 맡김.
- **"승인 및 발송"은 항상 강제 재발송(`force: true`)**: 사람이 명시적으로 누른 행동이라는
  전제. 자동 18:00 폴백만 중복발송 방지를 유지.
- **선별 모델은 기본 gpt-4o 유지**: 비용상 gpt-4o-mini로 낮추는 게 유력한 최적화 지점이지만,
  품질 저하 여부를 실제로 A/B 테스트하기 전까지는 바꾸지 않음 (`SELECTION_GPT_MODEL` 환경변수로
  전환 가능하게만 해둠).

## 관련 문서
- `README.md` — 설정/실행 방법
- `hra_news_report/progress_notes.md` (별도 로컬 저장소, 구 `contetn_report`) — 이 프로젝트가
  나오기 전까지의 의사결정 히스토리 (news_bot.py 스탠드얼론 스크립트는 2026-08-12 삭제됨)

# daily-hr-news-v2

기존 `daily-hr-news-scraping` + GAS 파이프라인을 Python 단일 코드베이스로 통합한 버전.
GAS는 "트리거 알람 + 모바일 승인 웹페이지" 역할만 남고, 나머지(수집·선별·요약·발송)는
전부 이 저장소의 GitHub Actions에서 Python으로 실행된다.

## 전체 흐름

```
[GAS 시간기반 트리거] 매일 15:00 KST
        │ GitHub workflow_dispatch (collect.yml)
        ▼
[GitHub Actions: 수집 파이프라인]
  네이버수집 → 중복제거(TF-IDF+GPT-mini) → GPT-4o 선별
  → 후보 전량 본문 크롤링 → Google Sheet 업로드 (최종선택 V/빈칸 포함)
  → "후보 준비완료" 알림 메일 발송 (모바일 메일 앱 push로 알림 역할)

        ⏸ 모바일 웹페이지(북마크)에서 후보 검토, 체크박스로 재선택
           (페이지 상단에 Job1/Job2 최근 실행 상태 표시, "다시 수집하기" 버튼으로 Job1 재실행 가능)

        │ "승인 및 발송" 탭                    ⏰ 또는 18:00까지 무응답
        ▼                                        │ (동일 로직 자동 실행)
[GAS: doPost / runSendFallback] ────────────────────┘
        │ GitHub workflow_dispatch (send.yml)
        ▼
[GitHub Actions: 발송 파이프라인]
  Sheet 읽기(V만) → 요약(신규만 GPT) → 정렬 → 인트로문단 → 차트(yfinance) → SMTP 발송
  → 발송이력 Sheet 탭에 기록 + data/fewshot_examples.json 자동 갱신(60일 롤링)
```
차트(삼성화재 주가/원달러환율/KOSPI/S&P500)는 Google Sheet가 아니라 `yfinance` 라이브러리로
직접 조회한다 (`utils/chart_utils.py`). 원래 Sheet의 "차트" 탭(GOOGLEFINANCE 수식)으로 시도했으나
KOSPI/S&P500 계열에서 간헐적으로 빈 값이 반환되는 문제가 있어 교체함 — "차트" 탭은 더 이상
쓰이지 않는다 (지워도 무방, 참고용으로 남겨둬도 무방).

## 설정이 필요한 것

### 1. GitHub Secrets (저장소 Settings → Secrets and variables → Actions)
| Secret | 설명 |
|---|---|
| `GOOGLE_SERVICE_ACCOUNT_JSON` | 기존과 동일한 서비스 계정 JSON |
| `NAVER_CLIENT_ID` / `NAVER_CLIENT_SECRET` | 네이버 뉴스 검색 API |
| `OPENAI_API_KEY` | GPT 선별/요약/인트로 생성용 |
| `SHEET_ID` | **새로 복사한 테스트용 Sheet의 ID** (기존 운영 Sheet 아님) |
| `EMAIL_RECIPIENTS` | 쉼표로 구분된 수신자 목록 |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_USER` / `SMTP_PASSWORD` / `SMTP_SENDER` | 발송용 SMTP 정보 (collect.yml의 "준비완료" 알림 메일에도 동일하게 사용) |
| `APPROVAL_PAGE_URL` | (선택) GAS 웹앱 배포 URL + `?token=...` 전체 — "준비완료" 알림 메일에 승인 페이지 바로가기 버튼을 넣기 위함. 없으면 버튼 없이 안내 문구만 나감 |

### 2. Google Sheet
- 기존 Sheet를 복사한 테스트용 Sheet 사용 (운영 Sheet 건드리지 않음)
- 시트 탭 `네이버API(첨부파일용)` — 기존과 동일 구조, 이제 **후보 전량**이 올라옴
- 신규 탭 `발송이력` — 코드가 자동 생성하므로 미리 만들 필요 없음
- 시트를 GAS 프로젝트에 바인딩 (Extensions → Apps Script)

### 3. GAS 프로젝트 (`gas/Trigger.gs`)
1. 위에서 바인딩한 Apps Script 프로젝트에 `gas/Trigger.gs` 내용을 붙여넣기
2. 코드 상단의 `GITHUB_OWNER`, `GITHUB_REPO` 값 확인 (기본값이 이 저장소를 가리킴)
3. **프로젝트 설정 → 스크립트 속성**에 추가:
   - `GITHUB_TOKEN`: `repo` + `workflow` 권한이 있는 GitHub Personal Access Token
   - `APPROVAL_TOKEN`: 모바일 페이지 URL에 붙일 임의의 비밀 문자열 (추측하기 어렵게)
4. **배포 → 새 배포 → 웹 앱**으로 배포 (실행 사용자: 나, 액세스: 나만 또는 링크가 있는 모든 사용자)
5. 배포된 URL + `?token=<APPROVAL_TOKEN>`을 모바일 브라우저에 북마크
   - 이 전체 URL을 GitHub Secret `APPROVAL_PAGE_URL`에도 넣어두면, 수집 완료 알림 메일에 바로가기 버튼이 생김
6. **트리거** 메뉴에서 시간기반 트리거 2개 등록:
   - `runCollectTrigger` — 매일, 15:00~16:00
   - `runSendFallback` — 매일, 18:00~19:00

### 승인 페이지 부가 기능
- 상단에 Job1(수집)/Job2(발송)의 **가장 최근 실행 상태**가 뱃지로 표시됨 (진행중/완료/실패), 진행중일 때는 15초마다 자동 갱신
- **"🔄 다시 수집하기"** 버튼: 결과가 마음에 안 들면 여기서 바로 `collect.yml`을 재실행 가능 (Sheet를 다시 열지 않아도 됨)

## 로컬 실행 (테스트용)

```
pip install -r requirements.txt
python src/main_pipeline.py              # 수집 (step0~2)
python src/hra_news_step3_send.py --dry-run   # 발송 미리보기 (실제 발송 없음)
python src/hra_news_step3_send.py             # 실제 발송
python src/hra_news_step3_send.py --force     # 오늘 이미 발송했어도 강제 재발송
```

로컬 실행 시 `creds.json`(서비스 계정)과 아래 환경변수가 필요합니다:
`NAVER_CLIENT_ID`, `NAVER_CLIENT_SECRET`, `OPENAI_API_KEY`, `SHEET_ID`,
`EMAIL_RECIPIENTS`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_SENDER`

## 알려진 이슈
- Sheet 구조가 기존과 조금이라도 다르면 (컬럼명 등) `pipeline_config.py`/각 utils 파일의
  컬럼명 참조를 맞춰야 함 — 실제 복사한 Sheet로 첫 실행 시 확인 필요.
- 차트는 `yfinance`(Yahoo Finance)로 조회하므로 GitHub Actions 러너가 Yahoo에 접근 가능해야
  함 (일반적으로 문제 없음). 개별 티커 조회가 실패해도 그 차트만 생략되고 나머지는 정상 발송됨.

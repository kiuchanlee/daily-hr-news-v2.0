# daily-hr-news-v2.0

기존 `daily-hr-news-scraping`(GitHub Actions) + Google Apps Script 파이프라인을 Python
단일 코드베이스로 통합한 버전. GAS는 "시간기반 트리거 + 모바일 승인 웹앱" 역할만 남고,
나머지(수집·중복제거·선별·요약·발송·차트·기록)는 전부 이 저장소의 GitHub Actions에서
Python으로 실행된다.

> 원본 저장소(`daily-hr-news-scraping`)는 이 프로젝트가 안정화되기 전까지 손대지 않고
> 그대로 남겨두는 것을 원칙으로 함.

## 전체 흐름

```
[GAS 시간기반 트리거] 매일 15:00 KST
        │ GitHub workflow_dispatch (collect.yml)
        ▼
[GitHub Actions: 수집 파이프라인 (Job1)]
  네이버수집 → 중복제거(TF-IDF+GPT-mini 2단계) → GPT-4o 선별(A~E 기준, 선택/제외 모두 사유 남김)
  → novelty 검증(최근 3일 발송이력과 유사기사 경고 태그)
  → 상위 MAX_SELECTED(기본 50)건 캡 → 캡 통과분만 본문 크롤링
  → Google Sheet 'API수집결과' 탭 업로드 (캡 통과분만, 최종선택 V + GPT추천 스냅샷 포함)
  → 캡에서 빠진/GPT 미추천 후보는 본문 크롤링 없이 '제외후보' 탭에 로그만 남김
  → "후보 준비완료" 알림 메일 발송 (헤드라인 목록 포함, 모바일 메일 앱 push로 알림 역할)

        ⏸ 모바일 웹앱(홈화면에 추가 가능)에서 후보 검토·재선택
           (선택분 우선정렬 + 전체 순번, Job1/Job2 실행상태·시작완료시각 표시,
            오늘 자동/수동 수집 집계, 각 Job 상태줄에 "다시 수집" / "승인 및 발송" 버튼)

        │ "승인 및 발송" 클릭                  ⏰ 또는 18:00까지 무응답
        ▼ (팝업 확인)                            │ (동일 로직 자동 실행, 중복발송 방지 유지)
[GAS: approveSelection / runSendFallback] ──────────┘
        │ GitHub workflow_dispatch (send.yml, force=true)
        ▼
[GitHub Actions: 발송 파이프라인 (Job2)]
  Sheet 읽기(V만) → 요약(신규만 GPT) → 카테고리 정렬 → 인트로문단 GPT
  → 차트 4종(yfinance 직접 조회, '차트' Sheet에도 값 기록) → SMTP 발송
  → 발송이력 Sheet 탭 기록(오늘자는 최종 1벌만, 이전 날짜는 누적) + fewshot 예시 자동 갱신(60일 롤링)
  → 선별품질로그 Sheet 탭에 GPT추천 vs 사용자 최종승인 비교 적재
```

## 사람이 개입하는 지점 (요약)
- **모바일 승인 페이지**: 후보 검토, 체크박스 재선택, 승인 버튼
- **18:00 자동 폴백**: 승인 안 하면 현재 상태 그대로 발송 (검수를 강제하지 않되, 방치돼도 발송은 되게)
- 그 외 전부 자동 — 사람이 코드나 Sheet를 직접 만질 일은 설계상 없음 (문제 생겼을 때만 예외)

## 설정이 필요한 것

### 1. GitHub Secrets (저장소 Settings → Secrets and variables → Actions → **Repository secrets**,
   Environment secrets 아님 — job에 `environment:` 지정이 없어서 안 읽힘)

| Secret | 설명 |
|---|---|
| `GOOGLE_SERVICE_ACCOUNT_JSON` | 서비스 계정 JSON 전체 내용. **Base64 등 변형 없이 원문 그대로** — Secret에 붙여넣을 때 맨 앞 `{`가 잘리지 않았는지 재확인 (겪었던 실제 버그, CLAUDE.md 참고) |
| `NAVER_CLIENT_ID` / `NAVER_CLIENT_SECRET` | 네이버 뉴스 검색 API |
| `OPENAI_API_KEY` | GPT 선별/요약/인트로 생성용 |
| `SHEET_ID` | 테스트/운영용 Sheet의 ID |
| `EMAIL_RECIPIENTS` | 쉼표로 구분된 수신자 목록 (여러 명 가능) |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_USER` / `SMTP_PASSWORD` / `SMTP_SENDER` | 발송용 SMTP. Gmail이면 `SMTP_PASSWORD`는 일반 로그인 비밀번호가 아니라 **앱 비밀번호**(공백 제거하고 입력) |
| `APPROVAL_PAGE_URL` | (선택) GAS 웹앱 배포 URL + `?token=...` 전체 — 알림 메일의 "승인 페이지 열기" 버튼용 |

### 2. Google Sheet
- 탭 `API수집결과` — GPT 추천분(최대 `MAX_SELECTED`=50건) + `최종선택`/`선정이유`/`GPT추천` 컬럼 (헤더 3행)
- 탭 `제외후보` — GPT가 추천하지 않았거나 캡 초과로 제외된 후보 로그 (날짜/헤드라인/매체명/URL/선정이유,
  본문 크롤링 없음). 코드가 자동 생성, 미리 만들 필요 없음. **주의**: 여기 있는 기사는 웹앱에서
  되살릴 수 없음 — 필요하면 Sheet에서 직접 확인 후 수동으로 처리
- 탭 `발송이력`, `선별품질로그` — 코드가 자동 생성 (헤더도 자동으로 붙음), 미리 만들 필요 없음
- 탭 `금융시장` — 당일 시세 타일용 (KOSPI/S&P500/NASDAQ/원달러환율 4행 + 개별종목 5행,
  숫자 셀에 천단위 콤마가 있어도 코드가 자동으로 처리함)
- 탭 `차트` — 더 이상 읽지 않음(차트는 yfinance로 직접 조회). 코드가 yfinance 값을 참고용으로
  다시 써넣긴 하지만, 지워도 파이프라인에 영향 없음
- 서비스 계정 이메일(`client_email`)을 이 Sheet에 **편집자**로 공유해야 함
- 시트를 GAS 프로젝트에 바인딩 (확장 프로그램 → Apps Script)

### 3. GAS 프로젝트 (`gas/Trigger.gs`)
1. 바인딩한 Apps Script 프로젝트에 `gas/Trigger.gs` 내용을 통째로 붙여넣기
2. 코드 상단 `GITHUB_OWNER`, `GITHUB_REPO` 값 확인
3. **프로젝트 설정 → 스크립트 속성**에 추가:
   - `GITHUB_TOKEN`: `repo` + `workflow` 권한의 GitHub Personal Access Token
   - `APPROVAL_TOKEN`: 모바일 페이지 URL에 붙일 임의의 비밀 문자열
4. **배포 → 새 배포 → 웹 앱**: 실행 사용자 **나**, 액세스 **모든 사용자**
   (액세스를 "나만"으로 하면 로그인 상태에 따라 `google.script.run`이 실패하는 경우가 있었음 —
   토큰 검사가 실질적인 접근 제어를 대신하므로 "모든 사용자"가 더 안정적)
5. 배포 URL + `?token=<APPROVAL_TOKEN>`을 모바일 브라우저에 북마크
   - Safari: 공유 → **홈 화면에 추가** — 앱처럼 전체화면으로 열림
   - 이 전체 URL을 GitHub Secret `APPROVAL_PAGE_URL`에도 등록
6. **트리거** 메뉴에서 시간기반 트리거 2개 등록:
   - `runCollectTrigger` — 매일, 15:00~16:00
   - `runSendFallback` — 매일, 18:00~19:00
7. 코드 수정 후에는 **배포 관리 → 새 버전**으로 다시 배포해야 반영됨 (저장만으로는 안 됨)

### 승인 페이지 기능
- 선택된(V) 카드를 먼저, 미선택 카드를 나중에 정렬 + 전체 1~N 순번
- Job1(수집)/Job2(발송) 최근 실행 상태 뱃지(진행중/완료/실패) + 현재 진행 단계 + 시작·완료 시각
- 오늘 자동수집 완료 여부 / 수동 실행 횟수 표시
- "🔄 다시 수집하기" 버튼 (Sheet를 안 열어도 Job1 재실행)
- "승인 및 발송" — 오늘 이미 보냈어도 항상 강제 재발송(사람이 직접 누른 행동이므로), 완료 팝업

## 로컬 실행 (테스트용)

```
pip install -r requirements.txt
python src/hra_news_step0.py                  # 1/3 네이버 수집
python src/hra_news_step1.py                  # 2/3 중복제거 + GPT 선별 + novelty 검증
python src/hra_news_step2.py                  # 3/3 본문 크롤링 + Sheet 업로드
python src/hra_news_step3_send.py --dry-run   # 발송 미리보기 (실제 발송 없음)
python src/hra_news_step3_send.py             # 실제 발송
python src/hra_news_step3_send.py --force     # 오늘 이미 발송했어도 강제 재발송
```

로컬 실행 시 `creds.json`(서비스 계정)과 아래 환경변수가 필요합니다:
`NAVER_CLIENT_ID`, `NAVER_CLIENT_SECRET`, `OPENAI_API_KEY`, `SHEET_ID`,
`EMAIL_RECIPIENTS`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_SENDER`

## 테스트 모드 (전체 파이프라인을 몇 분 안에)

키워드 200개+ 전체 수집 없이 파이프라인 전 과정을 빠르게 돌려보는 모드.
GitHub Actions에서 **Run workflow 클릭 시 `test_mode` 체크박스만 켜면** 나머지는 전부 자동:

1. **수집 테스트**: Actions → "수집 파이프라인 (Job1)" → Run workflow → `test_mode` 체크
   - 키워드 앞 **10개만** 수집 → GPT 선별/랭킹 → **`API수집결과_TEST` 탭**에 업로드
   - 운영 스테이징(`API수집결과`)은 안 건드림. 준비완료 알림은 `[TEST]` 제목으로 첫 번째 수신자에게만
2. **발송 테스트**: Actions → "발송 파이프라인 (Job2)" → Run workflow → `test_mode` 체크
   - `API수집결과_TEST` 탭에서 읽어 요약→정렬→이메일 조립 → **첫 번째 수신자에게만 `[TEST]` 메일**
   - 발송이력/퓨샷/선별품질로그는 **일절 갱신 안 함** (운영 데이터 오염 방지), 중복발송 가드도 무시라 몇 번이든 재실행 가능

로컬에서도 동일: `TEST_MODE=true KEYWORD_LIMIT=10 SHEET_RAW=API수집결과_TEST` 환경변수로 실행.
참고: 테스트 모드는 웹앱(모바일 승인 페이지) 단계를 건너뜀 — 웹앱은 운영 탭(`API수집결과`)만 읽음.

## 비용/품질 참고
- 기사 선별(`gpt_utils._select_batch`)이 하루 전체 후보(200~400건 안팎)를 60건 배치로 나눠
  **gpt-4o**로 처리 — 파이프라인에서 가장 비용이 큰 지점 (요약은 V로 선택된 5~10건만 처리).
  `SELECTION_GPT_MODEL` 환경변수로 `gpt-4o-mini` 등 다른 모델을 넣어 품질 저하 없이 비용을
  줄일 수 있는지 A/B 테스트해볼 수 있음 (기본값은 gpt-4o 유지).
- 중복제거는 TF-IDF(무료) 1차 + gpt-4o-mini(저비용) 2차 — 이미 효율적인 구조.

## 알려진 이슈 / 제약
- Sheet 구조가 조금이라도 다르면(컬럼명 등) `pipeline_config.py`/각 utils 파일의 컬럼명
  참조를 맞춰야 함.
- 차트는 `yfinance`(Yahoo Finance)로 조회 — GitHub Actions 러너가 Yahoo에 접근 가능해야 함
  (일반적으로 문제 없음). 개별 티커 조회가 실패해도 그 차트만 생략되고 나머지는 정상 발송.
- novelty 검증(최근 유사기사 경고)은 헤드라인 텍스트 유사도 기반이라 완벽하지 않음 —
  강제 제외를 하지 않고 경고 태그만 붙이는 것도 그 이유.
- "발송 실패" 오탐: fewshot 자동커밋 스텝을 `continue-on-error: true`로 처리해서 해결했지만,
  이 스텝 자체가 실패했다는 사실은 로그에서만 확인 가능 (승인 페이지에는 안 보임).

## 더 자세한 배경/설계 이력
`CLAUDE.md` 참고 — 지금까지 겪은 주요 버그와 그 원인·해결책이 정리되어 있음
(GAS 샌드박스 iframe, 콤마 파싱, GOOGLEFINANCE 변동성 등).

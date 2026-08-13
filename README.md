# daily-hr-news-v2.0

[![Job1 수집](https://github.com/kiuchanlee/daily-hr-news-v2.0/actions/workflows/collect.yml/badge.svg)](https://github.com/kiuchanlee/daily-hr-news-v2.0/actions/workflows/collect.yml)
[![Job2 발송](https://github.com/kiuchanlee/daily-hr-news-v2.0/actions/workflows/send.yml/badge.svg)](https://github.com/kiuchanlee/daily-hr-news-v2.0/actions/workflows/send.yml)

## [프로젝트 설명]

- HR 뉴스를 매일 자동으로 **수집 → GPT 선별 → 사람 승인 → 이메일 발송**하는 파이프라인
- 기존 `daily-hr-news-scraping`(GitHub Actions) + Google Apps Script 이원 구조를
  **Python 단일 코드베이스**로 통합한 v2
- GAS는 "시간기반 트리거 + 모바일 승인 웹앱" 역할만 담당하고, 나머지(수집·중복제거·선별·
  요약·발송·차트·기록)는 전부 이 저장소의 GitHub Actions에서 실행
- 원본 저장소(`daily-hr-news-scraping`)는 안정화 전까지 손대지 않고 그대로 보존

## [최종 목표]

- **GPT 추천만으로 사람 개입 없이 원하는 기사가 정확히 발송되는 완전자동화**
- 그 전까지는 매일의 사람 선택(승인/제외/제외사유)을 자동으로 데이터화해 개선 근거로 축적
- 단계별 접근: ① 확신도 데이터 축적 → ② 정확도 지표 관찰(현재) → ③ 랭킹 일치율 검증
  → ④ 지표가 안정적으로 높아지면 확신도 "상"부터 단계적 자동 승인

---

## 📅 주요 업데이트 이력

전체 상세 이력은 [CHANGELOG.md](CHANGELOG.md) 참고.

**26.08.14**
- 수집 병렬화: 키워드별 API 호출 동시 8개 (결과·정확도 동일, 실측 8배 단축)
- 키워드를 Sheet `키워드` 탭에서 관리 (코드 수정 없이 조정, 실패 시 코드 목록 폴백)
- 키워드성과 로그 + 자동 휴면(최근 30일 GPT추천 0건 키워드 자동 제외)
- 월간 키워드 리뷰 워크플로우: GPT가 추가/정리 키워드를 `키워드제안` 탭에 제안

**26.08.13**
- 자동화 로드맵 1~3단계: GPT 확신도(상/중/하), 정확도·7일평균·TOP15일치율 지표, Top15 우선순위 랭킹
- 테스트 모드: 체크박스 하나로 10개 키워드 전 과정 테스트 (운영 데이터 무손상)
- 퓨샷 개선: 오늘 후보 유사도 기반 예시 선택, good/bad 모순 자동 정리
- 웹앱 제외사유 카드(5종) + 유사기사 자동 필터링(경고 기사 자동 선택 해제 + 카드 자동 선택)
- 전체 시각 KST 고정, 시트 컬럼 정리(네이버요약/GPT요약 개명), A/B 실험 장치
- 저장소 이름 변경: `daily-hr-news-v2` → `daily-hr-news-v2.0`

**26.08.12**
- 웹앱 UX: 선택 카운터·전체선택/제외(스크롤 고정), 승인 버튼 개수 표시, 유사기사 경고 배지
- 제외사유 선택 입력 → 퓨샷 bad 예시에 최우선 반영
- 퓨샷 bad 라벨링 옵션 A ("GPT추천했는데 미선택"만 bad)
- 차트: 최고/최저 라벨, 그리드라인, x축 겹침 방지

**26.08.11**
- JOB1 결과물을 GPT 추천 상위 50건으로 축소 (제외후보 탭 분리)
- 유사기사 경고(novelty 검증), 선별품질로그 신설
- 차트 데이터 GOOGLEFINANCE → yfinance 교체
- 실전 테스트에서 발견된 버그 일괄 수정

**26.08.10**
- v2 최초 구축: Job1(수집)/Job2(발송) 분리, GAS→Python 통합, 모바일 승인 웹앱, 퓨샷 자동 누적

---

## 목차

1. [시스템 개요](#1-시스템-개요)
   - 1.1 [전체 흐름](#11-전체-흐름)
   - 1.2 [사람이 개입하는 지점](#12-사람이-개입하는-지점)
   - 1.3 [자동 개선 루프 (완전자동화 로드맵)](#13-자동-개선-루프-완전자동화-로드맵)
2. [설정](#2-설정)
   - 2.1 [GitHub Secrets](#21-github-secrets)
   - 2.2 [Google Sheet](#22-google-sheet)
   - 2.3 [GAS 프로젝트](#23-gas-프로젝트-gastriggergs)
3. [실행·테스트·실험](#3-실행테스트실험)
   - 3.1 [로컬 실행](#31-로컬-실행)
   - 3.2 [테스트 모드](#32-테스트-모드)
   - 3.3 [키워드 관리·리뷰](#33-키워드-관리리뷰)
   - 3.4 [A/B 실험 방법](#34-ab-실험-방법)
4. [운영 참고](#4-운영-참고)
   - 4.1 [비용/품질](#41-비용품질)
   - 4.2 [알려진 이슈 / 제약](#42-알려진-이슈--제약)
5. [관련 문서](#5-관련-문서)

---

## 1. 시스템 개요

### 1.1 전체 흐름

```
[GAS 시간기반 트리거] 매일 15:00 KST
        │ GitHub workflow_dispatch (collect.yml)
        ▼
[GitHub Actions: 수집 파이프라인 (Job1)]
  네이버수집 → 중복제거(TF-IDF+GPT-mini 2단계)
  → GPT-4o 선별 (A~E 기준, 확신도 상/중/하, 선정이유 — 퓨샷: 하드코딩 예시 + 오늘 후보와
    유사한 자동누적 예시)
  → novelty 검증(최근 3일 발송이력과 유사하면 경고 태그 + 자동 선택 해제)
  → 상위 MAX_SELECTED(기본 50)건 캡 → GPT Top15 우선순위 랭킹 → 캡 통과분만 본문 크롤링
  → Sheet 'API수집결과' 탭 업로드 / 나머지는 '제외후보' 탭에 로그(GPT추천여부·확신도 포함)
  → "후보 준비완료" 알림 메일

        ⏸ 모바일 웹앱에서 후보 검토·재선택
           (TOP N 배지 우선 정렬, 선택 카운터, 전체선택/제외, 체크 해제 시 제외사유 카드
            1~5 선택+세부 입력, 유사기사 자동 해제분엔 '중복/기발송' 카드 기본 선택,
            Job1/Job2 상태·"다시 수집"·"승인 및 발송 (N개)" 버튼)

        │ "승인 및 발송" 클릭                  ⏰ 또는 18:00까지 무응답
        ▼                                       │ (자동 발송, 중복발송 방지 유지)
[GAS: approveSelection / runSendFallback] ──────┘
        │ GitHub workflow_dispatch (send.yml)
        ▼
[GitHub Actions: 발송 파이프라인 (Job2)]
  Sheet 읽기(V만) → GPT요약(신규만) → 카테고리 정렬 → 인트로문단 → 차트 4종(yfinance)
  → SMTP 발송
  → 발송이력 기록(+GPT추천여부/확신도/우선순위 — 영구 데이터)
  → 퓨샷 예시 갱신(good/bad, 사용자 제외사유 최우선, 모순 자동 정리, 60일 롤링)
  → 선별품질로그 기록(정확도·7일평균·TOP15일치율·실험설정 — 하루 한 줄 누적)
```

### 1.2 사람이 개입하는 지점

- **모바일 승인 페이지**: 후보 검토, 체크박스 재선택, (선택) 제외사유 카드/세부 입력, 승인 버튼
- **18:00 자동 폴백**: 승인 안 하면 현재 상태 그대로 발송
- 그 외 전부 자동 — 사람이 코드나 Sheet를 직접 만질 일은 설계상 없음

### 1.3 자동 개선 루프 (완전자동화 로드맵)

사람의 매일 선택이 자동으로 개선 데이터가 되는 구조 — 별도 입력 없이 체크/해제만 해도 쌓인다.

| 신호 | 자동 반영 | 용도 |
|---|---|---|
| 제외사유 카드/세부 (선택 입력) | ✅ 다음날 퓨샷 bad 예시 (최우선, 상한 무관 항상 포함) | 선별 프롬프트 즉시 개선 |
| GPT 선정/제외 이유 | ✅ 퓨샷 good/bad 예시 (오늘 후보와 유사한 것 위주) | 〃 |
| 확신도(상/중/하) | 기록만 (발송이력·제외후보) | 확신도별 승인율 분석 → 4단계 판단 |
| 우선순위(Top15) | 기록만 (발송이력) + 웹앱 정렬 | TOP15일치율로 랭킹 품질 추적 |
| 정확도·7일평균·TOP15일치율·실험설정 | 선별품질로그에 매일 누적 | 개선 여부를 숫자로 검증 |

- 유사기사/중복 계열 제외([중복/기발송] 카드, novelty 자동 해제분)는 **퓨샷 학습에서 제외** —
  "내용이 나쁨"이 아니라 "최근에 이미 보냄"이므로 (시트 기록·통계는 유지)
- **가성비 좋은 피드백 팁**: 제외사유는 전부 적을 필요 없이, "GPT가 강하게 밀었는데(확신도 상,
  TOP 순위) 내가 뺀 기사"에만 카드+한 줄이면 가장 값진 학습 데이터가 됨
- 상세 기준과 recall 사각지대 논의: `docs/fewshot_and_personalization_plan.md`

## 2. 설정

### 2.1 GitHub Secrets

Settings → Secrets and variables → Actions → **Repository secrets**
(Environment secrets 아님 — job에 `environment:` 지정이 없어서 안 읽힘)

| Secret | 설명 |
|---|---|
| `GOOGLE_SERVICE_ACCOUNT_JSON` | 서비스 계정 JSON 원문 그대로 (맨 앞 `{` 누락 주의 — 겪은 버그) |
| `NAVER_CLIENT_ID` / `NAVER_CLIENT_SECRET` | 네이버 뉴스 검색 API |
| `OPENAI_API_KEY` | GPT 선별/요약/랭킹/인트로 생성 |
| `SHEET_ID` | 운영용 Sheet ID |
| `EMAIL_RECIPIENTS` | 쉼표 구분 수신자 목록 (테스트 모드는 첫 번째만 사용) |
| `SMTP_HOST/PORT/USER/PASSWORD/SENDER` | 발송용 SMTP (Gmail은 앱 비밀번호, 공백 제거) |
| `APPROVAL_PAGE_URL` | (선택) GAS 웹앱 URL + `?token=...` — 알림 메일 버튼용 |

### 2.2 Google Sheet

- 탭 `API수집결과` — GPT 추천분(최대 50건), 헤더 3행. 컬럼 순서(코드가 고정):
  `키워드/일자/헤드라인/네이버요약/매체명/URL/확신도/우선순위/선정이유/GPT추천/최종선택/본문/GPT요약/사용자제외사유`
- 탭 `API수집결과_TEST` — 테스트 모드 전용 (빈 탭 미리 생성 권장)
- 탭 `키워드` — 수집 키워드 관리 (A열 키워드 / B열 사용여부, `N`이면 해당 키워드 제외).
  **이 탭이 있으면 코드 대신 여기서 키워드를 관리**하고, 없거나 비어있으면 코드 내 목록으로 폴백
- 탭 `제외후보` / `발송이력` / `선별품질로그` / `키워드성과` / `키워드제안` — 코드가 자동 생성·관리
- 탭 `금융시장` — 당일 시세 타일용 / 탭 `차트` — 참고 기록용(지워도 무방)
- 서비스 계정 이메일(`client_email`)을 **편집자**로 공유
- 셀 서식은 유지됨(값만 다시 씀) — 단 컬럼 구조 변경 직후 1회는 서식 위치 재지정 필요

### 2.3 GAS 프로젝트 (`gas/Trigger.gs`)

1. Sheet에 바인딩된 Apps Script에 `gas/Trigger.gs` 통째로 붙여넣기
2. 상단 `GITHUB_OWNER`/`GITHUB_REPO`(= `daily-hr-news-v2.0`) 확인
3. 스크립트 속성: `GITHUB_TOKEN`(repo+workflow 권한 PAT), `APPROVAL_TOKEN`(임의 비밀 문자열)
4. 배포 → 웹 앱: 실행 사용자 **나**, 액세스 **모든 사용자**
5. 배포 URL + `?token=<APPROVAL_TOKEN>`을 모바일 북마크 (홈 화면 추가 가능)
6. 트리거 2개: `runCollectTrigger`(매일 15~16시), `runSendFallback`(매일 18~19시)
7. **코드 수정 후에는 "배포 관리 → 새 버전"으로 재배포해야 반영** (저장만으로는 안 됨)

## 3. 실행·테스트·실험

### 3.1 로컬 실행

```
pip install -r requirements.txt
python src/hra_news_step0.py                  # 1/3 네이버 수집
python src/hra_news_step1.py                  # 2/3 중복제거 + GPT 선별 + 랭킹
python src/hra_news_step2.py                  # 3/3 본문 크롤링 + Sheet 업로드
python src/hra_news_step3_send.py --dry-run   # 발송 미리보기
python src/hra_news_step3_send.py             # 실제 발송
python src/hra_news_step3_send.py --force     # 강제 재발송
```

- 필요: `creds.json`(서비스 계정) + 환경변수 `NAVER_CLIENT_ID`, `NAVER_CLIENT_SECRET`,
  `OPENAI_API_KEY`, `SHEET_ID`, `EMAIL_RECIPIENTS`, `SMTP_*`
- 테스트 모드로 로컬 실행: `TEST_MODE=true KEYWORD_LIMIT=10 SHEET_RAW=API수집결과_TEST`

### 3.2 테스트 모드

키워드 200개+ 전체 수집 없이 전 과정을 몇 분 안에 확인.
**Run workflow 클릭 시 `test_mode` 체크박스만 켜면** 나머지는 전부 자동:

- **수집 테스트**: Actions → Job1 → Run workflow → `test_mode` 체크
  - 키워드 10개만 수집 → `API수집결과_TEST` 탭에 업로드 (운영 무손상)
- **발송 테스트**: Actions → Job2 → Run workflow → `test_mode` 체크
  - 테스트 탭에서 읽어 **첫 번째 수신자에게만 [TEST] 메일**
  - 발송이력/퓨샷/선별품질로그 일절 안 건드림, 중복발송 가드 무시(몇 번이든 재실행 가능)
- 참고: 테스트 모드는 웹앱(승인 페이지) 단계를 건너뜀 — 웹앱은 운영 탭만 읽음

### 3.3 키워드 관리·리뷰

- **일상 관리**: Sheet `키워드` 탭에서 직접 추가/수정, 잠시 끄고 싶으면 B열에 `N`
  → 다음 수집부터 즉시 반영 (코드 수정·배포 불필요)
- **자동 휴면**: 최근 30일간 5일 이상 돌았는데 GPT추천 0건인 키워드는 자동으로 그날 수집에서 제외
  → 매일 수집 로그에 어떤 키워드가 휴면됐는지 표시됨. 다시 쓰고 싶으면 성과 로그를 보고 판단
- **월간 리뷰**: Actions → "키워드 리뷰" → Run workflow
  - 최근 30일 승인 기사 + 키워드 성과를 GPT가 분석 → `키워드제안` 탭에 추가/정리 후보와 근거 기록
  - **자동 반영 안 함** — 검토 후 `키워드` 탭에 직접 옮겨 적기 (수집의 뿌리라 의도적으로 사람 승인)

### 3.4 A/B 실험 방법

선별 설정을 바꾸면 정확도가 실제로 움직이는지 검증하는 내장 장치:

- **손잡이** (Settings → Secrets and variables → Actions → **Variables** 탭, 코드 수정 없이 변경):
  - `SELECTION_GPT_MODEL` — 선별 모델 (기본 `gpt-4o`, 예: `gpt-4o-mini` 비용 실험)
  - `FEWSHOT_EXAMPLES_CAP` — 퓨샷 예시 상한 (기본 `40`, 예: `20`/`60`)
- **검증**: 선별품질로그의 `실험설정` 컬럼에 그날 적용된 설정이 매일 자동 태깅됨
  → 설정 변경 전후 구간의 `정확도(승인/추천)`/`7일평균정확도` 비교
- 한 번에 한 가지만 바꾸고 최소 1주 이상 관찰 권장

## 4. 운영 참고

### 4.1 비용/품질

- 비용의 대부분은 기사 선별(gpt-4o, 하루 200~400건을 60건 배치로) — `SELECTION_GPT_MODEL`로 A/B 가능
- 요약은 승인된 5~15건만 처리라 저렴
- 퓨샷 예시는 good/bad 각 상한(기본 40건)까지만 투입 — 오늘 후보와 유사한 것 위주라 정보 밀도 높음
- 중복제거는 TF-IDF(무료) 1차 + gpt-4o-mini(저비용) 2차

### 4.2 알려진 이슈 / 제약

- **recall 사각지대**: GPT가 애초에 추천 안 한 기사는 `제외후보` 탭에만 남고 웹앱에서 되살릴 수
  없음 → "GPT가 얼마나 놓치는지" 측정 불가. 완전자동화(4단계) 전에 대응 필요
- novelty 검증(유사기사)은 헤드라인 유사도 기반이라 오탐 가능 — 자동 해제되어도 웹앱에서 복구 가능
- 차트는 yfinance 의존 — 개별 티커 실패 시 해당 차트만 생략
- Sheet 컬럼명이 코드 상수와 정확히 일치해야 함 (다르면 `WorksheetNotFound`류 짧은 에러)
- fewshot 자동커밋 스텝 실패는 발송 결과에 영향 없지만(continue-on-error) 로그로만 확인 가능

## 5. 관련 문서

- [CHANGELOG.md](CHANGELOG.md) — 일자별 상세 변경 이력
- `CLAUDE.md` — 설계 배경 + 겪은 버그와 해결책 (재발 방지용, 개발자/AI 관점)
- `docs/fewshot_and_personalization_plan.md` — 퓨샷 라벨링 설계, 지속학습형 추천 기획,
  4단계 자동화 진입 조건

/**
 * Trigger.gs — v2에서 GAS에 남는 유일한 코드.
 *
 * 역할:
 *  1) 매일 15:00 KST 시간기반 트리거 → GitHub의 "collect" 워크플로우를 깨움 (수집 시작)
 *  2) 모바일에서 여는 승인 웹페이지 서빙 (doGet) — 후보 기사 체크박스로 재선택
 *  3) "승인 및 발송" 클릭 → Sheet에 최종선택 반영 + GitHub "send" 워크플로우 호출
 *     매일 18:00 KST까지 사람이 승인하지 않으면, 시간기반 트리거가 동일한 로직을
 *     자동으로 한 번 더 실행 (현재 Sheet 상태 그대로 발송 확정)
 *  4) 승인 페이지에서 "다시 수집하기" 버튼으로 collect.yml을 재실행 가능
 *  5) 승인 페이지에 collect/send 워크플로우의 최근 실행 상태(진행중 스텝/시작·완료 시각) 표시,
 *     페이지를 열어둔 채로 완료되면 팝업 알림
 *
 * 클라이언트 ↔ 서버 통신은 fetch()가 아니라 google.script.run을 쓴다.
 * (HtmlService 웹앱은 script.googleusercontent.com 샌드박스 iframe에서 열리기 때문에,
 *  fetch()로 자기 자신의 exec URL을 호출하면 크로스 오리진으로 취급되어 브라우저가
 *  막아버리는 경우가 많다 — "Failed to fetch". google.script.run은 이 문제가 없는 공식 API.)
 *
 * 사전 준비 (스크립트 속성에 설정 — 프로젝트 설정 > 스크립트 속성):
 *   GITHUB_TOKEN   : repo + workflow 권한이 있는 GitHub Personal Access Token
 *   APPROVAL_TOKEN : 모바일 웹페이지 URL에 붙일 임의의 비밀 토큰 (아무 문자열, 추측 어렵게)
 *
 * 트리거 설정 (Apps Script 좌측 "트리거" 메뉴에서 직접 등록):
 *   runCollectTrigger  : 시간기반, 매일, 15:00~16:00 사이 (근처 시각으로)
 *   runSendFallback    : 시간기반, 매일, 18:00~19:00 사이
 */

const GITHUB_OWNER = 'kiuchanlee';
const GITHUB_REPO = 'daily-hr-news-v2.0';  // 2026-08-13 저장소 이름 변경 (구: daily-hr-news-v2)

const SHEET_RAW = 'API수집결과';
const SHEET_HISTORY = '발송이력';
const RAW_HEADER_ROW = 3;

// 수신자 목록 탭 (A열=이메일, B열=사용여부 'V'면 발송 대상).
// EMAIL_RECIPIENTS는 GitHub Secret이라 웹앱에서 못 바꾸므로, 승인 페이지에서 관리할 수 있게
// 시트로 옮긴 것. Python(step3_send/notify_ready)이 이 탭을 우선 읽고, 없으면 Secret 폴백.
const SHEET_RECIPIENTS = '수신자';

// 사용자가 체크 해제한(=제외한) 기사에 대해 선택적으로 입력하는 사유. Python 쪽
// feedback_archiver.py의 user_reason_col 기본값과 반드시 같은 문자열이어야 한다.
// Sheet에 이 컬럼이 아직 없으면(구버전) 조용히 기능이 비활성화된다 — 헤더 행에
// "사용자제외사유" 열을 추가해야 동작한다.
const USER_EXCLUDE_REASON_COL_ = '사용자제외사유';

// GitHub가 모든 job에 항상 자동으로 붙이는 스텝들 — 사용자에게 보여줄 "현재 단계"에서는 제외
const NOISE_STEP_NAMES_ = ['Set up job', 'Complete job'];

function getScriptProp_(key) {
  const v = PropertiesService.getScriptProperties().getProperty(key);
  if (!v) throw new Error(`스크립트 속성에 ${key}가 없습니다. 프로젝트 설정에서 추가하세요.`);
  return v;
}

function githubApiFetch_(url) {
  const token = getScriptProp_('GITHUB_TOKEN');
  return UrlFetchApp.fetch(url, {
    method: 'get',
    headers: { Authorization: `Bearer ${token}`, Accept: 'application/vnd.github+json' },
    muteHttpExceptions: true,
  });
}

/** GitHub Actions workflow_dispatch 호출 공용 함수. */
function triggerGithubWorkflow_(workflowFileName, inputs) {
  const token = getScriptProp_('GITHUB_TOKEN');
  const url = `https://api.github.com/repos/${GITHUB_OWNER}/${GITHUB_REPO}/actions/workflows/${workflowFileName}/dispatches`;
  const payload = { ref: 'main' };
  if (inputs) payload.inputs = inputs;

  const options = {
    method: 'post',
    contentType: 'application/json',
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: 'application/vnd.github+json',
    },
    payload: JSON.stringify(payload),
    muteHttpExceptions: true,
  };

  const response = UrlFetchApp.fetch(url, options);
  const code = response.getResponseCode();
  if (code >= 200 && code < 300) {
    Logger.log(`✅ ${workflowFileName} 트리거 성공 (HTTP ${code})`);
  } else {
    Logger.log(`❌ ${workflowFileName} 트리거 실패 (HTTP ${code}): ${response.getContentText()}`);
    throw new Error(`GitHub workflow_dispatch 실패: HTTP ${code}`);
  }
}

function formatTimeKst_(iso) {
  if (!iso) return null;
  try {
    return Utilities.formatDate(new Date(iso), Session.getScriptTimeZone(), 'HH:mm');
  } catch (e) {
    return null;
  }
}

/** 실행 중인 run의 현재 스텝(이름 + n/전체)을 Jobs API로 조회. 스텝 단위 진행상황만 알 수 있고
 *  (몇 건째 처리 중인지 같은 세부 %는 GitHub API로 노출되지 않음), 완료/대기 상태면 null. */
function getRunCurrentStep_(runId) {
  const response = githubApiFetch_(
    `https://api.github.com/repos/${GITHUB_OWNER}/${GITHUB_REPO}/actions/runs/${runId}/jobs`
  );
  if (response.getResponseCode() !== 200) return null;
  const data = JSON.parse(response.getContentText());
  const job = (data.jobs || [])[0];
  if (!job || !job.steps) return null;

  const steps = job.steps.filter(s => NOISE_STEP_NAMES_.indexOf(s.name) === -1);
  if (!steps.length) return null;

  let current = steps.find(s => s.status === 'in_progress');
  if (!current) {
    const completed = steps.filter(s => s.status === 'completed');
    current = completed[completed.length - 1];
  }
  if (!current) return null;

  const idx = steps.findIndex(s => s.name === current.name) + 1;
  return { name: current.name, index: idx, total: steps.length };
}

/** workflow_dispatch로 실행된 가장 최근 run의 상태를 조회 (진행중/성공/실패, 시작·완료 시각, 현재 스텝). */
function getLatestRun_(workflowFileName) {
  const response = githubApiFetch_(
    `https://api.github.com/repos/${GITHUB_OWNER}/${GITHUB_REPO}/actions/workflows/${workflowFileName}/runs?per_page=1`
  );
  if (response.getResponseCode() !== 200) {
    return { status: 'unknown', conclusion: null, htmlUrl: null, startedAt: null, completedAt: null, step: null };
  }
  const data = JSON.parse(response.getContentText());
  const run = (data.workflow_runs || [])[0];
  if (!run) {
    return { status: 'none', conclusion: null, htmlUrl: null, startedAt: null, completedAt: null, step: null };
  }

  const result = {
    status: run.status,          // queued | in_progress | completed
    conclusion: run.conclusion,  // success | failure | cancelled | null
    htmlUrl: run.html_url,
    startedAt: formatTimeKst_(run.run_started_at),
    completedAt: run.status === 'completed' ? formatTimeKst_(run.updated_at) : null,
    step: null,
  };
  if (result.status === 'in_progress' || result.status === 'queued') {
    result.step = getRunCurrentStep_(run.id);
  }
  return result;
}

/** 오늘 자동수집 완료 여부 / 수동 실행 횟수를 스크립트 속성에 기록 (날짜 바뀌면 자동 초기화).
 *  GitHub API로는 실행이 자동 트리거인지 수동 클릭인지 구분할 수 없어서, 트리거하는
 *  GAS 쪽에서 직접 집계한다. */
function markCollectRun_(source) {
  const props = PropertiesService.getScriptProperties();
  const todayStr = Utilities.formatDate(new Date(), Session.getScriptTimeZone(), 'yyyy-MM-dd');
  if (props.getProperty('COLLECT_TRACK_DATE') !== todayStr) {
    props.setProperty('COLLECT_TRACK_DATE', todayStr);
    props.setProperty('COLLECT_AUTO_DONE', 'false');
    props.setProperty('COLLECT_MANUAL_COUNT', '0');
  }
  if (source === 'auto') {
    props.setProperty('COLLECT_AUTO_DONE', 'true');
  } else {
    const count = parseInt(props.getProperty('COLLECT_MANUAL_COUNT') || '0', 10) + 1;
    props.setProperty('COLLECT_MANUAL_COUNT', String(count));
  }
}

function getCollectRunSummary_() {
  const props = PropertiesService.getScriptProperties();
  const todayStr = Utilities.formatDate(new Date(), Session.getScriptTimeZone(), 'yyyy-MM-dd');
  if (props.getProperty('COLLECT_TRACK_DATE') !== todayStr) {
    return { autoDone: false, manualCount: 0 };
  }
  return {
    autoDone: props.getProperty('COLLECT_AUTO_DONE') === 'true',
    manualCount: parseInt(props.getProperty('COLLECT_MANUAL_COUNT') || '0', 10),
  };
}

/** 매일 15:00 KST — 시간기반 트리거로 등록해서 쓴다. */
function runCollectTrigger() {
  markCollectRun_('auto');
  triggerGithubWorkflow_('collect.yml', null);
}

/** 오늘 이미 발송이력에 기록이 있는지 확인 (중복발송 방지 — Python 쪽 가드와 동일한 개념). */
function alreadySentToday_() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sheet = ss.getSheetByName(SHEET_HISTORY);
  if (!sheet) return false;
  const todayStr = Utilities.formatDate(new Date(), Session.getScriptTimeZone(), 'yyyy-MM-dd');
  const values = sheet.getDataRange().getValues();
  return values.some(row => row[0] === todayStr);
}

/** 매일 18:00 KST — 사람이 승인 안 했으면 현재 Sheet 상태 그대로 발송 확정. */
function runSendFallback() {
  if (alreadySentToday_()) {
    Logger.log('이미 오늘 발송됨 — 폴백 생략');
    return;
  }
  Logger.log('18:00까지 승인 없음 → 현재 선택 상태로 자동 발송 확정');
  triggerGithubWorkflow_('send.yml', { dry_run: 'false', force: 'false' });
}

// ─────────────────────────────────────────────
// 모바일 승인 웹페이지 (doGet) + google.script.run으로 호출되는 서버 함수들
// ─────────────────────────────────────────────

function checkApprovalToken_(e) {
  const expected = getScriptProp_('APPROVAL_TOKEN');
  const given = e.parameter.token;
  if (given !== expected) {
    throw new Error('접근 권한이 없습니다 (토큰 불일치)');
  }
}

/** Sheet에서 읽은 날짜 셀 값을 'yyyy-MM-dd'로 통일. Sheets가 문자열을 날짜 타입으로 자동 인식해서
 *  getValues()가 JS Date 객체를 돌려주는 경우, 그걸 그대로 문자열로 찍으면
 *  "Mon Aug 10 2026 00:00:00 GMT+0900 ..." 같은 의미없는 값이 되는 문제를 방지. */
const DAY_NAMES_KOR_ = ['', '월', '화', '수', '목', '금', '토', '일'];  // index 1(월)~7(일), ISO 요일

function todayLabelKor_() {
  const tz = Session.getScriptTimeZone();
  const now = new Date();
  const datePart = Utilities.formatDate(now, tz, 'yyyy년 M월 d일');
  const isoDay = parseInt(Utilities.formatDate(now, tz, 'u'), 10);  // 1=월 ... 7=일
  return `${datePart} (${DAY_NAMES_KOR_[isoDay]})`;
}

function formatDateCell_(v) {
  if (v instanceof Date) {
    return Utilities.formatDate(v, Session.getScriptTimeZone(), 'yyyy-MM-dd');
  }
  return String(v || '').slice(0, 10);
}

/** 후보 기사 목록을 읽어온다 (헤더가 3행 → 4행부터 데이터). */
// src/utils/pipeline_config.py의 NEWS_CATEGORIES / categorize_article를 그대로 이식한 것.
// 발송 메일의 기사 정렬 순서(Step3)와 승인 화면의 정렬 순서를 일치시키기 위함
// (2026-10-21) — 저쪽 규칙이 바뀌면 여기도 같이 바꿔야 함.
// 2026-11-19: 순서 삼성 → 금융 → 대기업 → 정부 → 기타, 헤드라인 우선 판별(안 맞으면 선정이유).
const NEWS_CATEGORIES_ = [
  { re: /삼성/, order: 0 },
  { re: /은행|보험|카드사|캐피탈|증권|금융지주|저축은행|핀테크|금융권|금융사|손보|생보|현대해상|메리츠|코리안리|한화생명|교보생명|신한|KB|하나금융|우리금융/, order: 1 },
  { re: /현대차|현대그룹|HD현대|SK|LG|한화|롯데|포스코|GS|신세계|CJ|두산|효성|대기업|재계/, order: 2 },
  { re: /국회|정부|여야|대통령|국무회의|총리|정책|법안|고용노동부|금융위원회|금융감독원|공정거래위원회|국세청|입법/, order: 3 },
];
const NEWS_CATEGORY_FALLBACK_ORDER_ = 4;

function categorizeArticle_(headline, reason) {
  const texts = [String(headline || ''), String(reason || '')];
  for (let t = 0; t < texts.length; t++) {
    for (let i = 0; i < NEWS_CATEGORIES_.length; i++) {
      if (NEWS_CATEGORIES_[i].re.test(texts[t])) return NEWS_CATEGORIES_[i].order;
    }
  }
  return NEWS_CATEGORY_FALLBACK_ORDER_;
}

function readCandidates_() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sheet = ss.getSheetByName(SHEET_RAW);
  const lastRow = sheet.getLastRow();
  if (lastRow <= RAW_HEADER_ROW) return { rows: [] };

  const headers = sheet.getRange(RAW_HEADER_ROW, 1, 1, sheet.getLastColumn()).getValues()[0];
  const values = sheet.getRange(RAW_HEADER_ROW + 1, 1, lastRow - RAW_HEADER_ROW, sheet.getLastColumn()).getValues();

  const col = {
    headline: headers.indexOf('헤드라인'),
    summary: headers.indexOf('네이버요약'),
    source: headers.indexOf('매체명'),
    date: headers.indexOf('일자'),
    url: headers.indexOf('URL'),
    selected: headers.indexOf('최종선택'),
    reason: headers.indexOf('선정이유'),
    userExcludeReason: headers.indexOf(USER_EXCLUDE_REASON_COL_),  // 없는(구버전) Sheet면 -1
    priority: headers.indexOf('우선순위'),  // GPT 2차 랭킹 (없는 구버전 Sheet면 -1)
    body: headers.indexOf('본문'),  // 본문 수집 성공 여부 표시용 (없는 구버전 Sheet면 -1)
    hidden: headers.indexOf('숨김'),  // '추가 수집' 때 체크 해제돼 숨긴 행 (없으면 -1)
  };

  // 2026-11-12: '추가 수집'으로 숨김=Y가 된 행(사람이 체크 해제한 기사)은 화면에 안 보이게 한다.
  // 시트에서 지우지 않는 이유: Job2의 퓨샷 bad 예시·사용자제외 기록 재료라서. sheetRow는
  // 원래 행 번호를 유지해야 하므로 map 다음에 filter한다.
  const rows = values.map((row, i) => ({
    _hidden: col.hidden >= 0 && String(row[col.hidden] || '').trim().toUpperCase() === 'Y',
    sheetRow: RAW_HEADER_ROW + 1 + i,  // approveSelection에서 다시 쓸 때 필요
    headline: row[col.headline],
    summary: row[col.summary],
    source: row[col.source],
    date: formatDateCell_(row[col.date]),
    url: row[col.url],
    selected: String(row[col.selected] || '').trim() === 'V',
    reason: row[col.reason],
    userExcludeReason: col.userExcludeReason >= 0 ? String(row[col.userExcludeReason] || '') : '',
    priority: col.priority >= 0 ? parseInt(String(row[col.priority] || '').trim(), 10) || 0 : 0,  // 0 = 순위 없음
    // 본문 미수집(네이버 수집 실패/누락) 여부 — 2026-10-21: 수집 실패가 늘면서 승인 후에야
    // 본문이 비어있다는 걸 알게 되는 경우가 잦아져, 승인 화면에서 미리 보여주기 위함
    hasBody: col.body >= 0 ? (function (v) { v = String(v || '').trim(); return v !== '' && v.indexOf('❌') !== 0; })(row[col.body]) : true,
  })).filter(r => !r._hidden);

  // 정렬: 선택된(V) 것 먼저. 그 안에서는 발송 메일과 동일한 순서(카테고리: 삼성 →
  // 금융 → 대기업 → 정부 → 기타, 2026-11-19 변경)로 — 승인 화면에서 보고 고른 순서와 실제 메일에
  // 실리는 순서가 달랐던 문제(2026-10-21 사용자 지적) 해결. 미선택 항목은 기존처럼
  // GPT 우선순위로 정렬해 검토 우선순위 힌트를 유지.
  const sorted = rows
    .map((r, i) => ({ r, i, cat: categorizeArticle_(r.headline, r.reason) }))
    .sort((a, b) => {
      if (a.r.selected !== b.r.selected) return a.r.selected ? -1 : 1;
      if (a.r.selected) {
        if (a.cat !== b.cat) return a.cat - b.cat;
        return a.i - b.i;  // 동일 카테고리 내에서는 원래 순서 유지 (발송 메일과 동일한 안정 정렬)
      }
      const pa = a.r.priority || 9999, pb = b.r.priority || 9999;  // 순위 없음은 맨 뒤
      if (pa !== pb) return pa - pb;
      return a.i - b.i;
    })
    .map(({ r }) => r);

  // 정렬된 순서 기준 1~N 순번 부여 (체크박스 값인 sheetRow와는 별개)
  sorted.forEach((r, i) => { r.displayNumber = i + 1; });

  return { rows: sorted };
}

// 최근 3일 유사기사 경고(selection_validator.py가 선정이유 앞에 붙이는 문자열).
// 텍스트 접두어로만 구분되므로, 여기서 감지해서 별도 배지로 눈에 띄게 렌더링한다.
const SIMILAR_WARNING_PREFIX_ = '⚠️ 최근 유사기사 발송됨 — ';

function renderReasonBox_(reason) {
  if (!reason) return '';
  if (reason.indexOf(SIMILAR_WARNING_PREFIX_) === 0) {
    const rest = reason.slice(SIMILAR_WARNING_PREFIX_.length);
    return `<div class="reasonBox">
      <div class="reasonLabel">💡 선정 이유</div>
      <span class="warnBadge">⚠️ 최근 유사기사 발송됨</span>
      ${escapeHtml_(rest)}
    </div>`;
  }
  return `<div class="reasonBox"><div class="reasonLabel">💡 선정 이유</div>${escapeHtml_(reason)}</div>`;
}

// 제외사유 카드 — 선별 프롬프트의 제외 규칙과 1:1 대응하는 5개 범주.
// 선택 시 "[카드명] 세부내용" 형태로 사용자제외사유 컬럼에 저장되어 퓨샷 bad 예시로 학습됨.
// 문구를 바꾸면 프롬프트가 배우는 신호의 일관성이 깨지므로, 바꿀 땐 누적된 데이터와의
// 호환을 고려할 것.
const EXCLUDE_REASON_CARDS_ = ['HR이 핵심 아님', '중복/기발송', '기업 범위 밖', '칼럼·광고·행사성', '기타'];

/** 기존 저장값 "[카드명] 세부"를 {card, detail}로 분해 (카드 없이 쓴 자유 텍스트도 지원). */
function parseExclReason_(saved) {
  const s = String(saved || '');
  for (const card of EXCLUDE_REASON_CARDS_) {
    const prefix = '[' + card + ']';
    if (s.indexOf(prefix) === 0) {
      return { card: card, detail: s.slice(prefix.length).trim() };
    }
  }
  return { card: '', detail: s };
}

/** '수신자' 탭을 읽어 [{email, notify, newsletter}] 배열로 반환. 탭이 없으면 빈 배열.
 *  구버전 2컬럼(이메일/사용여부) 시트는 V인 사람을 양쪽 다 수신으로 간주해 호환한다. */
function readRecipients_() {
  const sheet = SpreadsheetApp.getActiveSpreadsheet().getSheetByName(SHEET_RECIPIENTS);
  if (!sheet) return [];
  const values = sheet.getDataRange().getValues();
  const legacy = values.length > 0 && values[0].length <= 2;   // 구버전 스키마 판별
  const out = [];
  for (let i = 0; i < values.length; i++) {
    const email = String(values[i][0] || '').trim();
    if (!email || email.indexOf('@') < 0) continue;   // 헤더행/빈칸/잘못된 값 제외
    const b = String(values[i][1] || '').trim().toUpperCase() === 'V';
    const c = String(values[i][2] || '').trim().toUpperCase() === 'V';
    out.push({ email: email, notify: legacy ? b : b, newsletter: legacy ? b : c });
  }
  return out;
}

/** google.script.run으로 호출: 수신자 목록 저장.
 *  알림메일/뉴스레터 각각 최소 1명은 체크되어야 저장된다
 *  (알림 0명이면 승인할 사람이 없고, 뉴스레터 0명이면 발송 의미가 없음 — 사용자 선택). */
function saveRecipientsAction(items) {
  try {
    const seen = {};
    const rows = [];
    (items || []).forEach(function (it) {
      const email = String((it && it.email) || '').trim();
      if (!email || email.indexOf('@') < 1 || email.indexOf('.') < 0) return;  // 형식 검증
      if (seen[email.toLowerCase()]) return;                                    // 중복 제거
      seen[email.toLowerCase()] = true;
      rows.push([email, it.notify ? 'V' : '', it.newsletter ? 'V' : '']);
    });

    if (!rows.length) return { ok: false, error: '유효한 이메일이 하나도 없습니다.' };
    const notifyCount = rows.filter(function (r) { return r[1] === 'V'; }).length;
    const newsCount = rows.filter(function (r) { return r[2] === 'V'; }).length;
    if (!notifyCount) return { ok: false, error: '알림메일 수신자를 최소 1명 체크해주세요.' };
    if (!newsCount) return { ok: false, error: '뉴스레터 수신자를 최소 1명 체크해주세요.' };

    const ss = SpreadsheetApp.getActiveSpreadsheet();
    let sheet = ss.getSheetByName(SHEET_RECIPIENTS);
    if (!sheet) sheet = ss.insertSheet(SHEET_RECIPIENTS);
    sheet.clear();
    sheet.getRange(1, 1, 1, 3).setValues([['이메일', '알림메일', '뉴스레터']]);
    sheet.getRange(1, 1, 1, 3).setFontWeight('bold');
    sheet.getRange(2, 1, rows.length, 3).setValues(rows);
    return { ok: true, total: rows.length, notify: notifyCount, newsletter: newsCount };
  } catch (err) {
    return { ok: false, error: String(err) };
  }
}

/** 모바일 승인 페이지 렌더링. */
function doGet(e) {
  checkApprovalToken_(e);
  const { rows } = readCandidates_();
  const todayLabel = todayLabelKor_();
  // 발송 대상일 기본값(2026-11-09 추가): 평소엔 "내일" 날짜로 메일이 나가는 게 맞지만, 작업이
  // 늦어져 당일에 승인/발송하게 되면 이 기본값이 틀어진다 — 그래서 기본은 내일로 채워두되
  // 승인 화면에서 직접 바꿀 수 있게 날짜 입력을 둔다. 이메일 제목/헤더 표시에만 쓰이고
  // 발송이력 등 내부 기록은 영향받지 않음(step3_send.py get_formatted_date_for_tomorrow 참고).
  const tomorrowIso = Utilities.formatDate(
    new Date(Date.now() + 24 * 60 * 60 * 1000), Session.getScriptTimeZone(), 'yyyy-MM-dd'
  );
  const recipients = readRecipients_();
  const recipNotifyCount = recipients.filter(function (r) { return r.notify; }).length;
  const recipNewsCount = recipients.filter(function (r) { return r.newsletter; }).length;
  const recipRowsHtml = recipients.map(function (r) {
    return '<div class="recipRow">'
      + '<input type="checkbox" class="recipNotify"' + (r.notify ? ' checked' : '') + '>'
      + '<input type="checkbox" class="recipNews"' + (r.newsletter ? ' checked' : '') + '>'
      + '<span class="recipEmail">' + escapeHtml_(r.email) + '</span>'
      + '<button type="button" class="recipDel" onclick="removeRecipient(this)">✕</button>'
      + '</div>';
  }).join('');

  const itemsHtml = rows.map(r => {
    const saved = parseExclReason_(r.userExcludeReason);
    // 유사기사 경고가 붙은 미선택 기사는 '중복/기발송' 칩을 기본 선택해둠
    // (사용자가 이미 다른 카드를 저장해둔 경우는 그 선택을 우선)
    const isDupWarned = String(r.reason || '').indexOf(SIMILAR_WARNING_PREFIX_) === 0;
    const activeCard = saved.card || ((!r.selected && isDupWarned) ? '중복/기발송' : '');
    const chipsHtml = EXCLUDE_REASON_CARDS_.map((card, i) =>
      `<button type="button" class="exclChip${activeCard === card ? ' on' : ''}" data-val="${escapeHtml_(card)}">${i + 1}. ${escapeHtml_(card)}</button>`
    ).join('');
    return `
    <label class="card">
      <input type="checkbox" name="sel" value="${r.sheetRow}" ${r.selected ? 'checked' : ''}>
      <div class="card-body">
        <div class="headlineRow">
          <div class="headline">${r.priority ? `<span class="prioBadge">TOP ${r.priority}</span> ` : ''}${(r.selected && !r.hasBody) ? `<span class="warnBadge">⚠️ 본문 미수집</span> ` : ''}${r.displayNumber}. ${escapeHtml_(r.headline)}</div>
          <div class="meta">
            <div class="metaSource">${escapeHtml_(r.source)}</div>
            <div class="metaDate">${escapeHtml_(r.date)}</div>
          </div>
        </div>
        ${r.summary ? `<div class="preview">${escapeHtml_(r.summary)}</div>` : ''}
        ${renderReasonBox_(r.reason)}
        <div class="exclReasonWrap" style="display:${r.selected ? 'none' : 'block'}">
          <div class="exclChips" data-row="${r.sheetRow}">${chipsHtml}</div>
          <textarea class="exclReasonInput" data-row="${r.sheetRow}"
            placeholder="세부 사유 (선택 입력 — 다음 추천 개선에 반영됩니다)">${escapeHtml_(saved.detail)}</textarea>
        </div>
        <a href="${escapeHtml_(r.url)}" target="_blank" class="link">기사 보기 →</a>
      </div>
    </label>
  `;
  }).join('');

  const html = `
    <!DOCTYPE html>
    <html>
    <head>
      <!-- meta 태그를 여기에 쓰면 GAS가 전부 무시한다("Meta tags included directly in an
           Apps Script HTML file are ignored" — HtmlOutput 공식 문서). 이 HTML은 샌드박스
           iframe 안에 들어가고 브라우저가 실제로 렌더링하는 건 바깥 래퍼 페이지라,
           여기 쓴 viewport는 바깥에 적용되지 않아 모바일에서 데스크톱 폭(약 980px)으로
           렌더 → 전체가 축소되어 핀치 확대가 필요해진다.
           → 반드시 아래 return 문의 addMetaTag()로 붙일 것. (허용 태그는 viewport,
             apple-mobile-web-app-capable, mobile-web-app-capable, google-site-verification
             네 개뿐. apple-mobile-web-app-title / -status-bar-style은 허용 목록 밖이라
             GAS에서는 설정 불가 — 홈 화면 이름은 setTitle() 값이 쓰인다.) -->
      <title>HR 뉴스 승인</title>
      <style>
        * { box-sizing: border-box; }
        /* html/body에 overflow-x:hidden을 걸면 CSS 스펙상 overflow-y가 auto로 강제 변환되어
           body가 별도 스크롤 컨테이너가 되어버리고, 그 안에서 position:sticky가 뷰포트가 아닌
           애매한 컨테이너 기준으로 동작해 모바일 Safari에서 깨지는 경우가 많다 (선택카운터바가
           스크롤해도 고정이 안 되던 원인). 가로 스크롤 방지는 아래 각 텍스트 요소의
           word-break/overflow-wrap으로 충분히 처리되므로 여기서는 지정하지 않는다. */
        html, body { margin:0; width:100%; max-width:100%; }
        body { font-family: -apple-system, 'Malgun Gothic', sans-serif; padding:16px; background:#F5F7FA;
               font-size:16px; }
        h1 { font-size:21px; color:#0A1F44; margin-bottom:4px; }
        .titleRow { display:flex; justify-content:space-between; align-items:flex-start; gap:8px; }
        .recipBtn { border:1px solid #2F5597; background:#fff; color:#2F5597; font-size:12px;
                    font-weight:bold; padding:6px 10px; border-radius:6px; white-space:nowrap;
                    flex-shrink:0; margin-top:2px; }
        .recipPanel { background:#fff; border:1px solid #DCE1EC; border-radius:8px;
                      padding:12px 14px; margin:8px 0 14px; }
        .recipTitle { font-size:14px; font-weight:bold; color:#0A1F44; margin-bottom:8px; }
        .recipHint { font-size:12px; font-weight:normal; color:#9AA3B5; }
        .recipLegend { display:flex; flex-direction:column; gap:2px; font-size:12px; color:#9AA3B5;
                       margin-bottom:8px; }
        .recipLegendItem b { color:#2F5597; }
        /* 헤더 라벨("알림"/"발송")이 체크박스 폭(20px)에 안 맞아 세로로 깨지던 것 방지:
           nowrap + 체크박스와 같은 28px 폭으로 통일해 열이 정확히 정렬되게 함 */
        .recipHead { display:flex; align-items:center; gap:8px; font-size:10.5px; color:#9AA3B5;
                     font-weight:bold; border-bottom:1px solid #ECEFF5; padding-bottom:4px; }
        .recipHead span { width:28px; flex-shrink:0; text-align:center; white-space:nowrap; }
        .recipHead .recipHeadEmail { width:auto; flex:1; text-align:left; }
        .recipRow { display:flex; align-items:center; gap:8px; padding:5px 0; font-size:14px; }
        .recipRow input[type=checkbox] { width:28px; height:20px; flex-shrink:0; }
        .recipEmail { flex:1; min-width:0; word-break:break-all; color:#0A1F44; }
        .recipDel { border:none; background:none; color:#B3261E; font-size:15px; padding:0 4px; flex-shrink:0; }
        .recipAdd { display:flex; gap:6px; margin-top:8px; }
        .recipAdd input { flex:1; min-width:0; font-size:14px; padding:7px 9px;
                          border:1px solid #C7CEDB; border-radius:6px; }
        .recipSave { width:100%; margin-top:10px; padding:10px; font-size:14px; font-weight:bold;
                     color:#fff; background:#2F5597; border:none; border-radius:6px; }
        .recipSave:disabled { opacity:0.5; }
        .recipStatus { font-size:13px; color:#4B5768; text-align:center; margin-top:6px; word-break:break-word; }
        .statusBox { background:#fff; border:1px solid #DCE1EC; border-radius:8px; padding:12px 14px;
                     margin-bottom:14px; font-size:15px; color:#4B5768; }
        .statusRow { display:flex; justify-content:space-between; align-items:center; padding:4px 0; gap:8px; }
        .statusSub { font-size:13px; color:#9AA3B5; padding:0 0 6px; word-break:break-word; }
        .badge { display:inline-block; padding:3px 10px; border-radius:10px; font-size:13px; font-weight:bold;
                 white-space:nowrap; }
        .badge-progress { background:#FFF4D6; color:#8A6D00; }
        .badge-success { background:#E3F5E6; color:#1E7B34; }
        .badge-failure { background:#FBEAE9; color:#B3261E; }
        .badge-unknown { background:#EEF1F8; color:#7488A6; }
        .statusRight { display:flex; align-items:center; gap:6px; flex-shrink:0; }
        .inlineBtn { border:1px solid #2F5597; background:#fff; color:#2F5597; font-size:12px; font-weight:bold;
                     padding:5px 9px; border-radius:6px; white-space:nowrap; }
        .inlineBtn:disabled { opacity:0.5; }
        .inlineBtnPrimary { background:#2F5597; color:#fff; }
        .dateInput { border:1px solid #C7CEDB; border-radius:6px; padding:5px 8px; font-size:13px;
                     color:#0A1F44; font-family:inherit; }
        .card { display:flex; gap:10px; align-items:flex-start; background:#fff; border:1px solid #DCE1EC;
                border-radius:8px; padding:14px; margin-bottom:10px; max-width:100%; }
        .card input { margin-top:4px; width:22px; height:22px; flex-shrink:0; }
        .card-body { min-width:0; flex:1; }
        .headlineRow { display:flex; justify-content:space-between; align-items:flex-start; gap:10px; }
        .headline { font-weight:bold; font-size:18px; color:#0A1F44; word-break:break-word;
                    overflow-wrap:break-word; flex:1; min-width:0; }
        .meta { flex-shrink:0; text-align:right; white-space:nowrap; }
        .metaSource { font-size:13px; font-weight:bold; color:#4B5768; }
        .metaDate { font-size:12px; color:#9AA3B5; margin-top:2px; }
        .preview { font-size:13.5px; color:#9AA3B5; margin-top:6px; line-height:1.5;
                   word-break:break-word; overflow-wrap:break-word;
                   display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden; }
        .reasonBox { background:#EAF1FE; border-radius:6px; padding:8px 10px; margin-top:8px;
                     font-size:13.5px; color:#2F5597; word-break:break-word; overflow-wrap:break-word; }
        .reasonLabel { font-weight:bold; font-size:12px; margin-bottom:2px; }
        .warnBadge { display:inline-block; background:#FBEAE9; color:#B3261E; font-weight:bold;
                     font-size:12.5px; padding:3px 9px; border-radius:10px; margin:0 6px 4px 0; }
        .prioBadge { display:inline-block; background:#2F5597; color:#fff; font-weight:bold;
                     font-size:11.5px; padding:2px 7px; border-radius:8px; vertical-align:2px; }
        .selectBar { position:sticky; top:0; z-index:10; background:#F5F7FA; display:flex;
                     justify-content:space-between; align-items:center; gap:8px; padding:10px 2px;
                     margin-bottom:10px; border-bottom:1px solid #DCE1EC; font-size:14.5px;
                     font-weight:bold; color:#0A1F44; }
        .selectBarBtns { display:flex; gap:6px; flex-shrink:0; }
        .exclReasonWrap { margin-top:8px; }
        .exclChips { display:flex; flex-wrap:wrap; gap:5px; margin-bottom:6px; }
        .exclChip { border:1px solid #C7CEDB; background:#fff; color:#4B5768; font-size:12px;
                    padding:4px 10px; border-radius:12px; white-space:nowrap; }
        .exclChip.on { background:#B3261E; border-color:#B3261E; color:#fff; font-weight:bold; }
        .exclReasonInput { width:100%; min-height:36px; resize:vertical; font-size:13.5px;
                            font-family:inherit; padding:7px 9px; border:1px dashed #C7CEDB;
                            border-radius:6px; color:#4B5768; background:#FBFBFD; }
        .exclReasonInput:focus { outline:none; border-color:#2F5597; border-style:solid; }
        .link { font-size:14px; color:#2F5597; text-decoration:none; word-break:break-all;
                display:block; margin-top:8px; }
        #submitBtn { position:sticky; bottom:12px; width:100%; padding:18px; font-size:18px; font-weight:bold;
                     color:#fff; background:#2F5597; border:none; border-radius:8px; margin-top:12px; }
        #status { text-align:center; margin-top:10px; font-size:15px; color:#4B5768; word-break:break-word; }
      </style>
    </head>
    <body>
      <div class="titleRow">
        <h1>오늘의 HR 뉴스 후보 (${rows.length}건)</h1>
        <button type="button" id="recipBtn" class="recipBtn" onclick="toggleRecipients()">✉️ 알림 ${recipNotifyCount} / 발송 ${recipNewsCount}</button>
      </div>

      <div class="recipPanel" id="recipPanel" style="display:none;">
        <div class="recipTitle">수신자 관리</div>
        <div class="recipLegend">
          <span class="recipLegendItem"><b>알림</b> 후보 준비완료 안내 (승인 담당자)</span>
          <span class="recipLegendItem"><b>발송</b> 최종 뉴스레터 (구독자)</span>
        </div>
        <div class="recipHead"><span>알림</span><span>발송</span><span class="recipHeadEmail">이메일</span></div>
        <div id="recipList">${recipRowsHtml}</div>
        <div class="recipAdd">
          <input type="email" id="recipInput" placeholder="추가할 이메일 입력" autocapitalize="off" autocorrect="off">
          <button type="button" class="inlineBtn" onclick="addRecipient()">추가</button>
        </div>
        <button type="button" id="recipSaveBtn" class="recipSave" onclick="saveRecipients()">수신자 저장</button>
        <div id="recipStatus" class="recipStatus"></div>
      </div>

      <p style="font-size:15px;color:#9AA3B5; margin:0 0 6px;">${todayLabel}</p>
      <p style="font-size:15px;color:#7488A6; margin-top:0;">체크된 항목이 이메일로 발송됩니다. 필요시 체크박스를 수정하세요.</p>

      <div class="statusBox" id="statusBox">
        <div class="statusRow">
          <span>Job1 (수집)</span>
          <span class="statusRight">
            <span id="collectBadge" class="badge badge-unknown">확인 중...</span>
            <button id="rerunBtn" class="inlineBtn" onclick="rerunCollect()">🔄 다시 수집</button>
            <button id="appendBtn" class="inlineBtn" onclick="appendCollect()">➕ 추가 수집</button>
          </span>
        </div>
        <div class="statusSub" id="collectSub"></div>
        <div class="statusSub" id="collectSummary"></div>
        <div class="statusRow">
          <span>Job2 (발송)</span>
          <span class="statusRight">
            <span id="sendBadge" class="badge badge-unknown">확인 중...</span>
            <button id="approveBtnTop" class="inlineBtn inlineBtnPrimary" onclick="submitApproval()">승인 및 발송</button>
          </span>
        </div>
        <div class="statusSub" id="sendSub"></div>
        <div class="statusRow">
          <span>발송 대상일</span>
          <span class="statusRight">
            <input type="date" id="targetDateInput" class="dateInput" value="${tomorrowIso}">
          </span>
        </div>
        <div class="statusSub">보통은 그대로 두세요(다음날 날짜). 작업이 늦어져 당일에 승인·발송할 때만 바꾸세요.</div>
      </div>

      <div class="selectBar" id="selectBar">
        <span id="selectCount">선택 0 / 전체 ${rows.length}</span>
        <span class="selectBarBtns">
          <button type="button" class="inlineBtn" onclick="selectAll(true)">전체선택</button>
          <button type="button" class="inlineBtn" onclick="selectAll(false)">전체제외</button>
        </span>
      </div>

      <form id="approveForm">
        ${itemsHtml}
        <button type="button" id="submitBtn" onclick="submitApproval()">승인 및 발송</button>
      </form>
      <div id="status"></div>
      <script>
        let lastCollectStatus = null;
        let lastSendStatus = null;

        // ── 수신자 관리 ──
        // (이 스크립트는 GAS 템플릿 리터럴 안에 들어가므로 백틱을 쓰면 안 됨 — 문자열 이어붙이기만 사용)
        function toggleRecipients() {
          const p = document.getElementById('recipPanel');
          p.style.display = (p.style.display === 'none') ? 'block' : 'none';
        }
        function removeRecipient(btn) {
          btn.closest('.recipRow').remove();
        }
        function addRecipient() {
          const input = document.getElementById('recipInput');
          const email = input.value.trim();
          if (!email || email.indexOf('@') < 1 || email.indexOf('.') < 0) {
            document.getElementById('recipStatus').innerText = '올바른 이메일 형식이 아닙니다.';
            return;
          }
          const exists = Array.from(document.querySelectorAll('.recipEmail'))
            .some(function (el) { return el.innerText.trim().toLowerCase() === email.toLowerCase(); });
          if (exists) {
            document.getElementById('recipStatus').innerText = '이미 목록에 있는 이메일입니다.';
            return;
          }
          const row = document.createElement('div');
          row.className = 'recipRow';
          // 새로 추가한 사람은 기본적으로 뉴스레터만 수신 (알림은 승인 담당자용이라 명시적으로 켜게)
          row.innerHTML = '<input type="checkbox" class="recipNotify">'
            + '<input type="checkbox" class="recipNews" checked>'
            + '<span class="recipEmail"></span>'
            + '<button type="button" class="recipDel" onclick="removeRecipient(this)">✕</button>';
          row.querySelector('.recipEmail').innerText = email;   // innerText로 넣어 HTML 주입 방지
          document.getElementById('recipList').appendChild(row);
          input.value = '';
          document.getElementById('recipStatus').innerText = '추가됨 — "수신자 저장"을 눌러야 반영됩니다.';
        }
        function saveRecipients() {
          const items = Array.from(document.querySelectorAll('.recipRow')).map(function (row) {
            return {
              email: row.querySelector('.recipEmail').innerText.trim(),
              notify: row.querySelector('.recipNotify').checked,
              newsletter: row.querySelector('.recipNews').checked
            };
          });
          if (!items.some(function (it) { return it.notify; })) {
            document.getElementById('recipStatus').innerText = '❌ 알림메일 수신자를 최소 1명 체크해주세요.';
            return;
          }
          if (!items.some(function (it) { return it.newsletter; })) {
            document.getElementById('recipStatus').innerText = '❌ 뉴스레터 수신자를 최소 1명 체크해주세요.';
            return;
          }
          const btn = document.getElementById('recipSaveBtn');
          btn.disabled = true;
          document.getElementById('recipStatus').innerText = '저장 중...';
          google.script.run
            .withSuccessHandler(function (res) {
              btn.disabled = false;
              if (res.ok) {
                document.getElementById('recipStatus').innerText =
                  '✅ 저장 완료 — 전체 ' + res.total + '명 (알림 ' + res.notify
                  + '명 / 뉴스레터 ' + res.newsletter + '명)';
                document.getElementById('recipBtn').innerText =
                  '✉️ 알림 ' + res.notify + ' / 발송 ' + res.newsletter;
              } else {
                document.getElementById('recipStatus').innerText = '❌ ' + res.error;
              }
            })
            .withFailureHandler(function (err) {
              btn.disabled = false;
              document.getElementById('recipStatus').innerText = '❌ 오류: ' + err.message;
            })
            .saveRecipientsAction(items);
        }

        function updateSelectCount() {
          const total = document.querySelectorAll('input[name=sel]').length;
          const checked = document.querySelectorAll('input[name=sel]:checked').length;
          document.getElementById('selectCount').innerText = '선택 ' + checked + ' / 전체 ' + total;
          const label = '승인 및 발송 (' + checked + '개)';
          document.getElementById('submitBtn').innerText = label;
          document.getElementById('approveBtnTop').innerText = label;
        }
        function selectAll(checked) {
          document.querySelectorAll('input[name=sel]').forEach(function(cb) {
            cb.checked = checked;
            toggleExclReason(cb);
          });
          updateSelectCount();
        }
        // 체크 해제된(=제외된) 기사에서만 제외사유 입력란을 보여준다.
        function toggleExclReason(cb) {
          const wrap = cb.closest('.card').querySelector('.exclReasonWrap');
          if (wrap) wrap.style.display = cb.checked ? 'none' : 'block';
        }
        document.querySelectorAll('input[name=sel]').forEach(function(cb) {
          cb.addEventListener('change', function() { toggleExclReason(cb); updateSelectCount(); });
        });
        updateSelectCount();

        // 제외사유 카드: 같은 그룹 안에서 하나만 선택 (다시 누르면 해제)
        document.querySelectorAll('.exclChip').forEach(function(chip) {
          chip.addEventListener('click', function() {
            const wasOn = chip.classList.contains('on');
            chip.closest('.exclChips').querySelectorAll('.exclChip').forEach(function(c) { c.classList.remove('on'); });
            if (!wasOn) chip.classList.add('on');
          });
        });

        // 현재 체크 해제된 항목 중 사유가 있는 것만 {sheetRow: "[카드] 세부"} 형태로 수집.
        // 카드만 선택해도, 세부만 적어도, 둘 다여도 저장됨.
        function collectExclusionReasons() {
          const reasons = {};
          document.querySelectorAll('.exclReasonWrap').forEach(function(wrap) {
            const card = wrap.closest('.card');
            const cb = card.querySelector('input[name=sel]');
            if (cb.checked) return;
            const chip = wrap.querySelector('.exclChip.on');
            const text = wrap.querySelector('.exclReasonInput').value.trim();
            let reason = '';
            if (chip && text) reason = '[' + chip.dataset.val + '] ' + text;
            else if (chip) reason = '[' + chip.dataset.val + ']';
            else if (text) reason = text;
            if (reason) reasons[wrap.querySelector('.exclReasonInput').dataset.row] = reason;
          });
          return reasons;
        }

        function badgeClass(status, conclusion) {
          if (status === 'in_progress' || status === 'queued') return 'badge-progress';
          if (status === 'completed' && conclusion === 'success') return 'badge-success';
          if (status === 'completed' && conclusion === 'failure') return 'badge-failure';
          return 'badge-unknown';
        }
        function badgeText(status, conclusion) {
          if (status === 'in_progress') return '진행중';
          if (status === 'queued') return '대기중';
          if (status === 'completed' && conclusion === 'success') return '완료 ✅';
          if (status === 'completed' && conclusion === 'failure') return '실패 ❌';
          if (status === 'none') return '실행 기록 없음';
          return '확인 불가';
        }
        function subText(run) {
          const parts = [];
          if (run.step) parts.push('현재 단계: ' + run.step.name + ' (' + run.step.index + '/' + run.step.total + ')');
          if (run.startedAt) parts.push('시작 ' + run.startedAt);
          if (run.completedAt) parts.push('완료 ' + run.completedAt);
          return parts.join(' · ');
        }
        function isRunning(status) { return status === 'in_progress' || status === 'queued'; }

        function refreshStatus() {
          google.script.run
            .withSuccessHandler(function(res) {
              if (!res || !res.ok) return;
              const c = res.collect, s = res.send;
              const cb = document.getElementById('collectBadge');
              const sb = document.getElementById('sendBadge');
              cb.className = 'badge ' + badgeClass(c.status, c.conclusion);
              cb.innerText = badgeText(c.status, c.conclusion);
              sb.className = 'badge ' + badgeClass(s.status, s.conclusion);
              sb.innerText = badgeText(s.status, s.conclusion);
              document.getElementById('collectSub').innerText = subText(c);
              document.getElementById('sendSub').innerText = subText(s);
              if (res.collectSummary) {
                const cs = res.collectSummary;
                document.getElementById('collectSummary').innerText =
                  '오늘 자동수집: ' + (cs.autoDone ? '완료' : '아직 안 됨') + ' · 수동 실행: ' + cs.manualCount + '회';
              }

              // 페이지를 열어둔 채로 완료 전환을 감지하면 팝업 (브라우저 알림이 아니라 이 탭이 열려있을 때만 동작)
              if (lastCollectStatus && isRunning(lastCollectStatus) && c.status === 'completed') {
                alert(c.conclusion === 'success' ? '✅ 기사 수집이 완료되었습니다.' : '❌ 기사 수집이 실패했습니다.');
              }
              if (lastSendStatus && isRunning(lastSendStatus) && s.status === 'completed') {
                alert(s.conclusion === 'success' ? '✅ 발송이 완료되었습니다.' : '❌ 발송이 실패했습니다.');
              }
              lastCollectStatus = c.status;
              lastSendStatus = s.status;

              if (isRunning(c.status) || isRunning(s.status)) setTimeout(refreshStatus, 15000);
            })
            .withFailureHandler(function() {})
            .getStatusAction();
        }
        refreshStatus();

        // 방금 트리거한 워크플로우가 GitHub API에 "실행 중"으로 등록되기까지 몇 초 걸리는 경우가 있어서,
        // 트리거 직후엔 몇 초 간격으로 여러 번 재조회해서 이전 실행의 낡은 상태가 안 남게 한다.
        function pollAfterTrigger() {
          [4000, 9000, 15000, 25000].forEach(ms => setTimeout(refreshStatus, ms));
        }

        function rerunCollect() {
          if (!confirm('수집 파이프라인을 다시 실행할까요? (몇 분 정도 걸립니다)')) return;
          document.getElementById('rerunBtn').disabled = true;
          google.script.run
            .withSuccessHandler(function(res) {
              document.getElementById('rerunBtn').disabled = false;
              alert(res.ok ? '수집을 다시 시작했습니다. 잠시 후 상태가 갱신됩니다.' : ('실패: ' + res.error));
              if (res.ok) pollAfterTrigger();
            })
            .withFailureHandler(function(err) {
              document.getElementById('rerunBtn').disabled = false;
              alert('오류: ' + err.message);
            })
            .rerunCollectAction();
        }

        // 추가 수집 (2026-11-12): 지금 체크된 기사는 유지, 체크 안 된 기사는 숨기고 새 후보로 채움.
        // ⚠️ 이 스크립트는 바깥 템플릿 리터럴 안에 있으므로 백틱을 쓰지 말 것 (CLAUDE.md 버그 2).
        function appendCollect() {
          const selected = Array.from(document.querySelectorAll('input[name=sel]:checked')).map(i => i.value);
          const total = document.querySelectorAll('input[name=sel]').length;
          const msg = '체크한 ' + selected.length + '건은 그대로 두고, 체크 안 한 ' + (total - selected.length) +
            '건은 목록에서 빼고 새 기사로 채울까요? (수집을 다시 돌리므로 약 10분 걸립니다. 그동안 승인하지 마세요.)';
          if (!confirm(msg)) return;
          const exclusionReasons = collectExclusionReasons();
          document.getElementById('appendBtn').disabled = true;
          google.script.run
            .withSuccessHandler(function(res) {
              document.getElementById('appendBtn').disabled = false;
              alert(res.ok ? '추가 수집을 시작했습니다. 완료 알림 메일이 오면 이 페이지를 새로고침하세요.' : ('실패: ' + res.error));
              if (res.ok) pollAfterTrigger();
            })
            .withFailureHandler(function(err) {
              document.getElementById('appendBtn').disabled = false;
              alert('오류: ' + err.message);
            })
            .appendCollectAction(selected, exclusionReasons);
        }

        function setApproveButtonsDisabled(disabled) {
          document.getElementById('submitBtn').disabled = disabled;
          document.getElementById('approveBtnTop').disabled = disabled;
        }

        function submitApproval() {
          setApproveButtonsDisabled(true);
          document.getElementById('status').innerText = '처리 중입니다...';
          const selected = Array.from(document.querySelectorAll('input[name=sel]:checked')).map(i => i.value);
          const exclusionReasons = collectExclusionReasons();
          const targetDate = document.getElementById('targetDateInput').value;
          google.script.run
            .withSuccessHandler(function(res) {
              setApproveButtonsDisabled(false);
              document.getElementById('status').innerText = res.ok
                ? '✅ 승인 완료! 잠시 후 이메일이 발송됩니다. (오늘 이미 발송했다면 스킵될 수 있어요)'
                : ('❌ 실패: ' + res.error);
              if (res.ok) {
                alert('승인이 완료되었습니다. 잠시 후 이메일이 발송됩니다.');
                pollAfterTrigger();
              }
            })
            .withFailureHandler(function(err) {
              setApproveButtonsDisabled(false);
              document.getElementById('status').innerText = '❌ 오류: ' + err.message;
            })
            .approveSelection(selected, exclusionReasons, targetDate);
        }
      </script>
    </body>
    </html>
  `;
  // meta 태그는 HTML 안이 아니라 여기서 붙여야 실제로 적용된다 (위 head의 주석 참고).
  // maximum-scale은 의도적으로 넣지 않음 — 확대가 필요 없어지는 게 정상 상태이고,
  // 필요할 때 확대할 여지는 남겨두는 편이 접근성상 낫다 (iOS는 무시하기도 함).
  return HtmlService.createHtmlOutput(html)
    .setTitle('HR 뉴스 승인')
    .addMetaTag('viewport', 'width=device-width, initial-scale=1')
    .addMetaTag('apple-mobile-web-app-capable', 'yes')
    .addMetaTag('mobile-web-app-capable', 'yes');
}

/** google.script.run으로 호출: 최신 Job1/Job2 상태 조회. */
function getStatusAction() {
  try {
    return {
      ok: true,
      collect: getLatestRun_('collect.yml'),
      send: getLatestRun_('send.yml'),
      collectSummary: getCollectRunSummary_(),
    };
  } catch (err) {
    return { ok: false, error: String(err) };
  }
}

/** google.script.run으로 호출: collect.yml 재실행 (사람이 직접 누른 것이므로 "수동"으로 집계). */
function rerunCollectAction() {
  try {
    markCollectRun_('manual');
    triggerGithubWorkflow_('collect.yml', null);
    return { ok: true };
  } catch (err) {
    return { ok: false, error: String(err) };
  }
}

/** google.script.run으로 호출 (2026-11-12): 현재 체크 상태를 시트에 저장한 뒤 collect.yml을
 *  추가 수집 모드(append_mode)로 실행. Python step1/step2가 최종선택=V 행은 유지하고, 나머지는
 *  숨김=Y로 돌린 뒤 새 후보로 채운다. */
function appendCollectAction(selectedRows, exclusionReasons) {
  try {
    saveSelection_(selectedRows, exclusionReasons);
    markCollectRun_('manual');
    triggerGithubWorkflow_('collect.yml', { append_mode: 'true' });
    return { ok: true };
  } catch (err) {
    return { ok: false, error: String(err) };
  }
}

/** 웹앱 체크 상태(최종선택 V/빈칸)와 선택적 제외사유를 시트에 기록 — 승인·추가수집 공용.
 *  exclusionReasons: {sheetRow: "사유텍스트"} — 체크 해제한 항목 중 사용자가 선택적으로
 *  입력한 제외 사유. "사용자제외사유" 컬럼이 없는 구버전 Sheet에서는 조용히 건너뛴다. */
function saveSelection_(selectedRows, exclusionReasons) {
    const rowsSet = new Set((selectedRows || []).map(Number));
    exclusionReasons = exclusionReasons || {};

    const ss = SpreadsheetApp.getActiveSpreadsheet();
    const sheet = ss.getSheetByName(SHEET_RAW);
    const headers = sheet.getRange(RAW_HEADER_ROW, 1, 1, sheet.getLastColumn()).getValues()[0];
    const selectedCol = headers.indexOf('최종선택') + 1;
    const userExcludeReasonCol = headers.indexOf(USER_EXCLUDE_REASON_COL_) + 1;  // 0이면 컬럼 없음
    const lastRow = sheet.getLastRow();

    for (let row = RAW_HEADER_ROW + 1; row <= lastRow; row++) {
      sheet.getRange(row, selectedCol).setValue(rowsSet.has(row) ? 'V' : '');
      if (userExcludeReasonCol > 0) {
        const reason = exclusionReasons[row];
        if (reason) sheet.getRange(row, userExcludeReasonCol).setValue(reason);
      }
    }
    if (userExcludeReasonCol === 0 && Object.keys(exclusionReasons).length > 0) {
      Logger.log(`⚠️ '${USER_EXCLUDE_REASON_COL_}' 컬럼이 Sheet에 없어 제외사유 ${Object.keys(exclusionReasons).length}건을 저장하지 못했습니다. 헤더에 열을 추가하세요.`);
    }
}

/** google.script.run으로 호출: 체크된 행을 Sheet에 반영하고 send.yml 트리거. */
function approveSelection(selectedRows, exclusionReasons, targetDate) {
  try {
    saveSelection_(selectedRows, exclusionReasons);

    // "승인 및 발송"은 사람이 직접 누르는 명시적 행동이므로, 오늘 이미 발송했더라도
    // 항상 강제로 재발송한다 (force: true). 자동 18:00 폴백(runSendFallback)은
    // 중복발송 방지를 그대로 유지한다.
    const sendInputs = { dry_run: 'false', force: 'true' };
    // targetDate(2026-11-09 추가): 승인 화면의 "발송 대상일" 입력값 — 이메일 제목/헤더
    // 표시에만 쓰인다(step3_send.py --target-date). 비어있으면 Python 쪽 기본값(내일)을 그대로 씀.
    if (targetDate) sendInputs.target_date = targetDate;
    triggerGithubWorkflow_('send.yml', sendInputs);
    return { ok: true };
  } catch (err) {
    return { ok: false, error: String(err) };
  }
}

function escapeHtml_(s) {
  return String(s || '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

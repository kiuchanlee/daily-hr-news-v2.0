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
 *  5) 승인 페이지에 collect/send 워크플로우의 최근 실행 상태(진행중/성공/실패) 표시
 *
 * 클라이언트 ↔ 서버 통신은 fetch()가 아니라 google.script.run을 쓴다.
 * (HtmlService 웹앱은 script.googleusercontent.com 샌드박스 iframe에서 열리기 때문에,
 *  fetch()로 자기 자신의 exec URL을 호출하면 크로스 오리진으로 취급되어 브라우저가
 *  막아버리는 경우가 많다 — "Failed to fetch". google.script.run은 iframe 내부에서
 *  동작하도록 설계된 공식 API라 이 문제가 없다.)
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
const GITHUB_REPO = 'daily-hr-news-v2';

const SHEET_RAW = '네이버API(첨부파일용)';
const SHEET_HISTORY = '발송이력';
const RAW_HEADER_ROW = 3;

function getScriptProp_(key) {
  const v = PropertiesService.getScriptProperties().getProperty(key);
  if (!v) throw new Error(`스크립트 속성에 ${key}가 없습니다. 프로젝트 설정에서 추가하세요.`);
  return v;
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

/** workflow_dispatch로 실행된 가장 최근 run의 상태를 조회 (진행중/성공/실패 등). */
function getLatestRun_(workflowFileName) {
  const token = getScriptProp_('GITHUB_TOKEN');
  const url = `https://api.github.com/repos/${GITHUB_OWNER}/${GITHUB_REPO}/actions/workflows/${workflowFileName}/runs?per_page=1`;
  const options = {
    method: 'get',
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: 'application/vnd.github+json',
    },
    muteHttpExceptions: true,
  };
  const response = UrlFetchApp.fetch(url, options);
  if (response.getResponseCode() !== 200) {
    return { status: 'unknown', conclusion: null, htmlUrl: null, updatedAt: null };
  }
  const data = JSON.parse(response.getContentText());
  const run = (data.workflow_runs || [])[0];
  if (!run) return { status: 'none', conclusion: null, htmlUrl: null, updatedAt: null };
  return {
    status: run.status,          // queued | in_progress | completed
    conclusion: run.conclusion,  // success | failure | cancelled | null
    htmlUrl: run.html_url,
    updatedAt: run.updated_at,
  };
}

/** 매일 15:00 KST — 시간기반 트리거로 등록해서 쓴다. */
function runCollectTrigger() {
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

/** 후보 기사 목록을 읽어온다 (헤더가 3행 → 4행부터 데이터). */
function readCandidates_() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sheet = ss.getSheetByName(SHEET_RAW);
  const lastRow = sheet.getLastRow();
  if (lastRow <= RAW_HEADER_ROW) return { rows: [] };

  const headers = sheet.getRange(RAW_HEADER_ROW, 1, 1, sheet.getLastColumn()).getValues()[0];
  const values = sheet.getRange(RAW_HEADER_ROW + 1, 1, lastRow - RAW_HEADER_ROW, sheet.getLastColumn()).getValues();

  const col = {
    headline: headers.indexOf('헤드라인'),
    summary: headers.indexOf('요약'),
    source: headers.indexOf('매체명'),
    date: headers.indexOf('일자'),
    url: headers.indexOf('URL'),
    selected: headers.indexOf('최종선택'),
    reason: headers.indexOf('선정이유'),
  };

  const rows = values.map((row, i) => ({
    sheetRow: RAW_HEADER_ROW + 1 + i,  // approveSelection에서 다시 쓸 때 필요
    headline: row[col.headline],
    summary: row[col.summary],
    source: row[col.source],
    date: row[col.date],
    url: row[col.url],
    selected: String(row[col.selected] || '').trim() === 'V',
    reason: row[col.reason],
  }));

  return { rows };
}

/** 모바일 승인 페이지 렌더링. */
function doGet(e) {
  checkApprovalToken_(e);
  const { rows } = readCandidates_();

  const itemsHtml = rows.map(r => `
    <label class="card">
      <input type="checkbox" name="sel" value="${r.sheetRow}" ${r.selected ? 'checked' : ''}>
      <div class="card-body">
        <div class="headline">${escapeHtml_(r.headline)}</div>
        <div class="meta">${escapeHtml_(r.source)} · ${escapeHtml_(r.date)}</div>
        <div class="reason">${escapeHtml_(r.reason || '')}</div>
        <a href="${escapeHtml_(r.url)}" target="_blank" class="link">기사 보기 →</a>
      </div>
    </label>
  `).join('');

  const html = `
    <!DOCTYPE html>
    <html>
    <head>
      <meta name="viewport" content="width=device-width, initial-scale=1">
      <title>HR 뉴스 승인</title>
      <style>
        body { font-family: -apple-system, 'Malgun Gothic', sans-serif; margin:0; padding:16px; background:#F5F7FA; }
        h1 { font-size:18px; color:#0A1F44; margin-bottom:4px; }
        .statusBox { background:#fff; border:1px solid #DCE1EC; border-radius:8px; padding:10px 12px;
                     margin-bottom:14px; font-size:12.5px; color:#4B5768; }
        .statusRow { display:flex; justify-content:space-between; align-items:center; padding:3px 0; }
        .badge { display:inline-block; padding:2px 8px; border-radius:10px; font-size:11px; font-weight:bold; }
        .badge-progress { background:#FFF4D6; color:#8A6D00; }
        .badge-success { background:#E3F5E6; color:#1E7B34; }
        .badge-failure { background:#FBEAE9; color:#B3261E; }
        .badge-unknown { background:#EEF1F8; color:#7488A6; }
        #rerunBtn { border:1px solid #2F5597; background:#fff; color:#2F5597; font-size:12px; font-weight:bold;
                    padding:5px 10px; border-radius:6px; }
        .card { display:flex; gap:10px; align-items:flex-start; background:#fff; border:1px solid #DCE1EC;
                border-radius:8px; padding:12px; margin-bottom:10px; }
        .card input { margin-top:4px; width:20px; height:20px; }
        .headline { font-weight:bold; font-size:15px; color:#0A1F44; }
        .meta { font-size:12px; color:#7488A6; margin-top:2px; }
        .reason { font-size:12px; color:#4B5768; margin-top:6px; }
        .link { font-size:12px; color:#2F5597; text-decoration:none; }
        #submitBtn { position:sticky; bottom:12px; width:100%; padding:16px; font-size:16px; font-weight:bold;
                     color:#fff; background:#2F5597; border:none; border-radius:8px; margin-top:12px; }
        #status { text-align:center; margin-top:10px; font-size:13px; color:#4B5768; }
      </style>
    </head>
    <body>
      <h1>오늘의 HR 뉴스 후보 (${rows.length}건)</h1>
      <p style="font-size:13px;color:#7488A6; margin-top:0;">체크된 항목이 이메일로 발송됩니다. 필요시 체크박스를 수정하세요.</p>

      <div class="statusBox" id="statusBox">
        <div class="statusRow"><span>Job1 (수집)</span><span id="collectBadge" class="badge badge-unknown">확인 중...</span></div>
        <div class="statusRow"><span>Job2 (발송)</span><span id="sendBadge" class="badge badge-unknown">확인 중...</span></div>
        <div class="statusRow" style="justify-content:flex-end; margin-top:6px;">
          <button id="rerunBtn" onclick="rerunCollect()">🔄 다시 수집하기</button>
        </div>
      </div>

      <form id="approveForm">
        ${itemsHtml}
        <button type="button" id="submitBtn" onclick="submitApproval()">승인 및 발송</button>
      </form>
      <div id="status"></div>
      <script>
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
              const anyRunning = c.status === 'in_progress' || c.status === 'queued'
                               || s.status === 'in_progress' || s.status === 'queued';
              if (anyRunning) setTimeout(refreshStatus, 15000);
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

        function submitApproval() {
          document.getElementById('submitBtn').disabled = true;
          document.getElementById('status').innerText = '처리 중입니다...';
          const selected = Array.from(document.querySelectorAll('input[name=sel]:checked')).map(i => i.value);
          google.script.run
            .withSuccessHandler(function(res) {
              document.getElementById('submitBtn').disabled = false;
              document.getElementById('status').innerText = res.ok
                ? '✅ 승인 완료! 잠시 후 이메일이 발송됩니다. (오늘 이미 발송했다면 스킵될 수 있어요)'
                : ('❌ 실패: ' + res.error);
              if (res.ok) pollAfterTrigger();
            })
            .withFailureHandler(function(err) {
              document.getElementById('submitBtn').disabled = false;
              document.getElementById('status').innerText = '❌ 오류: ' + err.message;
            })
            .approveSelection(selected);
        }
      </script>
    </body>
    </html>
  `;
  return HtmlService.createHtmlOutput(html).setTitle('HR 뉴스 승인');
}

/** google.script.run으로 호출: 최신 Job1/Job2 상태 조회. */
function getStatusAction() {
  try {
    return { ok: true, collect: getLatestRun_('collect.yml'), send: getLatestRun_('send.yml') };
  } catch (err) {
    return { ok: false, error: String(err) };
  }
}

/** google.script.run으로 호출: collect.yml 재실행. */
function rerunCollectAction() {
  try {
    triggerGithubWorkflow_('collect.yml', null);
    return { ok: true };
  } catch (err) {
    return { ok: false, error: String(err) };
  }
}

/** google.script.run으로 호출: 체크된 행을 Sheet에 반영하고 send.yml 트리거. */
function approveSelection(selectedRows) {
  try {
    const rowsSet = new Set((selectedRows || []).map(Number));

    const ss = SpreadsheetApp.getActiveSpreadsheet();
    const sheet = ss.getSheetByName(SHEET_RAW);
    const headers = sheet.getRange(RAW_HEADER_ROW, 1, 1, sheet.getLastColumn()).getValues()[0];
    const selectedCol = headers.indexOf('최종선택') + 1;
    const lastRow = sheet.getLastRow();

    for (let row = RAW_HEADER_ROW + 1; row <= lastRow; row++) {
      sheet.getRange(row, selectedCol).setValue(rowsSet.has(row) ? 'V' : '');
    }

    // "승인 및 발송"은 사람이 직접 누르는 명시적 행동이므로, 오늘 이미 발송했더라도
    // 항상 강제로 재발송한다 (force: true). 자동 18:00 폴백(runSendFallback)은
    // 중복발송 방지를 그대로 유지한다.
    triggerGithubWorkflow_('send.yml', { dry_run: 'false', force: 'true' });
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

/**
 * Trigger.gs — v2에서 GAS에 남는 유일한 코드.
 *
 * 역할 3가지:
 *  1) 매일 15:00 KST 시간기반 트리거 → GitHub의 "collect" 워크플로우를 깨움 (수집 시작)
 *  2) 모바일에서 여는 승인 웹페이지 서빙 (doGet) — 후보 기사 체크박스로 재선택
 *  3) "승인 및 발송" 제출(doPost) → Sheet에 최종선택 반영 + GitHub "send" 워크플로우 호출
 *     매일 18:00 KST까지 사람이 승인하지 않으면, 시간기반 트리거가 동일한 로직을
 *     자동으로 한 번 더 실행 (현재 Sheet 상태 그대로 발송 확정)
 *
 * 사전 준비 (스크립트 속성에 설정 — 프로�트 설정 > 스크립트 속성):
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
// 모바일 승인 웹페이지 (doGet / doPost)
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
  if (lastRow <= RAW_HEADER_ROW) return { headers: [], rows: [] };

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
    sheetRow: RAW_HEADER_ROW + 1 + i,  // doPost에서 다시 쓸 때 필요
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
  const token = e.parameter.token;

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
        h1 { font-size:18px; color:#0A1F44; }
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
      <p style="font-size:13px;color:#7488A6;">체크된 항목이 이메일로 발송됩니다. 필요시 체크박스를 수정하세요.</p>
      <form id="approveForm">
        ${itemsHtml}
        <button type="button" id="submitBtn" onclick="submitApproval()">승인 및 발송</button>
      </form>
      <div id="status"></div>
      <script>
        function submitApproval() {
          document.getElementById('submitBtn').disabled = true;
          document.getElementById('status').innerText = '처리 중입니다...';
          const selected = Array.from(document.querySelectorAll('input[name=sel]:checked')).map(i => i.value);
          fetch(window.location.pathname + '?token=${token}', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({ selectedRows: selected })
          }).then(r => r.json()).then(res => {
            document.getElementById('status').innerText = res.ok
              ? '✅ 승인 완료! 잠시 후 이메일이 발송됩니다.'
              : ('❌ 실패: ' + res.error);
          }).catch(err => {
            document.getElementById('status').innerText = '❌ 오류: ' + err;
          });
        }
      </script>
    </body>
    </html>
  `;
  return HtmlService.createHtmlOutput(html).setTitle('HR 뉴스 승인');
}

/** 모바일 페이지에서 "승인 및 발송" 제출 처리. */
function doPost(e) {
  try {
    checkApprovalToken_(e);
    const body = JSON.parse(e.postData.contents);
    const selectedRows = new Set((body.selectedRows || []).map(Number));

    const ss = SpreadsheetApp.getActiveSpreadsheet();
    const sheet = ss.getSheetByName(SHEET_RAW);
    const headers = sheet.getRange(RAW_HEADER_ROW, 1, 1, sheet.getLastColumn()).getValues()[0];
    const selectedCol = headers.indexOf('최종선택') + 1;
    const lastRow = sheet.getLastRow();

    for (let row = RAW_HEADER_ROW + 1; row <= lastRow; row++) {
      sheet.getRange(row, selectedCol).setValue(selectedRows.has(row) ? 'V' : '');
    }

    if (alreadySentToday_()) {
      return jsonOutput_({ ok: false, error: '오늘 이미 발송했습니다. (재발송은 GitHub Actions에서 force 옵션으로)' });
    }

    triggerGithubWorkflow_('send.yml', { dry_run: 'false', force: 'false' });
    return jsonOutput_({ ok: true });
  } catch (err) {
    return jsonOutput_({ ok: false, error: String(err) });
  }
}

function jsonOutput_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

function escapeHtml_(s) {
  return String(s || '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

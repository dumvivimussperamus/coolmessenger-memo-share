/**
 * 쪽지함: 드라이브에 저장된 쪽지를 핸드폰에서 읽는 웹앱 (Google Apps Script)
 *
 * - 드라이브를 읽기만 합니다. 파일을 만들거나 고치거나 지우지 않습니다.
 * - "나만" 열 수 있게 배포하세요. 쪽지에는 개인정보가 있을 수 있습니다.
 * - 함께 넣을 파일: index.html, appsscript.json
 */

// PC 프로그램 "메모 일정함"이 드라이브에 만든 폴더 이름과 같아야 합니다.
const FOLDER_NAME = '업무 알림';

const FOLDER_MIME = 'application/vnd.google-apps.folder';
const DOC_MIME = 'application/vnd.google-apps.document';
const PAGE_SIZE = 50;
const MONTHS_AT_ONCE = 24; // 달별 폴더가 많으면 최근 달부터 이만큼씩 나눠 찾습니다.

function doGet() {
  return HtmlService.createHtmlOutputFromFile('index')
    .setTitle('쪽지함')
    .addMetaTag('viewport', 'width=device-width, initial-scale=1');
}

/** 처음 한 번 편집기에서 실행해 권한을 허용하고 폴더가 보이는지 확인합니다. */
function checkConnection() {
  const months = monthFolders_();
  const count = months.length ? listNotes({ kind: 'all' }).notes.length : 0;
  console.log(months.length
    ? `연결되었습니다. 달별 폴더 ${months.length}개, 최근 쪽지 ${count}건이 보입니다.`
    : `"${FOLDER_NAME}" 폴더는 찾았고, 아직 저장된 쪽지가 없습니다.`);
}

/**
 * 쪽지 목록. 화면에서 부릅니다.
 * request: { kind: 'all' | 'in' | 'out' | 'file', query: 찾을 말, month: '2025-03' 또는 '', page: 다음 쪽 표시 }
 */
function listNotes(request) {
  const { kind = 'all', query = '', month = '', page = '' } = request || {};
  const all = monthFolders_();
  const months = month ? all.filter((folder) => folder.name === month) : all;
  const names = all.map((folder) => folder.name);

  // page는 "몇 번째 묶음|드라이브의 다음 쪽 표시"입니다. 빈 묶음은 건너뜁니다.
  const mark = String(page).match(/^(\d+)\|([\s\S]*)$/);
  let part = mark ? Number(mark[1]) : 0;
  let token = mark ? mark[2] : '';
  while (part * MONTHS_AT_ONCE < months.length) {
    const ids = months.slice(part * MONTHS_AT_ONCE, (part + 1) * MONTHS_AT_ONCE).map((folder) => folder.id);
    const found = findNotes_(ids, kind, String(query).trim().slice(0, 100), token);
    token = found.next;
    if (!token) part += 1;
    const next = token || part * MONTHS_AT_ONCE < months.length ? `${part}|${token}` : '';
    if (found.notes.length || !next) return { notes: found.notes, next, months: names };
  }
  return { notes: [], next: '', months: names };
}

function findNotes_(months, kind, word, page) {
  const q = [
    `(${months.map((id) => `'${id}' in parents`).join(' or ')})`,
    `mimeType = '${DOC_MIME}'`,
    'trashed = false',
  ];
  if (kind === 'in') q.push("name contains '받음'");
  if (kind === 'out') q.push("name contains '보냄'");
  if (kind === 'file') q.push("fullText contains '첨부파일'");
  if (word) q.push(`fullText contains '${quote_(word)}'`);

  const options = {
    q: q.join(' and '),
    pageSize: PAGE_SIZE,
    fields: 'nextPageToken, files(id, name, description, webViewLink)',
  };
  // 드라이브는 내용으로 찾을 때 순서를 정할 수 없습니다. 그때는 화면에서 날짜순으로 놓습니다.
  if (!word && kind !== 'file') options.orderBy = 'name desc';
  if (page) options.pageToken = page;

  const found = Drive.Files.list(options);
  return {
    notes: (found.files || []).map((file) => ({
      id: file.id, name: file.name, info: file.description || '', url: file.webViewLink || '',
    })),
    next: found.nextPageToken || '',
  };
}

/** 쪽지 한 건의 전문. 쪽지 폴더 밖의 문서는 열지 않습니다. */
function readNote(id) {
  if (!/^[\w-]{10,}$/.test(String(id))) throw new Error('BAD_ID');
  const file = Drive.Files.get(id, { fields: 'mimeType, parents, trashed' });
  const months = monthFolders_();
  if (file.trashed || file.mimeType !== DOC_MIME || !(file.parents || []).some((parent) => months.some((folder) => folder.id === parent))) {
    throw new Error('NOT_A_NOTE');
  }
  const response = UrlFetchApp.fetch(
    `https://www.googleapis.com/drive/v3/files/${id}/export?mimeType=text%2Fplain`,
    { headers: { Authorization: `Bearer ${ScriptApp.getOAuthToken()}` }, muteHttpExceptions: true });
  if (response.getResponseCode() !== 200) throw new Error(`EXPORT_${response.getResponseCode()}`);
  return response.getContentText('UTF-8');
}

/** "업무 알림 / 쪽지 / 2027-01" 같은 달별 폴더 [{ id, name }]. 최근 달부터 놓습니다. */
function monthFolders_() {
  const cache = CacheService.getUserCache();
  const key = `months2-${FOLDER_NAME}`;
  const saved = cache.get(key);
  if (saved) return JSON.parse(saved);

  const roots = folders_(`name = '${quote_(FOLDER_NAME)}' and 'me' in owners`);
  if (!roots.length) throw new Error('NO_FOLDER');
  const months = [];
  roots.forEach((root) => {
    folders_(`name = '쪽지' and '${root.id}' in parents`).forEach((notes) => {
      months.push(...folders_(`'${notes.id}' in parents`));
    });
  });
  const found = months.filter((folder) => /^\d{4}-\d{2}$/.test(folder.name))
    .sort((a, b) => b.name.localeCompare(a.name)).map((folder) => ({ id: folder.id, name: folder.name }));
  if (found.length) cache.put(key, JSON.stringify(found), 600);
  return found;
}

function folders_(condition) {
  return Drive.Files.list({
    q: `mimeType = '${FOLDER_MIME}' and trashed = false and ${condition}`,
    pageSize: 200,
    fields: 'files(id, name)',
  }).files || [];
}

function quote_(text) {
  return String(text).replace(/\\/g, '\\\\').replace(/'/g, "\\'");
}

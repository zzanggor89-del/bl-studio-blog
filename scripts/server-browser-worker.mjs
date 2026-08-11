import {chromium} from 'playwright';
import {createHash} from 'node:crypto';
import {existsSync} from 'node:fs';
import {mkdir, readFile, rename, writeFile} from 'node:fs/promises';
import {basename, dirname, isAbsolute, join} from 'node:path';
import {fileURLToPath} from 'node:url';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const DATA = join(ROOT, 'data');
const COMMANDS_FILE = join(DATA, 'server-browser-commands.json');
const ROLE = String(process.env.BLOGFLOW_BROWSER_ROLE || 'legacy').trim().toLowerCase();
const ROLE_DEFINITIONS = {
  'naver-editor': {platform: 'naver', kind: 'editor'},
  'tistory-editor': {platform: 'tistory', kind: 'editor'},
  'naver-engage': {platform: 'naver', kind: 'engage'},
  'tistory-engage': {platform: 'tistory', kind: 'engage'},
};
const ROLE_DEFINITION = ROLE_DEFINITIONS[ROLE] || null;
const ROLE_PLATFORM = ROLE_DEFINITION?.platform || '';
const ROLE_KIND = ROLE_DEFINITION?.kind || 'legacy';
const STATE_FILE = process.env.BLOGFLOW_STATE_FILE
  || (ROLE_DEFINITION ? join(DATA, `server-browser-state-${ROLE}.json`) : join(DATA, 'server-browser-state.json'));
const TRANSFER_FILE = ROLE_DEFINITION && ROLE_KIND === 'editor'
  ? join(DATA, `editor-transfer-${ROLE}.json`)
  : join(DATA, 'editor-transfer.json');
const CONFIG_FILE = join(DATA, 'config.json');
const PROFILE_ROOT = join(DATA, 'server-browser-profiles');
const FORENSIC_ROOT = join(DATA, 'editor-forensics');
const ENGAGE_SCRIPTS_FILE = join(ROOT, 'engage_scripts.py');
const DISPLAY = process.env.DISPLAY || ':99';
const API_ROOT = `http://127.0.0.1:${process.env.BLOGFLOW_PORT || '8777'}`;
const contexts = new Map();
let engageScripts = null;
let state = {
  browserRole: ROLE,
  heartbeatAt: '',
  display: DISPLAY,
  activePlatform: '',
  processedIds: [],
  platforms: {
    naver: {state: 'idle', loggedIn: false, message: '대기 중'},
    tistory: {state: 'idle', loggedIn: false, message: '대기 중'},
  },
  engagement: {
    naver: {state: 'idle', message: '대기 중'},
    tistory: {state: 'idle', message: '대기 중'},
  },
  lastCommand: {},
};

const now = () => new Date().toISOString();
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function withTimeout(promise, timeoutMs, message) {
  let timer;
  try {
    return await Promise.race([
      promise,
      new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error(message)), timeoutMs);
      }),
    ]);
  } finally {
    clearTimeout(timer);
  }
}

async function readJson(path, fallback) {
  try {
    return JSON.parse(await readFile(path, 'utf8'));
  } catch {
    return fallback;
  }
}

async function writeJson(path, value) {
  await mkdir(dirname(path), {recursive: true});
  const temporary = `${path}.${process.pid}.${Date.now()}.${Math.random().toString(16).slice(2)}.tmp`;
  await writeFile(temporary, `${JSON.stringify(value, null, 2)}\n`, 'utf8');
  await rename(temporary, path);
}

async function saveState() {
  state.heartbeatAt = now();
  await writeJson(STATE_FILE, state);
}

function setPlatformState(platform, changes) {
  state.activePlatform = platform;
  state.platforms[platform] = {
    ...(state.platforms[platform] || {}),
    ...changes,
    updatedAt: now(),
  };
}

function normalizeBlogHost(value) {
  return String(value || '')
    .trim()
    .replace(/^https?:\/\//i, '')
    .replace(/\/.*$/, '')
    .replace(/\.+$/, '');
}

async function platformDefinition(platform) {
  const config = await readJson(CONFIG_FILE, {});
  if (platform === 'tistory') {
    let host = normalizeBlogHost(config?.tistory?.blogUrl || config?.tistory?.blogName);
    if (host && !host.endsWith('.tistory.com')) host = `${host}.tistory.com`;
    return {
      profileKey: `tistory-${hashIdentity('tistory', host || 'default')}${ROLE_DEFINITION ? `-${ROLE}` : ''}`,
      url: host ? `https://${host}/manage/newpost` : 'https://www.tistory.com/',
      resetUrl: host ? `https://${host}/manage` : 'https://www.tistory.com/',
    };
  }
  const raw = String(config?.account?.blogId || config?.account?.blogUrl || '').trim();
  const blogId = raw
    .replace(/^https?:\/\/(?:m\.)?blog\.naver\.com\//i, '')
    .split('/')[0]
    .replace(/[^a-zA-Z0-9_-]/g, '');
  return {
    profileKey: `naver-${hashIdentity('naver', String(config?.account?.loginId || blogId || 'default'))}${ROLE_DEFINITION ? `-${ROLE}` : ''}`,
    url: blogId
      ? `https://blog.naver.com/PostWriteForm.naver?blogId=${encodeURIComponent(blogId)}`
      : 'https://blog.naver.com/PostWriteForm.naver',
    resetUrl: blogId ? `https://blog.naver.com/${encodeURIComponent(blogId)}` : 'https://blog.naver.com/',
  };
}

function hashIdentity(platform, value) {
  return createHash('sha256').update(`${platform}:${String(value).toLowerCase()}`, 'utf8').digest('hex').slice(0, 12);
}

function livePage(page) {
  return page && !page.isClosed() ? page : null;
}

async function ensurePage(platform) {
  const definition = await platformDefinition(platform);
  const current = contexts.get(platform);
  if (current && current.profileKey === definition.profileKey) {
    try {
      const pages = current.context.pages();
      const page = livePage(current.editorPage)
        || pages.find((item) => !item.isClosed() && item !== current.engagePage)
        || await current.context.newPage();
      current.editorPage = page;
      return {page, definition};
    } catch (error) {
      console.warn(`[server-browser] ${platform}: stale browser context detected, relaunching (${error.message})`);
      contexts.delete(platform);
      await current.context.close().catch(() => {});
    }
  }
  if (current && contexts.get(platform) === current) {
    await current.context.close().catch(() => {});
    contexts.delete(platform);
  }
  const profile = join(PROFILE_ROOT, definition.profileKey);
  await mkdir(profile, {recursive: true, mode: 0o700});
  const context = await chromium.launchPersistentContext(profile, {
    headless: false,
    viewport: null,
    locale: 'ko-KR',
    timezoneId: 'Asia/Seoul',
    acceptDownloads: true,
    args: [
      '--no-sandbox',
      '--disable-dev-shm-usage',
      '--disable-gpu',
      '--disable-blink-features=AutomationControlled',
      '--start-maximized',
      '--window-size=1440,900',
      `--class=blogflow-${ROLE_DEFINITION ? ROLE : platform}`,
    ],
  });
  context.setDefaultTimeout(15_000);
  context.setDefaultNavigationTimeout(45_000);
  context.on('page', (openedPage) => openedPage.on('dialog', (dialog) => (
    dialog.type() === 'beforeunload' ? dialog.accept() : dialog.dismiss()
  ).catch(() => {})));
  context.on('close', () => {
    if (contexts.get(platform)?.context === context) {
      contexts.delete(platform);
      setPlatformState(platform, {
        state: 'idle',
        loggedIn: false,
        message: '브라우저가 종료되어 다음 요청에서 자동으로 다시 시작합니다.',
      });
      saveState().catch((error) => {
        console.error('[server-browser] failed to save closed browser state:', error.message);
      });
    }
  });
  const page = context.pages()[0] || await context.newPage();
  page.on('dialog', (dialog) => (
    dialog.type() === 'beforeunload' ? dialog.accept() : dialog.dismiss()
  ).catch(() => {}));
  contexts.set(platform, {context, profileKey: definition.profileKey, editorPage: page, engagePage: null});
  return {page, definition};
}

async function ensureEngagePage(platform = 'naver') {
  await ensurePage(platform);
  const entry = contexts.get(platform);
  if (!entry) throw new Error(`${platform === 'tistory' ? '티스토리' : '네이버'} 브라우저 세션을 시작하지 못했습니다.`);
  if (livePage(entry.engagePage)) return {page: entry.engagePage, context: entry.context};
  entry.engagePage = await entry.context.newPage();
  return {page: entry.engagePage, context: entry.context};
}

async function waitForStableDocument(page, timeout = 15_000) {
  await page.waitForLoadState('domcontentloaded', {timeout}).catch(() => {});
  await page.locator('body').waitFor({state: 'visible', timeout}).catch(() => {});
  await page.waitForFunction(
    () => document.readyState === 'complete' || document.readyState === 'interactive',
    null,
    {timeout},
  ).catch(() => {});
  await sleep(500 + Math.floor(Math.random() * 450));
}

function extractEngageScript(source, name) {
  const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const match = source.match(new RegExp(`${escaped}\\s*=\\s*r?"""([\\s\\S]*?)"""`));
  if (!match) throw new Error(`${name} 스크립트를 읽지 못했습니다.`);
  return match[1].trim();
}

async function loadEngageScripts() {
  if (engageScripts) return engageScripts;
  const source = await readFile(ENGAGE_SCRIPTS_FILE, 'utf8');
  engageScripts = {
    post: extractEngageScript(source, 'ENGAGE_POST_JS'),
    buddy: extractEngageScript(source, 'ENGAGE_BUDDY_JS'),
    collect: extractEngageScript(source, 'ENGAGE_COLLECT_JS'),
  };
  return engageScripts;
}

async function apiPost(path, payload = {}, timeoutMs = 10_000) {
  const response = await fetch(`${API_ROOT}${path}`, {
    method: 'POST',
    headers: {'content-type': 'application/json'},
    body: JSON.stringify(payload),
    signal: AbortSignal.timeout(timeoutMs),
  });
  if (!response.ok) throw new Error(`${path} 요청 실패 (${response.status})`);
  return response.json();
}

async function evaluateEngageScript(page, source, unit) {
  return page.evaluate(
    async ({scriptSource, payload}) => {
      window.ENGAGE_UNIT = payload;
      try {
        return await (0, eval)(scriptSource);
      } finally {
        delete window.ENGAGE_UNIT;
      }
    },
    {scriptSource: source, payload: unit},
  );
}

function postOutcome(unit, result) {
  const data = result && typeof result === 'object' ? result : {};
  const results = {};
  if (data.like && typeof data.like === 'object') results.like = data.like;
  if (data.comment && typeof data.comment === 'object') results.comment = data.comment;
  const requested = [];
  if (unit.doLike) requested.push(['공감', data.like]);
  if (unit.doComment) requested.push(['댓글', data.comment]);
  let ok = requested.length > 0;
  let skipped = requested.length > 0;
  let reason = '';
  for (const [label, item] of requested) {
    if (!item || typeof item !== 'object') {
      ok = false;
      skipped = false;
      reason ||= `${label} 결과를 받지 못했습니다.`;
    } else if (item.ok && !item.skipped) {
      skipped = false;
    } else if (item.skipped) {
      reason ||= String(item.reason || '');
    } else {
      ok = false;
      skipped = false;
      reason ||= String(item.reason || `${label} 실패`);
    }
  }
  if (!Object.keys(data).length) {
    ok = false;
    skipped = false;
    reason ||= '페이지 스크립트 응답이 없습니다.';
  }
  return {ok, skipped, reason, results};
}

function classifyBuddyResponse(text) {
  const body = String(text || '').replace(/\s+/g, ' ').trim();
  if (/더\s*이상\s*이웃을\s*추가할\s*수\s*없습니다/i.test(body)) {
    return {
      ok: true,
      skipped: true,
      dailyLimitReached: true,
      reason: '더 이상 이웃을 추가할 수 없습니다. 네이버 1일 신청 한도에 도달했습니다.',
    };
  }
  if (/이웃수\s*5000명?\s*초과|5000명?\s*초과.*서로이웃/i.test(body)) {
    return {ok: true, skipped: true, reason: '이웃 5000명 초과로 서로이웃을 맺을 수 없습니다.'};
  }
  if (/현재\s*서로이웃입니다/i.test(body)) {
    return {ok: true, skipped: true, reason: '이미 서로이웃입니다.'};
  }
  if (/신청\s*진행중|서이웃\s*신청\s*진행중/i.test(body)) {
    return {ok: true, reason: '서로이웃 신청이 진행 중인 것을 확인했습니다.'};
  }
  if (/서로이웃\s*신청을\s*받지\s*않는/i.test(body)) {
    return {ok: true, skipped: true, reason: '서로이웃 신청을 받지 않는 이웃입니다.'};
  }
  if (/신청(?:이|을)?\s*(?:완료|보냈|되었습니다)|서로이웃\s*신청\s*완료/i.test(body)) {
    return {ok: true, reason: '서로이웃 신청 완료를 확인했습니다.'};
  }
  return null;
}

async function verifyBuddySubmission(context, blogId) {
  const url = `https://blog.naver.com/BuddyAdd.naver?blogId=${encodeURIComponent(blogId)}&trackingCode=profile_buddy_button`;
  try {
    const response = await context.request.post(url, {
      headers: {
        accept: 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        origin: 'https://blog.naver.com',
        referer: `https://blog.naver.com/${encodeURIComponent(blogId)}`,
      },
      timeout: 15_000,
    });
    const text = await response.text();
    if (!response.ok()) {
      return {ok: false, reason: `서로이웃 제출 확인 요청 실패 (HTTP ${response.status()})`};
    }
    return classifyBuddyResponse(text) || {
      ok: false,
      reason: '서로이웃 신청을 제출했지만 네이버에서 완료 상태를 확인하지 못했습니다.',
      submittedUnconfirmed: true,
    };
  } catch (error) {
    return {
      ok: false,
      reason: `서로이웃 제출 후 상태 확인 실패: ${error.message || String(error)}`,
      submittedUnconfirmed: true,
    };
  }
}

async function executePostUnit(page, unit, scripts) {
  if (!unit.url) return {ok: false, reason: '대상 글 주소가 없습니다.'};
  const platform = String(unit.platform || 'naver') === 'tistory' ? 'tistory' : 'naver';
  await page.goto(String(unit.url), {waitUntil: 'domcontentloaded', timeout: 60_000});
  await waitForStableDocument(page);
  if (isLoginPage(platform, page.url())) {
    return {ok: false, reason: `${platform === 'tistory' ? '티스토리' : '네이버'} 로그인이 필요합니다.`, loginRequired: true};
  }
  if (platform === 'tistory') return executeTistoryPostUnit(page, unit);
  const payload = {
    doLike: Boolean(unit.doLike),
    doComment: Boolean(unit.doComment),
    commentText: String(unit.commentText || ''),
    myBlogId: String(unit.myBlogId || ''),
    skipExisting: Boolean(unit.skipExisting),
  };
  return postOutcome(unit, await evaluateEngageScript(page, scripts.post, payload));
}

async function firstVisibleLocator(page, selectors) {
  for (const selector of selectors) {
    const nodes = page.locator(selector);
    const count = Math.min(await nodes.count().catch(() => 0), 8);
    for (let index = 0; index < count; index += 1) {
      const node = nodes.nth(index);
      if (await node.isVisible().catch(() => false)) return node;
    }
  }
  return null;
}

async function waitForVisibleLocator(page, selectors, timeoutMs = 6_000) {
  const deadline = Date.now() + timeoutMs;
  do {
    const locator = await firstVisibleLocator(page, selectors);
    if (locator) return locator;
    await sleep(200);
  } while (Date.now() < deadline);
  return null;
}

async function tistoryLike(page) {
  const button = await waitForVisibleLocator(page, [
    'button.uoc-icon',
    'button[data-tiara-action-name*="공감"]',
    'button[aria-label*="공감"]',
    '.postbtn_like button',
    '.container_postbtn button.btn_like',
  ]);
  // Some Tistory skins do not render a reaction widget.  That must not block
  // an independently requested comment from being submitted.
  if (!button) return {ok: true, skipped: true, reason: '이 티스토리 스킨에는 공감 버튼이 없어 공감만 건너뜁니다.'};
  const before = await button.evaluate((node) => ({
    pressed: node.getAttribute('aria-pressed'),
    className: String(node.className || ''),
    text: String(node.textContent || '').trim(),
  })).catch(() => ({}));
  if (before.pressed === 'true' || /(?:like_on|liked|active)/i.test(before.className || '') || /공감\s*취소/.test(before.text || '')) {
    return {ok: true, skipped: true, reason: '이미 공감한 티스토리 글입니다.'};
  }
  await button.scrollIntoViewIfNeeded().catch(() => {});
  await sleep(180 + Math.floor(Math.random() * 260));
  await button.click({timeout: 10_000});
  let changed = false;
  const deadline = Date.now() + 10_000;
  do {
    const current = await button.evaluate((node) => ({
      pressed: node.getAttribute('aria-pressed'),
      className: String(node.className || ''),
      text: String(node.textContent || '').trim(),
    })).catch(() => ({}));
    changed = current.pressed === 'true'
      || /(?:like_on|liked|active)/i.test(current.className || '')
      || /공감\s*취소/.test(current.text || '')
      || Boolean(current.text && current.text !== before.text);
    if (changed) break;
    await sleep(200);
  } while (Date.now() < deadline);
  return changed
    ? {ok: true, reason: '티스토리 공감 등록을 확인했습니다.'}
    : {ok: false, reason: '티스토리 공감 버튼을 눌렀지만 상태 변경을 확인하지 못했습니다.'};
}

async function tistoryComment(page, text) {
  if (!text) return {ok: false, reason: '등록할 댓글 문구가 없습니다.'};
  const bodyText = await page.locator('body').innerText().catch(() => '');
  if (bodyText.includes(text)) return {ok: true, skipped: true, reason: '같은 댓글이 이미 표시된 글입니다.'};
  let editor = await waitForVisibleLocator(page, [
    'textarea#comment',
    'textarea[name="comment"]',
    'textarea.tt-area-text',
    '.comment-form textarea',
    '.area_reply textarea',
    'form[action*="comment"] textarea',
  ], 4_000);
  if (!editor) {
    const opener = await firstVisibleLocator(page, [
      'button:has-text("댓글")',
      'a:has-text("댓글")',
      '.btn_reply',
      '.comment-toggle',
    ]);
    if (opener) {
      await opener.scrollIntoViewIfNeeded().catch(() => {});
      await opener.click().catch(() => {});
      await sleep(450);
      editor = await firstVisibleLocator(page, [
        'textarea#comment',
        'textarea[name="comment"]',
        'textarea.tt-area-text',
        '.comment-form textarea',
        '.area_reply textarea',
      ]);
    }
  }
  if (!editor) return {ok: false, skipped: true, reason: '댓글 입력이 비활성화된 티스토리 글입니다.'};
  await editor.scrollIntoViewIfNeeded().catch(() => {});
  await editor.click();
  await editor.fill('');
  await editor.pressSequentially(text, {delay: 24 + Math.floor(Math.random() * 18)});
  await editor.evaluate((node) => {
    node.dispatchEvent(new InputEvent('input', {
      bubbles: true,
      inputType: 'insertText',
      data: String(node.value || ''),
    }));
    node.dispatchEvent(new Event('change', {bubbles: true}));
    node.dispatchEvent(new KeyboardEvent('keyup', {bubbles: true, key: 'Unidentified'}));
    node.dispatchEvent(new FocusEvent('blur', {bubbles: true}));
  });
  await page.keyboard.press('Tab').catch(() => {});
  const form = editor.locator('xpath=ancestor::form[1]');
  let submit = await firstVisibleLocator(page, [
    'form:has(textarea#comment) button[type="submit"]',
    'form:has(textarea[name="comment"]) button[type="submit"]',
    '.comment-form button[type="submit"]',
    '.area_reply button[type="submit"]',
    'button.btn_register',
    'button.tt-btn_register',
  ]);
  if (!submit && await form.count().catch(() => 0)) {
    submit = form.locator('button[type="submit"], input[type="submit"]').first();
  }
  if (!submit || !await submit.count().catch(() => 0)) {
    return {ok: false, reason: '티스토리 댓글 등록 버튼을 찾지 못했습니다.'};
  }
  await submit.scrollIntoViewIfNeeded().catch(() => {});
  const enabled = await submit.waitFor({state: 'visible', timeout: 5_000})
    .then(async () => {
      const deadline = Date.now() + 5_000;
      do {
        if (!await submit.isDisabled().catch(() => true)) return true;
        await sleep(200);
      } while (Date.now() < deadline);
      return false;
    })
    .catch(() => false);
  if (!enabled) {
    return {
      ok: false,
      reason: '티스토리 댓글 문구를 입력했지만 스킨이 등록 버튼을 활성화하지 않았습니다.',
    };
  }
  await sleep(180 + Math.floor(Math.random() * 260));
  await submit.click({timeout: 10_000});
  const confirmed = await page.waitForFunction(
    (commentText) => document.body.innerText.includes(commentText),
    text,
    {timeout: 15_000},
  ).then(() => true).catch(() => false);
  return confirmed
    ? {ok: true, reason: '티스토리 댓글 등록을 확인했습니다.'}
    : {ok: false, reason: '댓글을 제출했지만 게시된 문구를 확인하지 못했습니다.'};
}

async function executeTistoryPostUnit(page, unit) {
  const results = {};
  if (unit.doLike) results.like = await tistoryLike(page);
  if (unit.doComment) results.comment = await tistoryComment(page, String(unit.commentText || ''));
  return postOutcome(unit, results);
}

async function executeBuddyUnit(page, context, unit, scripts) {
  const blogId = String(unit.blogId || '').trim();
  if (!blogId) return {ok: false, reason: 'blogId가 없습니다.'};
  console.log(`[server-browser] engage buddy ${blogId}: profile opening`);
  await page.goto(`https://blog.naver.com/${encodeURIComponent(blogId)}`, {
    waitUntil: 'domcontentloaded',
    timeout: 30_000,
  });
  await sleep(700);
  if (isLoginPage('naver', page.url())) {
    return {ok: false, reason: '네이버 로그인이 필요합니다.', loginRequired: true};
  }
  const popupPromise = context.waitForEvent('page', {timeout: 15_000}).catch(() => null);
  const clicked = await page.evaluate(() => {
    const frame = document.querySelector('#mainFrame, iframe[name="mainFrame"]');
    let doc = document;
    try {
      if (frame?.contentDocument) doc = frame.contentDocument;
    } catch {}
    const button = doc.querySelector('._addBuddyPop, ._addBuddy, .btn_add_buddy, [class*="addBuddy"]');
    if (!button) return {ok: false, reason: '네이버 이웃추가 버튼을 찾지 못했습니다.'};
    button.click();
    return {ok: true};
  });
  if (!clicked?.ok) return {ok: false, reason: clicked?.reason || '서로이웃 신청 화면을 열지 못했습니다.'};
  const popup = await popupPromise;
  if (!popup) return {ok: false, reason: '서로이웃 신청 팝업을 열지 못했습니다.'};
  console.log(`[server-browser] engage buddy ${blogId}: popup opened`);
  try {
    await popup.waitForLoadState('domcontentloaded', {timeout: 15_000}).catch(() => {});
    for (let attempt = 0; attempt < 16 && !/BuddyAdd/i.test(popup.url()); attempt += 1) await sleep(500);
    console.log(`[server-browser] engage buddy ${blogId}: step form ${popup.url()}`);
    if (isLoginPage('naver', popup.url())) {
      return {
        ok: true,
        skipped: true,
        buddyAuthRequired: true,
        reason: '네이버 서로이웃 팝업 재로그인이 필요해 이웃 신청만 건너뜁니다.',
      };
    }
    let alertMessage = '';
    popup.on('dialog', (dialog) => {
      alertMessage = String(dialog.message() || '');
    });
    const bodyText = async () => String(await popup.locator('body').innerText({timeout: 5000}).catch(() => ''))
      .replace(/\s+/g, ' ')
      .trim();
    const limitResult = {
      ok: true,
      skipped: true,
      dailyLimitReached: true,
      reason: '더 이상 이웃을 추가할 수 없습니다. 네이버 1일 신청 한도에 도달했습니다.',
    };
    const classify = classifyBuddyResponse;
    let result = classify(await bodyText());
    if (!result) {
      const relation = popup.locator('#each_buddy_add').first();
      if (await relation.count()) {
        if (await relation.isDisabled().catch(() => false)) {
          result = {ok: true, skipped: true, reason: '서로이웃 신청을 받지 않는 이웃입니다.'};
        } else {
          await relation.check().catch(async () => {
            const label = popup.locator('label[for="each_buddy_add"]').first();
            if (await label.count()) await label.click();
            else await relation.click({force: true});
          });
          await relation.evaluate((node) => {
            node.dispatchEvent(new Event('input', {bubbles: true}));
            node.dispatchEvent(new Event('change', {bubbles: true}));
          }).catch(() => {});
          const next = popup.locator('._buddyAddNext, .button_next').first();
          if (!await next.count()) return {ok: false, reason: '서로이웃 관계 선택의 다음 버튼을 찾지 못했습니다.'};
          await next.click().catch(() => next.click({force: true}));
        }
      }
    }
    if (!result) {
      const messageNode = popup.locator(
        '#message, textarea#message, textarea[name="message"], textarea[name*="message"], .buddy_add textarea',
      ).first();
      try {
        await messageNode.waitFor({state: 'visible', timeout: 15_000});
      } catch {
        const diagnostic = `${alertMessage} ${await bodyText()}`.trim();
        result = classify(diagnostic)
          || {
            ok: false,
            reason: `서로이웃 신청문구 입력 화면으로 넘어가지 못했습니다. 화면: ${diagnostic.slice(0, 120) || popup.url()}`,
          };
      }
      if (!result) {
        await messageNode.fill(String(unit.message || '관심사가 비슷해 서로 편하게 소통하고 싶어 신청드립니다.'));
        const submit = popup.locator('._addBothBuddy, .button_next').first();
        if (!await submit.count()) return {ok: false, reason: '서로이웃 신청 완료 버튼을 찾지 못했습니다.'};
        console.log(`[server-browser] engage buddy ${blogId}: submitting`);
        await submit.click({force: true});
        for (let attempt = 0; attempt < 60 && !result; attempt += 1) {
          await sleep(250);
          if (popup.isClosed()) {
            result = await verifyBuddySubmission(context, blogId);
            break;
          }
          const diagnostic = `${alertMessage} ${await bodyText()}`.trim();
          result = classify(diagnostic);
          if (!result && alertMessage && /오류|실패|불가|초과/i.test(alertMessage)) {
            result = {ok: false, reason: alertMessage.slice(0, 160)};
          }
        }
        if (!result) result = await verifyBuddySubmission(context, blogId);
      }
    }
    console.log(`[server-browser] engage buddy ${blogId}: result received`);
    return {
      ok: Boolean(result.ok),
      skipped: Boolean(result.skipped),
      reason: String(result.reason || (Object.keys(result).length ? '' : '이웃 신청 결과가 없습니다.')),
      dailyLimitReached: Boolean(result.dailyLimitReached),
      buddyAuthRequired: Boolean(result.buddyAuthRequired),
      results: {buddy: result},
    };
  } finally {
    await popup.close().catch(() => {});
  }
}

function engageCollectPageUrl(listUrl, pageNumber) {
  const base = String(listUrl || '').replace(/[&?]option\.page\.currentPage=\d+/g, '');
  return `${base}${base.includes('?') ? '&' : '?'}option.page.currentPage=${pageNumber}`;
}

async function executeCollectUnit(page, unit, scripts) {
  const seen = new Set();
  const items = [];
  const maxPages = Math.max(1, Number(unit.maxPages || 25));
  const maxLinks = Math.max(1, Number(unit.maxLinks || 30));
  const startPage = Math.max(1, Number(unit.startPage || 1));
  for (let pageNumber = startPage; pageNumber <= maxPages && items.length < maxLinks; pageNumber += 1) {
    await page.goto(engageCollectPageUrl(unit.listUrl, pageNumber), {
      waitUntil: 'domcontentloaded',
      timeout: 45_000,
    });
    await sleep(2000);
    if (isLoginPage('naver', page.url())) {
      return {ok: false, reason: '네이버 로그인이 필요합니다.', loginRequired: true, results: {collected: items}};
    }
    const data = await evaluateEngageScript(page, scripts.collect, {});
    if (!data?.success) {
      if (pageNumber === startPage && !items.length) {
        return {ok: false, reason: String(data?.error || '이웃 새글 목록을 찾을 수 없습니다.'), results: {collected: items}};
      }
      break;
    }
    const links = Array.isArray(data.links) ? data.links : [];
    const titles = Array.isArray(data.titles) ? data.titles : [];
    for (let index = 0; index < links.length && items.length < maxLinks; index += 1) {
      const url = String(links[index] || '');
      if (!url || seen.has(url)) continue;
      seen.add(url);
      items.push({url, title: String(titles[index] || '')});
    }
    if (!links.length && pageNumber > startPage) break;
  }
  return {ok: true, results: {collected: items}};
}

async function executeEngageUnit(unit) {
  const scripts = await loadEngageScripts();
  const platform = String(unit.platform || 'naver') === 'tistory' ? 'tistory' : 'naver';
  const {page, context} = await ensureEngagePage(platform);
  if (unit.type === 'collect') return executeCollectUnit(page, unit, scripts);
  if (unit.type === 'buddy') return executeBuddyUnit(page, context, unit, scripts);
  return executePostUnit(page, unit, scripts);
}

async function resetEngagePages(platform = 'naver') {
  const entry = contexts.get(platform);
  if (!entry) return;
  for (const page of entry.context.pages()) {
    if (page === entry.editorPage) continue;
    await withTimeout(page.close(), 5_000, null).catch(() => {});
  }
  entry.engagePage = null;
}

async function reportEngageUnit(platform, unit, outcome) {
  const payload = {platform, unitId: String(unit.id || ''), ...outcome};
  let lastError = null;
  for (let attempt = 0; attempt < 5; attempt += 1) {
    try {
      return await apiPost('/api/engage/report', payload, 10_000);
    } catch (error) {
      lastError = error;
      await sleep(1000 + attempt * 1000);
    }
  }
  throw lastError || new Error('소통 작업 결과를 서버에 보고하지 못했습니다.');
}

async function pollEngagement(platform) {
  let claim;
  try {
    claim = await apiPost('/api/engage/claim', {platform}, 3000);
  } catch {
    return;
  }
  const unit = claim?.unit;
  if (!claim?.running || !unit?.id) {
    const current = state.engagement[platform] || {};
    const keepSessionVisible = current.state === 'session_ready' && current.url;
    state.engagement[platform] = {
      ...current,
      state: claim?.waitingReason === 'pace' ? 'waiting' : (keepSessionVisible ? 'session_ready' : 'idle'),
      message: claim?.waitingReason === 'pace'
        ? '대상 간 안전 대기 중'
        : (keepSessionVisible ? current.message : '대기 중'),
      updatedAt: now(),
    };
    return;
  }
  state.engagement[platform] = {
    ...(state.engagement[platform] || {}),
    state: 'running',
    message: `${unit.title || unit.blogId || unit.type} 처리 중`,
    unitId: unit.id,
    updatedAt: now(),
  };
  await saveState();
  let outcome;
  try {
    outcome = await withTimeout(
      executeEngageUnit(unit),
      120_000,
      '소통 브라우저 작업이 120초를 초과해 다음 대상으로 넘어갑니다.',
    );
  } catch (error) {
    outcome = {ok: false, reason: error.message || String(error)};
    console.error(`[server-browser] engage ${unit.type}:`, error);
    await resetEngagePages(String(unit.platform || 'naver') === 'tistory' ? 'tistory' : 'naver');
  }
  await reportEngageUnit(platform, unit, outcome);
  state.engagement[platform] = {
    ...(state.engagement[platform] || {}),
    state: outcome.ok ? (outcome.skipped ? 'skipped' : 'done') : 'error',
    message: outcome.reason || `${unit.title || unit.blogId || unit.type} 처리 완료`,
    unitId: unit.id,
    updatedAt: now(),
  };
}

async function reportProgress(transfer, stage, stageLabel, progress, error = '', details = {}) {
  const payload = {
    jobId: String(transfer?.jobId || ''),
    draftId: String(transfer?.draftId || ''),
    queueId: String(transfer?.queueId || ''),
    platform: String(transfer?.platform || 'naver'),
    keyword: String(transfer?.keyword || ''),
    title: String(transfer?.title || ''),
    stage,
    stageLabel,
    progress,
    error,
    imageCount: Array.isArray(transfer?.images) ? transfer.images.length : 0,
    revisionHash: String(transfer?.revisionHash || ''),
    manifestRevisionId: String(transfer?.manifestRevisionId || ''),
    publishPackageHash: String(transfer?.publishPackageHash || ''),
    preflightPackageAudit: transfer?.packageAudit || {},
    ...details,
  };
  try {
    await fetch(`${API_ROOT}/api/jobs/progress`, {
      method: 'POST',
      headers: {'content-type': 'application/json'},
      body: JSON.stringify(payload),
    });
  } catch (errorValue) {
    console.error('[server-browser] progress report failed:', errorValue.message);
  }
}

function classifyEditorFailure(errorValue) {
  const message = String(errorValue?.message || errorValue || '');
  if (/로그인|login_required|nid\.naver|auth\/login/i.test(message)) return {code: 'LOGIN_REQUIRED', retryable: false};
  if (/captcha|자동입력 방지/i.test(message)) return {code: 'CAPTCHA_REQUIRED', retryable: false};
  if (/기존 내용|existing/i.test(message)) return {code: 'EDITOR_NOT_CLEAN', retryable: true};
  if (/입력 영역|target|editor|에디터|selector|버튼을 찾지/i.test(message)) return {code: 'EDITOR_DOM_UNAVAILABLE', retryable: true};
  if (/업로드|이미지|사진|대표 이미지/i.test(message)) return {code: 'MEDIA_VERIFICATION_FAILED', retryable: true};
  if (/본문 입력 확인|제목 입력 확인|계약 검증/i.test(message)) return {code: 'CONTENT_VERIFICATION_FAILED', retryable: true};
  return {code: 'EDITOR_RUNTIME_FAILED', retryable: true};
}

async function captureEditorFailure(page, platform, transfer, stage, errorValue, attempt) {
  const stamp = `${Date.now()}-${String(transfer?.draftId || 'unknown').replace(/[^a-zA-Z0-9_-]/g, '').slice(0, 36)}`;
  await mkdir(FORENSIC_ROOT, {recursive: true, mode: 0o700});
  const screenshotPath = join(FORENSIC_ROOT, `${platform}-${stamp}.png`);
  const metadataPath = join(FORENSIC_ROOT, `${platform}-${stamp}.json`);
  const classification = classifyEditorFailure(errorValue);
  const snapshot = await page.evaluate((platformValue) => {
    const normalize = (value) => String(value || '').replace(/\s+/g, ' ').trim();
    if (platformValue === 'tistory') {
      const editor = window.tinymce?.get?.('editor-tistory') || window.tinymce?.activeEditor;
      const body = editor?.getBody?.();
      return {
        titlePresent: Boolean(document.querySelector('#post-title-inp, textarea[placeholder*="제목"], input[placeholder*="제목"]')),
        bodyPresent: Boolean(body),
        bodyLength: normalize(body?.innerText || body?.textContent).length,
        imageCount: body?.querySelectorAll('figure[data-ke-type="image"], figure.imageblock').length || 0,
        markerCount: body?.querySelectorAll('.blogflow-image-marker, [data-blogflow-upload-caret]').length || 0,
      };
    }
    const bodyNodes = [...document.querySelectorAll('.se-section-text .se-text-paragraph, .se-body .se-text-paragraph')]
      .filter((item) => item.offsetParent);
    return {
      titlePresent: Boolean(document.querySelector('.se-section-documentTitle, .se-documentTitle')),
      bodyPresent: bodyNodes.length > 0,
      bodyLength: normalize(bodyNodes.map((item) => item.innerText || item.textContent).join(' ')).length,
      imageCount: document.querySelectorAll('.se-component.se-image').length,
      markerCount: 0,
    };
  }, platform).catch(() => ({}));
  await page.screenshot({path: screenshotPath, fullPage: false}).catch(() => {});
  const record = {
    createdAt: now(),
    platform,
    role: ROLE,
    stage,
    attempt,
    errorCode: classification.code,
    error: String(errorValue?.message || errorValue || '').slice(0, 500),
    url: String(page.url() || ''),
    draftId: String(transfer?.draftId || ''),
    revisionHash: String(transfer?.revisionHash || ''),
    manifestRevisionId: String(transfer?.manifestRevisionId || ''),
    publishPackageHash: String(transfer?.publishPackageHash || ''),
    expected: transfer?.expected || {},
    snapshot,
    screenshot: basename(screenshotPath),
  };
  await writeJson(metadataPath, record).catch(() => {});
  return {...classification, forensicFile: basename(metadataPath), snapshot};
}

async function editorState(page, platform) {
  if (platform === 'tistory') {
    return page.evaluate(() => {
      const title = document.querySelector('#post-title-inp, textarea[placeholder*="제목"], input[placeholder*="제목"]');
      const frame = [...document.querySelectorAll('iframe')].find((item) => {
        try {
          return Boolean(item.contentDocument?.body?.isContentEditable);
        } catch {
          return false;
        }
      });
      const body = frame?.contentDocument?.body
        || document.querySelector('[contenteditable="true"][role="textbox"], .ProseMirror[contenteditable="true"]');
      return {editor: Boolean(title && body), title: Boolean(title), body: Boolean(body)};
    });
  }
  return page.evaluate(() => {
    const title = document.querySelector(
      '.se-section-documentTitle .se-text-paragraph, .se-documentTitle .se-text-paragraph, '
      + '.se-section-documentTitle [contenteditable="true"], .se-documentTitle [contenteditable="true"], '
      + '[contenteditable="true"][data-placeholder*="제목"]',
    );
    const body = document.querySelector(
      '.se-section-text .se-text-paragraph, .se-section-text [contenteditable="true"]:not([aria-hidden="true"]), '
      + '.se-body [contenteditable="true"]:not([aria-hidden="true"])',
    );
    return {editor: Boolean(body), title: Boolean(title), body: Boolean(body)};
  });
}

async function waitForEditor(page, platform) {
  for (let attempt = 0; attempt < 80; attempt += 1) {
    const status = await editorState(page, platform).catch(() => ({editor: false}));
    if (status.editor) return status;
    if (attempt % 2 === 0) await saveState();
    await sleep(750);
  }
  return {editor: false};
}

async function resetEditorCycle(page, platform, definition) {
  setPlatformState(platform, {
    state: 'resetting',
    message: '이전 편집기 상태를 정리하는 중',
    url: page.url(),
  });
  await saveState();
  await page.goto(definition.resetUrl, {waitUntil: 'domcontentloaded', timeout: 30_000}).catch(() => {});
  await page.reload({waitUntil: 'domcontentloaded', timeout: 30_000}).catch(() => {});
  await page.goto(definition.url, {waitUntil: 'domcontentloaded', timeout: 45_000});
  await page.bringToFront();
  return waitForEditor(page, platform);
}

async function recoverEditorSession(page, platform, definition) {
  let status = await waitForEditor(page, platform);
  if (status.editor) return status;
  if (isLoginPage(platform, page.url())) return {...status, loginRequired: true};
  await page.goto(definition.url, {waitUntil: 'domcontentloaded', timeout: 45_000}).catch(() => {});
  status = await waitForEditor(page, platform);
  return {...status, loginRequired: !status.editor && isLoginPage(platform, page.url())};
}

function isLoginPage(platform, urlValue) {
  const url = String(urlValue || '');
  return platform === 'tistory'
    ? /tistory\.com\/auth\/login/i.test(url)
    : /nid\.naver\.com\/nidlogin/i.test(url);
}

function mediaPath(fileValue) {
  const raw = String(fileValue || '').trim();
  if (!raw) return '';
  if (isAbsolute(raw) && existsSync(raw)) return raw;
  const local = join(DATA, 'media', basename(raw.replaceAll('\\', '/')));
  return existsSync(local) ? local : '';
}

function transferImages(transfer) {
  const source = Array.isArray(transfer.imageAnchors) && transfer.imageAnchors.length
    ? transfer.imageAnchors
    : (transfer.images || []);
  return source
    .map((item) => ({
      path: mediaPath(item.file || item.localPath || item.path || item.url),
      targetText: String(item.targetText || item.section || ''),
      sectionId: String(item.sectionId || ''),
      alt: String(item.alt || ''),
      aiGenerated: item.aiGenerated === true,
      representative: item.isRepresentative === true
        || item.placement === 'top'
        || item.targetText === '__BLOGFLOW_TOP__',
    }))
    .filter((item) => item.path)
    .sort((left, right) => Number(right.representative) - Number(left.representative));
}

async function setTistoryEditorContent(page, transfer) {
  return page.evaluate(({titleValue, htmlValue, tags, minimumBodyLength}) => {
    const normalize = (value) => String(value || '')
      .replace(/[\u200B-\u200D\uFEFF]/g, '')
      .replace(/\s+/g, ' ')
      .trim();
    const title = document.querySelector('#post-title-inp, textarea[placeholder*="제목"], input[placeholder*="제목"]');
    const frame = [...document.querySelectorAll('iframe')].find((item) => {
      try {
        return Boolean(item.contentDocument?.body?.isContentEditable);
      } catch {
        return false;
      }
    });
    const body = frame?.contentDocument?.body
      || document.querySelector('[contenteditable="true"][role="textbox"], .ProseMirror[contenteditable="true"]');
    if (!title || !body) return {ok: false, reason: 'target'};
    const existingLength = normalize(body.innerText || body.textContent).length;
    if (existingLength) {
      const existingEditor = window.tinymce?.get?.('editor-tistory') || window.tinymce?.activeEditor;
      if (existingEditor?.getBody?.() === body) existingEditor.setContent('');
      body.innerHTML = '';
      body.dispatchEvent(new InputEvent('input', {bubbles: true, inputType: 'deleteContent'}));
      body.dispatchEvent(new Event('change', {bubbles: true}));
    }
    const parsed = new DOMParser().parseFromString(htmlValue, 'text/html');
    parsed.querySelector('h1')?.remove();
    parsed.querySelectorAll('.blogflow-image-marker').forEach((marker) => {
      marker.setAttribute('data-blogflow-tistory-anchor', '1');
      marker.textContent = '\u200B';
    });
    const article = parsed.querySelector('article');
    const cleanHtml = article ? article.innerHTML : parsed.body.innerHTML;
    const expectedTextLength = normalize(parsed.body.innerText || parsed.body.textContent).length;
    const requiredLength = Math.max(
      120,
      Number(minimumBodyLength || 0),
      Math.floor(expectedTextLength * 0.72),
    );
    const titleSetter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(title), 'value')?.set;
    if (titleSetter) titleSetter.call(title, titleValue);
    else title.value = titleValue;
    title.dispatchEvent(new Event('input', {bubbles: true}));
    title.dispatchEvent(new Event('change', {bubbles: true}));

    const dispatchChanges = () => {
      body.dispatchEvent(new InputEvent('input', {bubbles: true, inputType: 'insertFromPaste'}));
      body.dispatchEvent(new Event('change', {bubbles: true}));
    };
    const verify = (method) => {
      const bodyLength = normalize(body.innerText || body.textContent).length;
      return {
        ok: normalize(title.value) === normalize(titleValue) && bodyLength >= requiredLength,
        method,
        bodyLength,
        expectedTextLength,
        requiredLength,
      };
    };
    const attempts = [
      ['tinymce_api', () => {
        const tiny = window.tinymce?.get?.('editor-tistory') || window.tinymce?.activeEditor;
        if (!tiny || tiny.getBody?.() !== body) return false;
        tiny.setContent(cleanHtml);
        tiny.fire('input');
        tiny.fire('change');
        tiny.save?.();
        return true;
      }],
      ['dom_innerhtml', () => {
        body.innerHTML = cleanHtml;
        dispatchChanges();
        return true;
      }],
      ['exec_command_html', () => {
        body.innerHTML = '';
        body.focus();
        const selection = frame?.contentWindow?.getSelection?.() || window.getSelection();
        const range = (frame?.contentDocument || document).createRange();
        range.selectNodeContents(body);
        range.collapse(true);
        selection.removeAllRanges();
        selection.addRange(range);
        const inserted = (frame?.contentDocument || document).execCommand?.('insertHTML', false, cleanHtml);
        dispatchChanges();
        return inserted !== false;
      }],
    ];
    let outcome = {ok: false, reason: 'content_verification'};
    for (const [method, apply] of attempts) {
      try {
        body.innerHTML = '';
        if (!apply()) continue;
        outcome = verify(method);
        if (outcome.ok) break;
      } catch (error) {
        outcome = {ok: false, method, reason: String(error?.message || error)};
      }
    }
    if (!outcome.ok) return outcome;
    const tagInput = document.querySelector('#tagText, input[placeholder*="태그"], input[name*="tag" i], .tagText input, [class*="tag"] input');
    let tagsAdded = 0;
    if (tagInput) {
      const tagSetter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(tagInput), 'value')?.set;
      for (const tag of tags.slice(0, 20)) {
        if (tagSetter) tagSetter.call(tagInput, tag);
        else tagInput.value = tag;
        tagInput.dispatchEvent(new Event('input', {bubbles: true}));
        tagInput.dispatchEvent(new KeyboardEvent('keydown', {bubbles: true, key: 'Enter', code: 'Enter', keyCode: 13}));
        tagInput.dispatchEvent(new KeyboardEvent('keyup', {bubbles: true, key: 'Enter', code: 'Enter', keyCode: 13}));
        tagsAdded += 1;
      }
    }
    return {...outcome, tagsAdded, clearedExistingLength: existingLength};
  }, {
    titleValue: String(transfer.title || ''),
    htmlValue: String(transfer.html || ''),
    tags: Array.isArray(transfer.tags) ? transfer.tags.map(String) : [],
    minimumBodyLength: Number(transfer?.expected?.minimumBodyTextLength || 0),
  });
}

async function verifyEditorPackageDom(page, platform, transfer) {
  const observed = await page.evaluate((platformValue) => {
    const normalize = (value) => String(value || '')
      .replace(/[\u200B-\u200D\uFEFF]/g, '')
      .replace(/\s+/g, ' ')
      .trim();
    if (platformValue === 'tistory') {
      const editor = window.tinymce?.get?.('editor-tistory') || window.tinymce?.activeEditor;
      const body = editor?.getBody?.();
      const title = document.querySelector('#post-title-inp, textarea[placeholder*="제목"], input[placeholder*="제목"]');
      return {
        title: normalize(title?.value),
        bodyLength: normalize(body?.innerText || body?.textContent).length,
        imageCount: body?.querySelectorAll('figure[data-ke-type="image"], figure.imageblock').length || 0,
        nativeTableCount: body?.querySelectorAll('table').length || 0,
        relatedLinkCount: body?.querySelectorAll('a[href]').length || 0,
        relatedLinkUrls: [...(body?.querySelectorAll('a[href]') || [])].map((item) => String(item.href || '')).filter(Boolean),
        faqQuestionCount: (normalize(body?.innerText || body?.textContent).match(/Q\d+\./g) || []).length,
        faqGroupCount: [...(body?.querySelectorAll('h2,h3,h4') || [])].filter((item) => normalize(item.innerText || item.textContent) === '자주 묻는 질문').length,
        relatedSectionCount: [...(body?.querySelectorAll('h2,h3,h4') || [])].filter((item) => normalize(item.innerText || item.textContent) === '함께 보면 좋은 글').length,
        rawMarkdownTableCount: (normalize(body?.innerText || body?.textContent).match(/\|\s*:?-{3,}/g) || []).length,
        markerCount: body?.querySelectorAll('.blogflow-image-marker, [data-blogflow-upload-caret]').length || 0,
      };
    }
    const titleCandidates = [...document.querySelectorAll(
      '.se-section-documentTitle .se-text-paragraph, .se-documentTitle .se-text-paragraph, '
      + '.se-section-documentTitle [contenteditable="true"], .se-documentTitle [contenteditable="true"]',
    )]
      .map((item) => normalize(item.innerText || item.textContent))
      .filter((value) => value && value !== '제목')
      .sort((left, right) => right.length - left.length);
    const bodyNodes = [...document.querySelectorAll('.se-section-text .se-text-paragraph, .se-body .se-text-paragraph')]
      .filter((item) => item.offsetParent);
    const bodyText = normalize(bodyNodes.map((item) => item.innerText || item.textContent).join(' '));
    const relatedCards = [...document.querySelectorAll('.se-component.se-oglink')];
    const relatedLinkUrls = relatedCards.flatMap((card) => {
      const values = [];
      for (const item of [card, ...card.querySelectorAll('*')]) {
        for (const attribute of ['href', 'data-link', 'data-url', 'data-oglink', 'data-og-url']) {
          const value = String(item.getAttribute?.(attribute) || '').trim();
          if (value) values.push(value);
        }
      }
      return values;
    });
    return {
      title: titleCandidates[0] || '',
      bodyLength: bodyText.length,
      imageCount: document.querySelectorAll('.se-component.se-image').length,
      nativeTableCount: document.querySelectorAll('.se-component.se-table').length,
      relatedLinkCount: relatedCards.length,
      relatedLinkUrls,
      faqQuestionCount: (bodyText.match(/Q\d+\./g) || []).length,
      faqGroupCount: bodyNodes.filter((item) => normalize(item.innerText || item.textContent) === '자주 묻는 질문').length,
      relatedSectionCount: bodyNodes.filter((item) => normalize(item.innerText || item.textContent) === '함께 보면 좋은 글').length,
      rawMarkdownTableCount: (bodyText.match(/\|\s*:?-{3,}/g) || []).length,
      markerCount: 0,
    };
  }, platform);
  const normalize = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const expected = transfer?.expected || {};
  const failures = [];
  if (normalize(observed.title) !== normalize(transfer.title)) failures.push('title_mismatch');
  if (Number(observed.bodyLength || 0) < Number(expected.minimumBodyTextLength || 0)) failures.push('body_too_short');
  if (Number(observed.imageCount || 0) < Number(expected.totalImageCount || 0)) failures.push('images_missing');
  if (Number(observed.imageCount || 0) > Number(expected.totalImageCount || 0)) failures.push('images_extra');
  if (Number(observed.nativeTableCount || 0) < Number(expected.nativeTableCount || 0)) failures.push('native_tables_missing');
  if (Number(observed.nativeTableCount || 0) > Number(expected.nativeTableCount || 0)) failures.push('native_tables_extra');
  if (Number(observed.relatedLinkCount || 0) < Number(expected.relatedLinkCount || 0)) failures.push('related_links_missing');
  if (Number(observed.relatedSectionCount || 0) !== Number(expected.relatedSectionCount || 0)) failures.push('related_section_count_mismatch');
  if (Number(observed.faqGroupCount || 0) !== Number(expected.faqGroupCount || 0)) failures.push('faq_group_count_mismatch');
  const canonicalUrl = (value) => {
    try {
      const parsed = new URL(String(value || ''));
      const rawHost = parsed.hostname.toLowerCase();
      const host = rawHost === 'm.blog.naver.com' ? 'blog.naver.com' : rawHost;
      if (host === 'blog.naver.com') {
        const parts = parsed.pathname.split('/').filter(Boolean);
        const blogId = parsed.searchParams.get('blogId') || parts[0] || '';
        const logNo = parsed.searchParams.get('logNo') || parts.find((item) => /^\d+$/.test(item)) || '';
        if (blogId && logNo) return `${host}/${blogId}/${logNo}`;
      }
      return `${host}${parsed.pathname.replace(/\/$/, '')}`;
    } catch {
      return String(value || '').replace(/\/$/, '');
    }
  };
  const observedUrls = new Set((observed.relatedLinkUrls || []).map(canonicalUrl));
  if (
    platform !== 'naver'
    && (expected.relatedLinkUrls || []).some((value) => !observedUrls.has(canonicalUrl(value)))
  ) {
    failures.push('related_link_identity_mismatch');
  }
  if (Number(observed.faqQuestionCount || 0) < Number(expected.faqQuestionCount || 0)) failures.push('faq_missing');
  if (Number(observed.faqQuestionCount || 0) > Number(expected.faqQuestionCount || 0)) failures.push('faq_duplicate');
  if (Number(observed.rawMarkdownTableCount || 0) > 0) failures.push('raw_markdown_table_remaining');
  if (Number(observed.markerCount || 0) > 0) failures.push('image_markers_remaining');
  return {passed: failures.length === 0, failures, observed, expected};
}

async function ensureTistoryCategory(page, categoryValue) {
  const wanted = String(categoryValue || '').replace(/\s+/g, ' ').trim();
  if (!wanted) return {required: false, selected: true, value: ''};
  const opened = await page.evaluate((category) => {
    const normalize = (value) => String(value || '').replace(/\s+/g, ' ').trim();
    const button = document.querySelector('#category-btn, [role="combobox"]');
    const current = normalize(button?.innerText || button?.textContent);
    if (!button) return {found: false, selected: false, value: current};
    if (current === category || current.startsWith(`${category} `)) {
      return {found: true, selected: true, value: current};
    }
    button.click();
    return {found: true, selected: false, value: current};
  }, wanted);
  if (!opened.found || opened.selected) return {required: true, ...opened};
  await sleep(350);
  return page.evaluate((category) => {
    const normalize = (value) => String(value || '').replace(/\s+/g, ' ').trim();
    const option = [...document.querySelectorAll('[role="option"], [id^="category-item-"]')]
      .find((item) => normalize(item.innerText || item.textContent) === category && item.getClientRects().length);
    if (!option) return {required: true, found: true, selected: false, value: ''};
    option.click();
    const button = document.querySelector('#category-btn, [role="combobox"]');
    return {required: true, found: true, selected: true, value: normalize(button?.innerText || button?.textContent)};
  }, wanted);
}

async function injectTistory(page, transfer) {
  await reportProgress(transfer, 'editor_body', '티스토리 제목·본문 입력 중', 89);
  const result = await setTistoryEditorContent(page, transfer);
  if (!result.ok) {
    if (result.reason === 'existing') throw new Error('티스토리 본문에 기존 내용이 있습니다.');
    if (result.reason === 'target') throw new Error('티스토리 입력 영역을 찾지 못했습니다.');
    throw new Error(
      `티스토리 본문 입력 확인 실패 (${Number(result.bodyLength || 0)}/${Number(result.requiredLength || 0)}자 · ${result.method || 'all_methods'})`,
    );
  }
  await reportProgress(
    transfer,
    'editor_content',
    `티스토리 제목·본문 입력 확인 완료 · ${result.method}`,
    92,
    '',
    {inputMethod: result.method, bodyLength: result.bodyLength},
  );
  const images = transferImages(transfer);
  let uploaded = 0;
  for (const image of images) {
    const baseline = await tistoryImageCount(page);
    let count = baseline;
    for (let uploadAttempt = 1; uploadAttempt <= 3 && count <= baseline; uploadAttempt += 1) {
      const positioned = await positionTistoryCaret(page, image);
      if (!positioned) throw new Error(`티스토리 이미지 위치를 찾지 못했습니다: ${basename(image.path)}`);
      let chooser;
      try {
        await page.locator('#mceu_0-open').click();
        const chooserPromise = page.waitForEvent('filechooser', {timeout: 5_000});
        await page.locator('#attach-image').click();
        chooser = await chooserPromise;
      } catch {
        const button = page.locator('button, [role="button"], label').filter({hasText: /사진|이미지|첨부/}).first();
        const chooserPromise = page.waitForEvent('filechooser', {timeout: 5_000});
        await button.click();
        chooser = await chooserPromise;
      }
      await chooser.setFiles(image.path);
      for (let verifyAttempt = 0; verifyAttempt < 30 && count <= baseline; verifyAttempt += 1) {
        await sleep(500);
        count = await tistoryImageCount(page);
      }
      if (count <= baseline && uploadAttempt < 3) {
        await page.keyboard.press('Escape').catch(() => {});
        await sleep(700);
      }
    }
    if (count <= baseline) throw new Error(`티스토리 이미지 업로드를 확인하지 못했습니다: ${basename(image.path)}`);
    uploaded += 1;
    const placement = await page.evaluate((fileName) => {
      const frame = [...document.querySelectorAll('iframe')].find((item) => {
        try {
          return Boolean(item.contentDocument?.body?.isContentEditable);
        } catch {
          return false;
        }
      });
      const body = frame?.contentDocument?.body;
      const onlyName = (value) => String(value || '').split(/[\\/]/).pop();
      const marker = [...(body?.querySelectorAll('.blogflow-image-marker') || [])]
        .find((item) => onlyName(item.getAttribute('data-blogflow-file')) === fileName);
      const caret = body?.querySelector(`[data-blogflow-upload-caret="${CSS.escape(fileName)}"]`);
      const figures = body ? [...body.querySelectorAll('figure[data-ke-type="image"], figure.imageblock')] : [];
      const standaloneImages = body ? [...body.querySelectorAll('img[data-origin-width], img[src*="daumcdn"], img[src*="kakaocdn"]')]
        .filter((item) => !item.closest('figure[data-ke-type="image"], figure.imageblock')) : [];
      const nodes = [...figures, ...standaloneImages];
      let knownSources = [];
      try {
        knownSources = JSON.parse(
          (caret || marker)?.getAttribute('data-blogflow-known-sources') || '[]',
        );
      } catch {}
      const nodeSource = (node) => {
        const image = node.matches?.('img') ? node : node.querySelector?.('img');
        return String(image?.currentSrc || image?.src || '');
      };
      const anchor = caret || marker;
      const adjacentImage = caret?.previousElementSibling?.matches?.(
        'figure[data-ke-type="image"], figure.imageblock, img',
      ) ? caret.previousElementSibling : null;
      const newNode = nodes.find((item) => {
        const source = nodeSource(item);
        return source && !knownSources.includes(source);
      }) || nodes.find((item) => !item.hasAttribute('data-blogflow-upload-known'))
        || adjacentImage
        || nodes.at(-1);
      if (newNode && anchor && newNode !== anchor.previousElementSibling) {
        anchor.insertAdjacentElement('beforebegin', newNode);
      }
      if (newNode) newNode.setAttribute('data-blogflow-file', fileName);
      newNode?.setAttribute('data-blogflow-upload-known', '1');
      marker?.remove();
      caret?.remove();
      return {
        anchored: Boolean(newNode && anchor),
        newNodeFound: Boolean(newNode),
        markerFound: Boolean(marker),
        caretFound: Boolean(caret),
      };
    }, basename(image.path));
    if (!placement.anchored) {
      throw new Error(`티스토리 사진을 지정한 본문 위치로 배치하지 못했습니다: ${basename(image.path)}`);
    }
    await reportProgress(
      transfer,
      'editor_images',
      `티스토리 이미지 ${uploaded}/${images.length}장 업로드·위치 확인`,
      92 + Math.min(3, Math.round((uploaded / Math.max(1, images.length)) * 3)),
      '',
      {uploadedImageCount: uploaded, expectedImageCount: images.length},
    );
  }
  const representativeSelected = images.length
    ? await ensureTistoryRepresentative(page)
    : false;
  const layoutAudit = await page.evaluate(({alternatives, placements}) => {
    const editor = window.tinymce?.activeEditor;
    const body = editor?.getBody?.();
    if (!editor || !body) return;
    const normalize = (value) => String(value || '')
      .replace(/[\u200B-\u200D\uFEFF]/g, '')
      .replace(/\s+/g, ' ')
      .trim();
    const onlyName = (value) => String(value || '').split(/[\\/]/).pop();
    const imageSelector = 'figure[data-ke-type="image"], figure.imageblock, img[data-origin-width], img[src*="daumcdn"], img[src*="kakaocdn"]';
    const placedImageNodes = [...body.querySelectorAll(imageSelector)]
      .filter((item) => !item.matches('img') || !item.closest('figure[data-ke-type="image"], figure.imageblock'));
    const substantialParagraphs = [...body.querySelectorAll('p')].filter((paragraph) => {
      const text = normalize(paragraph.textContent);
      return text.length >= 40
        && !paragraph.closest('figure,table,blockquote,li')
        && !paragraph.classList.contains('bl-studio-editorial-note')
        && !text.startsWith('건강·의약품 정보는 개인 진료를 대신하지 않으며');
    });
    const claimedParagraphs = new Set();
    placements.forEach((placement, index) => {
      const fileName = onlyName(placement.fileName);
      const imageNode = placedImageNodes.find((item) => onlyName(item.getAttribute('data-blogflow-file')) === fileName);
      if (!imageNode) return;
      if (placement.representative) {
        const firstContent = [...body.children].find((item) => item !== imageNode);
        if (firstContent) firstContent.insertAdjacentElement('beforebegin', imageNode);
        return;
      }
      const headings = [...body.querySelectorAll('h2,h3,h4')];
      const heading = headings.find((item) => normalize(item.textContent) === normalize(placement.targetText));
      let paragraph = null;
      if (heading) {
        let cursor = heading.nextElementSibling;
        while (cursor && !cursor.matches('h2,h3,h4')) {
          if (cursor.matches('p') && substantialParagraphs.includes(cursor) && !claimedParagraphs.has(cursor)) {
            paragraph = cursor;
            break;
          }
          cursor = cursor.nextElementSibling;
        }
      }
      if (!paragraph && substantialParagraphs.length) {
        const inlineCount = Math.max(1, placements.filter((item) => !item.representative).length);
        const inlineIndex = placements.slice(0, index + 1).filter((item) => !item.representative).length;
        const preferredIndex = Math.min(
          substantialParagraphs.length - 1,
          Math.max(0, Math.ceil((inlineIndex * substantialParagraphs.length) / (inlineCount + 1)) - 1),
        );
        paragraph = substantialParagraphs[preferredIndex];
        if (claimedParagraphs.has(paragraph)) {
          paragraph = substantialParagraphs.find((item) => !claimedParagraphs.has(item)) || paragraph;
        }
      }
      if (paragraph) {
        paragraph.insertAdjacentElement('afterend', imageNode);
        claimedParagraphs.add(paragraph);
      }
    });
    const images = [...body.querySelectorAll('figure[data-ke-type="image"] img, img[data-origin-width], img[src*="daumcdn"], img[src*="kakaocdn"]')];
    images.forEach((image, index) => {
      if (alternatives[index]) image.setAttribute('alt', alternatives[index]);
      image.style.display = 'block';
      image.style.maxWidth = '100%';
      image.style.height = 'auto';
      image.style.margin = '0 auto';
    });
    body.querySelectorAll('figure[data-ke-type="image"], figure.imageblock').forEach((figure) => {
      figure.style.maxWidth = '720px';
      figure.style.margin = '38px auto 42px';
      figure.style.textAlign = 'center';
      figure.style.clear = 'both';
      figure.querySelectorAll('figcaption').forEach((caption) => {
        caption.style.marginTop = '10px';
        caption.style.fontSize = '13px';
        caption.style.lineHeight = '1.6';
        caption.style.color = '#6b7280';
        caption.style.textAlign = 'center';
      });
    });
    body.querySelectorAll('p').forEach((paragraph) => {
      if (paragraph.closest('figure,table,blockquote,li')) return;
      const paragraphText = String(paragraph.innerText || paragraph.textContent || '')
        .replace(/\s+/g, ' ').trim();
      const isEditorialNote = paragraph.classList.contains('bl-studio-editorial-note')
        || paragraphText.startsWith('건강·의약품 정보는 개인 진료를 대신하지 않으며');
      const isClosingGuidance = paragraphText.includes('공식 원문')
        && paragraphText.includes('의료진')
        && (paragraphText.includes('기준') || paragraphText.includes('판단'));
      if (isEditorialNote) {
        paragraph.style.maxWidth = '620px';
        paragraph.style.setProperty('margin', '42px auto 30px', 'important');
        paragraph.style.setProperty('padding-top', '20px', 'important');
        paragraph.style.setProperty('padding-bottom', '4px', 'important');
        paragraph.style.borderTop = '1px solid #e5e7eb';
        paragraph.style.textAlign = 'left';
        paragraph.style.fontSize = '13px';
        paragraph.style.color = '#666';
        paragraph.style.lineHeight = '1.75';
        paragraph.style.wordBreak = 'keep-all';
        return;
      }
      if (isClosingGuidance) {
        paragraph.style.maxWidth = '620px';
        paragraph.style.setProperty('margin', '38px auto 30px', 'important');
        paragraph.style.setProperty('padding-bottom', '4px', 'important');
        paragraph.style.textAlign = 'left';
        paragraph.style.fontSize = '16px';
        paragraph.style.lineHeight = '1.8';
        paragraph.style.wordBreak = 'keep-all';
        return;
      }
      paragraph.style.maxWidth = '620px';
      paragraph.style.setProperty('margin', '0 auto 28px', 'important');
      paragraph.style.setProperty('padding-bottom', '4px', 'important');
      paragraph.style.textAlign = 'left';
      paragraph.style.fontSize = '16px';
      paragraph.style.lineHeight = '1.9';
      paragraph.style.letterSpacing = '.01em';
      paragraph.style.wordBreak = 'keep-all';
      paragraph.style.overflowWrap = 'anywhere';
    });
    body.querySelectorAll('h2,h3,h4').forEach((heading) => {
      heading.style.maxWidth = '620px';
      heading.style.marginLeft = 'auto';
      heading.style.marginRight = 'auto';
      heading.style.textAlign = 'left';
      heading.style.wordBreak = 'keep-all';
    });
    body.querySelectorAll('.blogflow-image-marker, [data-blogflow-upload-caret]').forEach((item) => item.remove());
    body.querySelectorAll('[data-blogflow-upload-known]').forEach((item) => item.removeAttribute('data-blogflow-upload-known'));
    editor.fire('input');
    editor.fire('change');
    editor.save?.();
    const outline = [...body.querySelectorAll('h2,h3,h4,p,figure[data-ke-type="image"],figure.imageblock')];
    const imageNodes = outline.filter((item) => item.matches('figure[data-ke-type="image"],figure.imageblock'));
    const readableParagraphs = [...body.querySelectorAll('p')].filter((paragraph) => (
      String(paragraph.textContent || '').trim()
      && !paragraph.closest('figure,table,blockquote,li')
      && !paragraph.classList.contains('bl-studio-editorial-note')
    ));
    const paragraphSpacingViolations = readableParagraphs.filter((paragraph) => {
      const style = getComputedStyle(paragraph);
      return (parseFloat(style.marginBottom) || 0) + (parseFloat(style.paddingBottom) || 0) < 28;
    }).length;
    return {
      imageCount: imageNodes.length,
      readableParagraphCount: readableParagraphs.length,
      paragraphSpacingViolations,
      images: imageNodes.map((imageNode, imageIndex) => {
        const outlineIndex = outline.indexOf(imageNode);
        const previousImage = imageIndex > 0 ? imageNodes[imageIndex - 1] : null;
        const previousImageIndex = previousImage ? outline.indexOf(previousImage) : -1;
        const preceding = outline.slice(0, outlineIndex);
        const heading = [...preceding].reverse().find((item) => item.matches('h2,h3,h4'));
        const paragraphsSincePreviousImage = outline
          .slice(previousImageIndex + 1, outlineIndex)
          .filter((item) => item.matches('p') && String(item.textContent || '').trim())
          .length;
        const image = imageNode.querySelector('img');
        return {
          order: imageIndex + 1,
          heading: String(heading?.textContent || '').replace(/\s+/g, ' ').trim(),
          paragraphsSincePreviousImage,
          alt: String(image?.getAttribute('alt') || ''),
        };
      }),
    };
  }, {
    alternatives: images.map((item) => item.alt),
    placements: images.map((item) => ({
      fileName: basename(item.path),
      targetText: item.targetText,
      representative: item.representative,
    })),
  });
  const crowdedImages = (layoutAudit?.images || [])
    .slice(2)
    .filter((item) => Number(item.paragraphsSincePreviousImage || 0) < 1);
  if (crowdedImages.length) {
    throw new Error('티스토리 본문 이미지 사이에 문단이 없어 배치를 중단했습니다.');
  }
  if (Number(layoutAudit?.readableParagraphCount || 0) > 1 && Number(layoutAudit?.paragraphSpacingViolations || 0) > 0) {
    throw new Error(`티스토리 본문 문단 간격 검증 실패 (${layoutAudit.paragraphSpacingViolations}개 문단)`);
  }
  if (uploaded !== images.length || Number(layoutAudit?.imageCount || 0) < images.length) {
    throw new Error(`티스토리 이미지 계약 검증 실패 (${uploaded}/${images.length}장 업로드)`);
  }
  if (images.some((item) => item.representative) && !representativeSelected) {
    throw new Error('티스토리 대표 이미지 계약 검증 실패');
  }
  const category = await ensureTistoryCategory(page, transfer.category);
  if (category.required && !category.selected) {
    throw new Error(`티스토리 카테고리 '${String(transfer.category || '')}' 선택을 확인하지 못했습니다.`);
  }
  await reportProgress(
    transfer,
    'editor_media',
    `티스토리 이미지 ${uploaded}장·대표사진 확인 완료`,
    97,
    '',
    {uploadedImageCount: uploaded, representativeSelected, category},
  );
  const packageAudit = await verifyEditorPackageDom(page, 'tistory', transfer);
  if (!packageAudit.passed) {
    throw new Error(`티스토리 에디터 계약 검증 실패: ${packageAudit.failures.join(', ')}`);
  }
  await reportProgress(
    transfer,
    'metadata_ready',
    '티스토리 제목·본문·이미지·FAQ·관련 글 계약 확인 완료',
    99,
    '',
    {packageAudit},
  );
  await reportProgress(
    transfer,
    'review_ready',
    `티스토리 입력 완료 · 이미지 ${uploaded}장 · 대표사진 ${representativeSelected ? '확인' : '없음'} · 사용자 검토 대기`,
    100,
  );
  return {uploaded, bodyLength: result.bodyLength, layoutAudit, representativeSelected, packageAudit};
}

async function ensureTistoryRepresentative(page) {
  for (let attempt = 0; attempt < 20; attempt += 1) {
    const state = await page.evaluate(() => {
      const editor = window.tinymce?.get?.('editor-tistory') || window.tinymce?.activeEditor;
      const image = editor?.getBody?.()?.querySelector(
        'figure[data-ke-type="image"] img, img[data-origin-width], img[src*="daumcdn"], img[src*="kakaocdn"]',
      );
      if (!editor || !image) return {ready: false, verified: false};
      const source = String(image.currentSrc || image.src || '');
      const uploaded = /^(?:https?:)?\/\//i.test(source) && !/^(?:blob|data):/i.test(source);
      if (!uploaded) return {ready: false, verified: false};
      editor.selection.select(image);
      image.dispatchEvent(new MouseEvent('mousedown', {bubbles: true, cancelable: true}));
      image.dispatchEvent(new MouseEvent('mouseup', {bubbles: true, cancelable: true}));
      image.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true}));
      editor.fire('click', {target: image});
      editor.nodeChanged({selectionChange: true});
      editor.focus();
      const representative = String(editor?._getkRepresentationImageUrl?.() || '');
      return {
        ready: true,
        verified: Boolean(representative && representative === source),
      };
    });
    if (state?.verified) return true;
    if (!state?.ready) {
      await sleep(400);
      continue;
    }
    await sleep(250);
    const clicked = await page.evaluate(() => {
      const button = document.querySelector('.mce-represent-image-btn');
      if (!button) return false;
      if (!button.classList.contains('active')) button.click();
      return true;
    });
    if (!clicked) {
      await sleep(400);
      continue;
    }
    for (let verifyAttempt = 0; verifyAttempt < 8; verifyAttempt += 1) {
      await sleep(350);
      const verified = await page.evaluate(() => {
        const editor = window.tinymce?.get?.('editor-tistory') || window.tinymce?.activeEditor;
        const image = editor?.getBody?.()?.querySelector(
          'figure[data-ke-type="image"] img, img[data-origin-width], img[src*="daumcdn"], img[src*="kakaocdn"]',
        );
        const source = String(image?.currentSrc || image?.src || '');
        const representative = String(editor?._getkRepresentationImageUrl?.() || '');
        const button = document.querySelector('.mce-represent-image-btn');
        return Boolean(
          source
          && ((representative && representative === source) || button?.classList?.contains('active')),
        );
      });
      if (verified) return true;
    }
  }
  throw new Error('티스토리 대표 이미지 지정을 확인하지 못했습니다.');
}

async function tistoryImageCount(page) {
  return page.evaluate(() => {
    const frame = [...document.querySelectorAll('iframe')].find((item) => {
      try {
        return Boolean(item.contentDocument?.body?.isContentEditable);
      } catch {
        return false;
      }
    });
    const body = frame?.contentDocument?.body;
    return body ? body.querySelectorAll('figure[data-ke-type="image"], figure.imageblock, img[data-origin-width], img[src*="daumcdn"], img[src*="kakaocdn"]').length : 0;
  });
}

async function positionTistoryCaret(page, image) {
  return page.evaluate(({targetText, fileName}) => {
    const normalize = (value) => String(value || '')
      .replace(/[\u200B-\u200D\uFEFF]/g, '')
      .replace(/\s+/g, ' ')
      .trim();
    const frame = [...document.querySelectorAll('iframe')].find((item) => {
      try {
        return Boolean(item.contentDocument?.body?.isContentEditable);
      } catch {
        return false;
      }
    });
    const body = frame?.contentDocument?.body;
    if (!body) return false;
    const knownFigures = [...body.querySelectorAll('figure[data-ke-type="image"], figure.imageblock')];
    const knownStandaloneImages = [...body.querySelectorAll('img[data-origin-width], img[src*="daumcdn"], img[src*="kakaocdn"]')]
      .filter((item) => !item.closest('figure[data-ke-type="image"], figure.imageblock'));
    knownFigures.forEach((item) => item.setAttribute('data-blogflow-upload-known', '1'));
    knownStandaloneImages.forEach((item) => item.setAttribute('data-blogflow-upload-known', '1'));
    const onlyName = (value) => String(value || '').split(/[\\/]/).pop();
    const marker = [...body.querySelectorAll('.blogflow-image-marker')]
      .find((item) => onlyName(item.getAttribute('data-blogflow-file')) === fileName);
    body.querySelectorAll(`[data-blogflow-upload-caret="${CSS.escape(fileName)}"]`).forEach((item) => item.remove());
    const heading = [...body.querySelectorAll('h2,h3,h4')]
      .find((item) => normalize(item.textContent) === normalize(targetText));
    const target = marker || (targetText === '__BLOGFLOW_TOP__' ? body.firstElementChild : null) || heading || body.lastElementChild;
    if (!target) return false;
    const documentValue = frame?.contentDocument || document;
    const selection = frame?.contentWindow?.getSelection?.() || window.getSelection();
    const range = documentValue.createRange();
    if (marker) {
      const caret = documentValue.createElement('p');
      caret.dataset.blogflowUploadCaret = fileName;
      const knownSources = [
        ...body.querySelectorAll(
          'figure[data-ke-type="image"] img, figure.imageblock img, '
          + 'img[data-origin-width], img[src*="daumcdn"], img[src*="kakaocdn"]',
        ),
      ].map((image) => String(image.currentSrc || image.src || '')).filter(Boolean);
      caret.dataset.blogflowKnownSources = JSON.stringify(knownSources);
      marker.dataset.blogflowKnownSources = JSON.stringify(knownSources);
      caret.textContent = '\u200B';
      marker.insertAdjacentElement('afterend', caret);
      range.selectNodeContents(caret);
      range.collapse(false);
    } else {
      range.selectNodeContents(target);
      range.collapse(targetText === '__BLOGFLOW_TOP__');
    }
    selection.removeAllRanges();
    selection.addRange(range);
    body.focus();
    return true;
  }, {targetText: image.targetText, fileName: basename(image.path)});
}

async function dismissNaverDraftDialog(page) {
  for (let attempt = 0; attempt < 8; attempt += 1) {
    const cancelled = await page.evaluate(() => {
      const popup = [...document.querySelectorAll('.se-popup-alert-confirm')]
        .find((item) => item.offsetParent && /이어서 작성하시겠습니까|작성 중인 글이 있습니다/.test(item.innerText || ''));
      const button = popup?.querySelector('.se-popup-button-cancel');
      if (!button) return false;
      button.click();
      return true;
    }).catch(() => false);
    if (cancelled) await sleep(500);
    else await sleep(180);
  }
}

async function naverBodyText(page) {
  return page.evaluate(() => {
    const isComposerHint = (item) => /^나를 돌아보는 회고,?\s*뜻밖의 발견을 기다립니다\.?\s*#모두의회고$/
      .test(String(item.innerText || item.textContent || '').replace(/\s+/g, ' ').trim());
    const paragraphs = [...new Set(document.querySelectorAll(
      '.se-section-text .se-text-paragraph, .se-body .se-text-paragraph',
    ))].filter((item) => (
      item.getClientRects().length
      && !item.closest('.se-section-documentTitle, .se-documentTitle')
      && !item.closest('.se-placeholder, .__se_placeholder, [class*="placeholder"], [data-placeholder]')
      && !item.closest('[aria-hidden="true"]')
      && !isComposerHint(item)
    ));
    return paragraphs
      .map((item) => String(item.innerText || item.textContent || '').replace(/\s+/g, ' ').trim())
      .filter(Boolean)
      .join(' ')
      .replace(/\s+/g, ' ')
      .trim();
  }).catch(() => '');
}

async function clearNaverEditorBody(page) {
  const paragraphs = page.locator(
    '.se-section-text .se-text-paragraph, .se-body .se-text-paragraph',
  );
  if (!await paragraphs.count()) return false;

  // SmartEditor does not consistently promote a second Ctrl+A from the active
  // text component to the whole document.  In restored autosaves this used to
  // leave one or more components behind and made every retry fail as
  // EDITOR_NOT_CLEAN.  Clear each visible body paragraph from the end instead;
  // reverse order keeps the remaining component indexes stable.
  for (let attempt = 0; attempt < 120; attempt += 1) {
    const candidateIndex = await paragraphs.evaluateAll((items) => {
      for (let index = items.length - 1; index >= 0; index -= 1) {
        const item = items[index];
        const normalizedText = String(item.innerText || item.textContent || '').replace(/\s+/g, ' ').trim();
        if (!item.getClientRects().length) continue;
        if (item.closest('.se-section-documentTitle, .se-documentTitle')) continue;
        if (item.closest('.se-placeholder, .__se_placeholder, [class*="placeholder"], [data-placeholder]')) continue;
        if (item.closest('[aria-hidden="true"]')) continue;
        if (/^나를 돌아보는 회고,?\s*뜻밖의 발견을 기다립니다\.?\s*#모두의회고$/.test(normalizedText)) continue;
        if (!normalizedText) continue;
        return index;
      }
      return -1;
    });
    if (candidateIndex < 0) break;
    const paragraph = paragraphs.nth(candidateIndex);
    await paragraph.click({force: true});
    await page.keyboard.press('Control+A');
    await sleep(40);
    await page.keyboard.press('Backspace');
    await sleep(90);
  }

  await sleep(350);
  return !(await naverBodyText(page));
}

function balancedNaverLines(value, maxChars = 48) {
  const text = String(value || '').replace(/\s+/g, ' ').trim();
  if (!text || text.length <= maxChars) return [text].filter(Boolean);
  const words = text.split(/\s+/).filter(Boolean);
  const lines = [];
  let current = '';
  for (const word of words) {
    const candidate = current ? `${current} ${word}` : word;
    if (current && candidate.length > maxChars) {
      lines.push(current);
      current = word;
    } else {
      current = candidate;
    }
  }
  if (current) lines.push(current);
  if (lines.length > 1 && lines.at(-1).length < 16) {
    const tail = lines.pop();
    const previous = lines.pop();
    const combined = `${previous} ${tail}`;
    const splitAt = combined.lastIndexOf(' ', Math.ceil(combined.length / 2));
    if (splitAt > 0) {
      lines.push(combined.slice(0, splitAt), combined.slice(splitAt + 1));
    } else {
      lines.push(previous, tail);
    }
  }
  return lines;
}

async function removeNaverRelatedLinkUrls(page, urls, initialCardCount) {
  const uniqueUrls = [...new Set(
    (Array.isArray(urls) ? urls : [])
      .map((value) => String(value || '').trim())
      .filter(Boolean),
  )];
  if (!uniqueUrls.length) return;

  const expectedCardCount = Number.isFinite(initialCardCount)
    ? initialCardCount + uniqueUrls.length
    : null;
  if (expectedCardCount !== null) {
    let cardCount = 0;
    for (let attempt = 0; attempt < 40; attempt += 1) {
      cardCount = await page.locator('.se-component.se-oglink').count().catch(() => 0);
      if (cardCount >= expectedCardCount) break;
      await sleep(250);
    }
    if (cardCount < expectedCardCount) {
      throw new Error(`네이버 관련 글 카드 생성 확인에 실패했습니다. (${cardCount}/${expectedCardCount}건)`);
    }
    await sleep(700);
  }

  // SmartEditor selects the complete linked URL on a double click. Match the
  // manual editor action, then remove the two leftover blank lines as well.
  for (const url of [...uniqueUrls].reverse()) {
    const clickPoint = await page.evaluate((target) => {
      const stripInvisible = (value) => String(value || '').replace(/[\u200B-\u200D\uFEFF]/g, '');
      const paragraph = [...document.querySelectorAll('.se-text-paragraph')]
        .filter((element) =>
          !element.closest('.se-component.se-oglink')
          && !element.closest('.se-section-documentTitle, .se-documentTitle')
        )
        .find((element) =>
          stripInvisible(element.innerText || element.textContent || '').trim() === stripInvisible(target)
        );
      if (!paragraph) return null;
      paragraph.scrollIntoView({block: 'center', inline: 'nearest'});
      const range = document.createRange();
      range.selectNodeContents(paragraph);
      const rect = [...range.getClientRects()].filter((item) => item.width > 1 && item.height > 1).at(-1)
        || paragraph.getBoundingClientRect();
      return {x: Math.max(rect.left + 2, rect.right - 2), y: rect.top + rect.height / 2};
    }, url).catch(() => null);
    if (!clickPoint) continue;
    await page.mouse.dblclick(clickPoint.x, clickPoint.y, {delay: 80});
    await sleep(180);
    for (let backspaceCount = 0; backspaceCount < 3; backspaceCount += 1) {
      await page.keyboard.press('Backspace');
      await sleep(260);
      if (expectedCardCount !== null) {
        const cardCount = await page.locator('.se-component.se-oglink').count().catch(() => 0);
        if (cardCount < expectedCardCount) {
          await page.keyboard.press('Control+Z').catch(() => {});
          await sleep(300);
          // The URL line has usually already been removed at this point and
          // the next Backspace only reaches the adjacent preview card. Restore
          // that card and stop trimming this line; the final URL check below
          // still fails closed if the visible URL itself remains.
          break;
        }
      }
    }
  }

  const remainingUrls = await page.evaluate((targets) => {
    const stripInvisible = (value) => String(value || '').replace(/[\u200B-\u200D\uFEFF]/g, '');
    const canonicalTargets = targets.map(stripInvisible);
    const roots = [...document.querySelectorAll('.se-text-paragraph, [contenteditable="true"]')]
      .filter((element, index, items) =>
        items.indexOf(element) === index
        && !element.closest('.se-component.se-oglink')
        && !element.closest('.se-section-documentTitle, .se-documentTitle')
      );
    return roots
      .map((element) => stripInvisible(element.innerText || element.textContent || '').trim())
      .filter((text) => canonicalTargets.some((target) => text.includes(target)));
  }, uniqueUrls).catch(() => []);
  if (remainingUrls.length) {
    throw new Error(`네이버 관련 글 원문 URL 정리에 실패했습니다. (${remainingUrls.length}건)`);
  }
}

async function focusNaverDocumentEnd(page) {
  const target = page.locator('.se-section-text .se-text-paragraph').last();
  if (!await target.count()) throw new Error('네이버 링크 카드 뒤 새 문단을 만들지 못했습니다.');
  await target.click();
  await target.evaluate((element) => {
    const selection = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(element);
    range.collapse(false);
    selection.removeAllRanges();
    selection.addRange(range);
    element.focus();
  });
  await page.keyboard.press('Control+End');
  await page.keyboard.press('Enter');
  await sleep(180);
}

async function verifyNaverRelatedLinkLayout(page, urls, disclaimer, requireDisclaimerAfterCards) {
  const uniqueUrls = [...new Set(
    (Array.isArray(urls) ? urls : [])
      .map((value) => String(value || '').trim())
      .filter(Boolean),
  )];
  const expectedDisclaimer = String(disclaimer || '').replace(/\s+/g, ' ').trim();
  const result = await page.evaluate(({targets, expected, requireAfter}) => {
    const stripInvisible = (value) => String(value || '').replace(/[\u200B-\u200D\uFEFF]/g, '');
    const normalize = (value) => stripInvisible(value).replace(/\s+/g, ' ').trim();
    const canonicalTargets = targets.map(stripInvisible);
    const paragraphs = [...document.querySelectorAll('.se-text-paragraph')]
      .filter((paragraph) =>
        !paragraph.closest('.se-component.se-oglink')
        && !paragraph.closest('.se-section-documentTitle, .se-documentTitle')
      );
    const rawUrlParagraphs = paragraphs
      .map((paragraph) => normalize(paragraph.innerText || paragraph.textContent || ''))
      .filter((text) => canonicalTargets.some((target) => text.includes(target)));
    const disclaimerParagraphs = expected
      ? paragraphs.filter((paragraph) => normalize(paragraph.innerText || paragraph.textContent || '') === expected)
      : [];
    const cards = [...document.querySelectorAll('.se-component.se-oglink')];
    let disclaimerAfterCards = true;
    if (requireAfter && cards.length && disclaimerParagraphs.length === 1) {
      const disclaimerComponent = disclaimerParagraphs[0].closest('.se-component') || disclaimerParagraphs[0];
      const lastCard = cards.at(-1);
      disclaimerAfterCards = Boolean(
        lastCard.compareDocumentPosition(disclaimerComponent) & Node.DOCUMENT_POSITION_FOLLOWING
      );
    }
    return {
      rawUrlParagraphs,
      cardCount: cards.length,
      disclaimerCount: disclaimerParagraphs.length,
      disclaimerAfterCards,
    };
  }, {targets: uniqueUrls, expected: expectedDisclaimer, requireAfter: Boolean(requireDisclaimerAfterCards)});
  if (result.rawUrlParagraphs.length) {
    throw new Error(`네이버 관련 글 원문 URL 정리에 실패했습니다. (${result.rawUrlParagraphs.length}건)`);
  }
  if (uniqueUrls.length && result.cardCount < uniqueUrls.length) {
    throw new Error(`네이버 관련 글 카드 생성 확인에 실패했습니다. (${result.cardCount}/${uniqueUrls.length}건)`);
  }
  if (expectedDisclaimer && result.disclaimerCount !== 1) {
    throw new Error(`네이버 건강 안내문 독립 문단 확인에 실패했습니다. (${result.disclaimerCount}건)`);
  }
  if (expectedDisclaimer && requireDisclaimerAfterCards && !result.disclaimerAfterCards) {
    throw new Error('네이버 건강 안내문이 관련 글 카드 아래에 배치되지 않았습니다.');
  }
}

async function insertNaverNativeTable(page, block) {
  const plainCell = (value) => String(value || '')
    .replace(/\[([^\]]+)\]\([^\s)]+\)/g, '$1')
    .replace(/[*_`]/g, '')
    .replace(/\s+/g, ' ')
    .trim();
  const columns = (Array.isArray(block?.columns) ? block.columns : []).map(plainCell);
  const rows = (Array.isArray(block?.rows) ? block.rows : [])
    .map((row) => (Array.isArray(row) ? row : []).map(plainCell));
  const matrix = [columns, ...rows].filter((row) => row.length);
  if (!matrix.length) throw new Error('네이버 표 데이터가 비어 있습니다.');
  const wantedRows = matrix.length;
  const wantedColumns = Math.max(...matrix.map((row) => row.length));
  const normalizedMatrix = matrix.map((row) => [
    ...row,
    ...Array(Math.max(0, wantedColumns - row.length)).fill(''),
  ]);
  const baselineIds = await page.evaluate(() => [
    ...document.querySelectorAll('.se-component.se-table'),
  ].map((item) => item.id).filter(Boolean));
  const toolbar = page.locator([
    '.se-table-toolbar-button[data-name="table"]',
    'button[data-group="documentToolbar"][data-name="table"]',
    '.se-insert-menu-button-table',
  ].join(', ')).filter({visible: true}).first();
  if (!await toolbar.count()) throw new Error('네이버 표 삽입 버튼을 찾지 못했습니다.');
  await toolbar.click();
  await sleep(300);
  let tableId = '';
  for (let attempt = 0; attempt < 20 && !tableId; attempt += 1) {
    tableId = await page.evaluate((knownIds) => {
      const known = new Set(knownIds);
      return [...document.querySelectorAll('.se-component.se-table')]
        .find((item) => !known.has(item.id))?.id || '';
    }, baselineIds);
    if (!tableId) await sleep(150);
  }
  if (!tableId) throw new Error('네이버 표 컴포넌트 생성을 확인하지 못했습니다.');

  const clickTable = async () => page.evaluate((id) => {
    const table = document.getElementById(id);
    if (!table) return false;
    table.scrollIntoView({block: 'center', inline: 'nearest'});
    (table.querySelector('td .se-text-paragraph') || table.querySelector('table') || table).click();
    return true;
  }, tableId);
  await clickTable();
  await sleep(120);

  const tableDimensions = () => page.evaluate((id) => {
    const table = document.getElementById(id);
    const rows = [...(table?.querySelectorAll('tr') || [])];
    return {
      rows: rows.length,
      columns: rows.reduce(
        (maximum, row) => Math.max(maximum, row.querySelectorAll('td, th').length),
        0,
      ),
    };
  }, tableId);
  const growTable = async (axis, wanted) => {
    let dimensions = await tableDimensions();
    for (let attempt = 0; dimensions[axis] < wanted && attempt < 15; attempt += 1) {
      const previous = dimensions[axis];
      const added = await page.evaluate(({id, direction}) => {
        const table = document.getElementById(id);
        const rows = [...(table?.querySelectorAll('tr') || [])];
        if (!table || !rows.length) return false;
        const targetCell = direction === 'rows'
          ? rows.at(-1)?.querySelector('td, th')
          : [...rows[0].querySelectorAll('td, th')].at(-1);
        (targetCell?.querySelector('.se-text-paragraph') || targetCell)?.click();
        const selector = direction === 'rows'
          ? '.se-cell-controlbar-row .se-cell-add-button'
          : '.se-cell-controlbar-column .se-cell-add-button';
        const button = [...table.querySelectorAll(selector)].at(-1);
        if (!button) return false;
        button.click();
        return true;
      }, {id: tableId, direction: axis});
      if (!added) throw new Error(`네이버 표 ${axis === 'rows' ? '행' : '열'} 추가 버튼을 찾지 못했습니다.`);
      await sleep(260);
      dimensions = await tableDimensions();
      if (dimensions[axis] <= previous) {
        await clickTable();
        await sleep(180);
      }
    }
    if (dimensions[axis] < wanted) {
      throw new Error(
        `네이버 표 ${axis === 'rows' ? '행' : '열'} 확장 실패 (${dimensions[axis]}/${wanted})`,
      );
    }
  };
  await growTable('rows', wantedRows);
  await growTable('columns', wantedColumns);

  const availableCells = await page.evaluate((id) => (
    document.getElementById(id)?.querySelectorAll('td .se-text-paragraph').length || 0
  ), tableId);
  if (availableCells < wantedRows * wantedColumns) {
    throw new Error(`네이버 표 크기 확인 실패 (${availableCells}/${wantedRows * wantedColumns}셀)`);
  }
  const values = normalizedMatrix.flat();
  for (let index = 0; index < values.length; index += 1) {
    const cell = page.locator(`#${tableId} td .se-text-paragraph`).nth(index);
    await cell.scrollIntoViewIfNeeded();
    await cell.click();
    if (values[index]) await page.keyboard.insertText(values[index]);
    await sleep(35);
  }

  await clickTable();
  const headerSelected = await page.evaluate((id) => {
    const table = document.getElementById(id);
    const button = table?.querySelector('.se-cell-controlbar-row .se-cell-select-button');
    if (!button) return false;
    button.click();
    return true;
  }, tableId);
  if (headerSelected) {
    await sleep(80);
    const bold = page.locator('button[data-name="bold"]:visible').first();
    if (await bold.count()) await bold.click().catch(() => {});
  }

  const focusTrailingParagraph = () => page.evaluate((id) => {
    const table = document.getElementById(id);
    if (!table) return false;
    const paragraphs = [...document.querySelectorAll(
      '.se-section-text .se-text-paragraph, .se-body .se-text-paragraph',
    )].filter((item) => (
      !table.contains(item)
      && !item.closest('.se-section-documentTitle, .se-documentTitle')
      && item.getClientRects().length
    ));
    const paragraph = paragraphs.find((item) => (
      Boolean(table.compareDocumentPosition(item) & Node.DOCUMENT_POSITION_FOLLOWING)
    ));
    if (!paragraph) return false;
    paragraph.scrollIntoView({block: 'center', inline: 'nearest'});
    paragraph.click();
    paragraph.focus?.();
    const selection = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(paragraph);
    range.collapse(false);
    selection?.removeAllRanges();
    selection?.addRange(range);
    return true;
  }, tableId);
  let focusedTrailing = await focusTrailingParagraph();
  if (!focusedTrailing) {
    const bottom = page.locator('.se-canvas-bottom-button:visible').first();
    if (await bottom.count()) {
      await bottom.click();
      await sleep(150);
      focusedTrailing = await focusTrailingParagraph();
    }
  }
  if (!focusedTrailing) throw new Error('네이버 표 뒤 본문 입력 위치를 만들지 못했습니다.');
  await sleep(100);

  const audit = await page.evaluate(({id, expected}) => {
    const normalize = (value) => String(value || '').replace(/\s+/g, ' ').trim();
    const table = document.getElementById(id);
    const observed = [...(table?.querySelectorAll('td .se-text-paragraph') || [])]
      .slice(0, expected.length)
      .map((item) => normalize(item.innerText || item.textContent));
    return {
      cellCount: table?.querySelectorAll('td .se-text-paragraph').length || 0,
      valuesMatch: expected.every((value, index) => normalize(value) === observed[index]),
    };
  }, {id: tableId, expected: values});
  if (!audit.valuesMatch) throw new Error('네이버 표 셀 내용 검증에 실패했습니다.');
  return {ok: true, tableId, rows: wantedRows, columns: wantedColumns, cellCount: audit.cellCount};
}

async function injectNaver(page, transfer) {
  await reportProgress(transfer, 'editor_body', '네이버 제목·본문 입력 중', 89);
  await dismissNaverDraftDialog(page);
  const blocks = (Array.isArray(transfer.blocks) ? transfer.blocks : [])
    .filter((item) => item && (String(item.text || '').trim() || item.kind === 'table') && item.kind !== 'separator');
  const expectedLength = blocks.reduce(
    (total, item) => total + (item.kind === 'related_links' ? 0 : String(item.text || '').replace(/\s+/g, ' ').trim().length),
    0,
  );
  const title = page.locator(
    '.se-section-documentTitle .se-text-paragraph, .se-documentTitle .se-text-paragraph, '
    + '.se-section-documentTitle [contenteditable="true"], .se-documentTitle [contenteditable="true"], '
    + '[contenteditable="true"][data-placeholder*="제목"]',
  ).first();
  let body = page.locator(
    '.se-section-text [contenteditable="true"]:not([aria-hidden="true"])',
  ).first();
  if (!await body.count()) {
    body = page.locator(
      '.se-section-text .se-text-paragraph:not(.se-placeholder):not(.__se_placeholder)',
    ).first();
  }
  if (!await body.count()) throw new Error('네이버 본문 입력 영역을 찾지 못했습니다.');
  const existing = await naverBodyText(page);
  const normalizedExisting = String(existing || '').replace(/\s+/g, ' ').trim();
  const resumeMarkers = blocks
    .filter((item) => !['related_links', 'table'].includes(item.kind))
    .map((item) => String(item.text || '').replace(/\s+/g, ' ').trim())
    .filter((value) => value.length >= 24)
    .map((value) => value.slice(0, Math.min(54, value.length)))
    .slice(0, 8);
  const matchedResumeMarkers = resumeMarkers.filter((marker) => normalizedExisting.includes(marker)).length;
  const resumeExistingDocument = Boolean(
    normalizedExisting
    && expectedLength > 120
    && resumeMarkers.length > 0
    && normalizedExisting.length >= expectedLength * 0.62
    && matchedResumeMarkers >= Math.min(3, resumeMarkers.length),
  );
  if (existing && !resumeExistingDocument && !await clearNaverEditorBody(page)) {
    throw new Error('네이버 본문에 기존 내용이 있습니다.');
  }
  if (!resumeExistingDocument && await title.count()) {
    await title.click();
    await page.keyboard.press('Control+A');
    await page.keyboard.insertText(String(transfer.title || ''));
  }
  if (!resumeExistingDocument) await body.click();
  await page.context().grantPermissions(
    ['clipboard-read', 'clipboard-write'],
    {origin: 'https://blog.naver.com'},
  ).catch(() => {});
  const allRelatedUrls = blocks
    .filter((item) => item.kind === 'related_links' && Array.isArray(item.links))
    .flatMap((item) => item.links)
    .map((link) => String(link?.url || '').trim())
    .filter(Boolean);
  const disclaimerBlockIndex = blocks.findIndex((item) =>
    String(item.text || '').replace(/\s+/g, ' ').trim()
      .startsWith('건강·의약품 정보는 개인 진료를 대신하지 않으며')
  );
  const relatedBlockIndex = blocks.findIndex((item) => item.kind === 'related_links');
  const expectedDisclaimer = disclaimerBlockIndex >= 0
    ? String(blocks[disclaimerBlockIndex].text || '').replace(/\s+/g, ' ').trim()
    : '';
  let nativeTables = resumeExistingDocument
    ? await page.locator('.se-component.se-table').count().catch(() => 0)
    : 0;
  for (const block of resumeExistingDocument ? [] : blocks) {
    if (block.kind === 'table') {
      await insertNaverNativeTable(page, block);
      nativeTables += 1;
      continue;
    }
    if (block.kind === 'related_links' && Array.isArray(block.links) && block.links.length) {
      const initialCardCount = await page.locator('.se-component.se-oglink').count().catch(() => 0);
      const relatedUrls = [];
      for (const link of block.links) {
        const url = String(link?.url || '').trim();
        if (!url) continue;
        relatedUrls.push(url);
        let pasted = false;
        try {
          await page.evaluate(async (value) => navigator.clipboard.writeText(value), url);
          await page.keyboard.press('Control+V');
          pasted = true;
        } catch {
          await page.keyboard.insertText(url);
        }
        await sleep(pasted ? 1300 : 250);
        await page.keyboard.press('Enter');
        await sleep(pasted ? 1600 : 300);
      }
      await page.keyboard.press('Enter');
      await sleep(100);
      await removeNaverRelatedLinkUrls(page, relatedUrls, initialCardCount);
      await focusNaverDocumentEnd(page);
      continue;
    }
    const lines = block.kind === 'editorial_note'
      ? [String(block.text || '').replace(/\s+/g, ' ').trim()].filter(Boolean)
      : block.kind === 'list'
      ? String(block.text || '').split(/\r?\n/).map((item) => item.replace(/^[•·]\s*/, '').trim()).filter(Boolean)
      : block.kind === 'heading'
        ? [String(block.text || '').replace(/\s+/g, ' ').trim()].filter(Boolean)
        : balancedNaverLines(block.text);
    for (let lineIndex = 0; lineIndex < lines.length; lineIndex += 1) {
      await page.keyboard.insertText(lines[lineIndex]);
      await sleep(45);
      const isSoftBreak = block.kind !== 'list' && block.kind !== 'heading' && lineIndex < lines.length - 1;
      await page.keyboard.press(isSoftBreak ? 'Shift+Enter' : 'Enter');
      await sleep(55);
    }
    await page.keyboard.press('Enter');
    await sleep(55);
  }
  await sleep(1200);
  await removeNaverRelatedLinkUrls(page, allRelatedUrls);
  await verifyNaverRelatedLinkLayout(
    page,
    allRelatedUrls,
    expectedDisclaimer,
    disclaimerBlockIndex > relatedBlockIndex && relatedBlockIndex >= 0,
  );
  const actual = await naverBodyText(page);
  const actualLength = actual.length;
  if (expectedLength > 120 && actualLength < expectedLength * 0.62) {
    throw new Error(`네이버 본문 입력 확인 실패 (${actualLength}/${expectedLength}자)`);
  }
  await reportProgress(transfer, 'editor_content', '네이버 제목·본문 입력 확인 완료', 92);
  const formatting = await applyNaverNativeFormatting(page, blocks);
  await reportProgress(
    transfer,
    'editor_formatting',
    `네이버 소제목 ${formatting.headings}개 · 표 ${nativeTables}개 · 본문 왼쪽 정렬 ${formatting.leftAligned}개 적용`,
    94,
  );
  const images = transferImages(transfer);
  let uploaded = 0;
  let aiDisclosures = 0;
  let representativeSelected = false;
  const imagePlacements = [];
  for (const image of images) {
    const baselineIds = await page.evaluate(() => [
      ...document.querySelectorAll('.se-component.se-image'),
    ].map((item) => item.id).filter(Boolean));
    const baseline = await page.locator('.se-component.se-image').count();
    await uploadNaverImage(page, image);
    let count = baseline;
    for (let attempt = 0; attempt < 40 && count <= baseline; attempt += 1) {
      await sleep(500);
      count = await page.locator('.se-component.se-image').count();
    }
    if (count <= baseline) throw new Error(`네이버 이미지 업로드를 확인하지 못했습니다: ${basename(image.path)}`);
    const imageId = await page.evaluate((knownIds) => [
      ...document.querySelectorAll('.se-component.se-image'),
    ].map((item) => item.id).filter(Boolean).find((id) => !knownIds.includes(id)) || '', baselineIds);
    if (!imageId) throw new Error(`네이버 이미지 구성요소를 식별하지 못했습니다: ${basename(image.path)}`);
    if (image.aiGenerated) {
      const disclosed = await ensureNaverAiDisclosure(page, imageId);
      if (!disclosed) {
        throw new Error(`네이버 AI 활용 설정을 확인하지 못했습니다: ${basename(image.path)}`);
      }
      aiDisclosures += 1;
    }
    if (image.representative) {
      const selected = await ensureNaverRepresentative(page, imageId);
      if (!selected) {
        throw new Error(`네이버 대표 이미지 지정을 확인하지 못했습니다: ${basename(image.path)}`);
      }
      representativeSelected = true;
    }
    imagePlacements.push({imageId, targetText: image.targetText});
    uploaded += 1;
    await reportProgress(
      transfer,
      'editor_images',
      `네이버 이미지 ${uploaded}/${images.length}장 업로드 확인`,
      94 + Math.min(2, Math.round((uploaded / Math.max(1, images.length)) * 2)),
      '',
      {uploadedImageCount: uploaded, expectedImageCount: images.length},
    );
    await sleep(1_000);
  }
  const layout = await inspectNaverImageLayout(page, imagePlacements);
  if (uploaded !== images.length || Number(layout.anchored || 0) !== Number(layout.requested || 0)) {
    throw new Error(
      `네이버 이미지 위치 계약 검증 실패 (${layout.anchored || 0}/${layout.requested || images.length})`,
    );
  }
  if (images.some((item) => item.representative) && !representativeSelected) {
    throw new Error('네이버 대표 이미지 계약 검증 실패');
  }
  await reportProgress(
    transfer,
    'editor_media',
    `네이버 이미지 ${uploaded}장·대표사진·AI 활용 표시 확인 완료`,
    97,
    '',
    {uploadedImageCount: uploaded, representativeSelected, aiDisclosures},
  );
  const packageAudit = await verifyEditorPackageDom(page, 'naver', transfer);
  if (!packageAudit.passed) {
    throw new Error(`네이버 에디터 계약 검증 실패: ${packageAudit.failures.join(', ')}`);
  }
  await reportProgress(
    transfer,
    'metadata_ready',
    '네이버 제목·본문·이미지·FAQ·관련 글 계약 확인 완료',
    99,
    '',
    {packageAudit},
  );
  await reportProgress(
    transfer,
    'review_ready',
    `네이버 입력 완료 · 소제목 ${formatting.headings}개 · 왼쪽 정렬 ${formatting.leftAligned}개 · 이미지 ${uploaded}장(${layout.anchored}/${layout.requested} 위치 확인) · AI 활용 ${aiDisclosures}/${images.filter((item) => item.aiGenerated).length} · 대표사진 ${representativeSelected ? '확인' : '없음'} · 사용자 검토 대기`,
    100,
  );
  return {
    uploaded,
    bodyLength: actualLength,
    aiDisclosures,
    expectedAiDisclosures: images.filter((item) => item.aiGenerated).length,
    representativeSelected,
    ...formatting,
    ...layout,
    packageAudit,
  };
}

async function ensureNaverAiDisclosure(page, imageId) {
  for (let attempt = 0; attempt < 6; attempt += 1) {
    const result = await page.evaluate((id) => {
      const image = document.getElementById(id);
      if (!image) return {found: false, selected: false};
      const toggle = image.querySelector('.se-set-ai-mark-button-toggle');
      if (!toggle) return {found: true, selected: false};
      if (!toggle.classList.contains('se-is-selected')) {
        ['pointerdown', 'mousedown', 'pointerup', 'mouseup'].forEach((type) => {
          toggle.dispatchEvent(new MouseEvent(type, {
            bubbles: true,
            cancelable: true,
            view: window,
          }));
        });
        toggle.click();
      }
      return {
        found: true,
        selected: toggle.classList.contains('se-is-selected'),
      };
    }, imageId).catch(() => ({found: false, selected: false}));
    if (result.found && result.selected) return true;
    await sleep(400);
  }
  return false;
}

async function ensureNaverRepresentative(page, imageId) {
  for (let attempt = 0; attempt < 6; attempt += 1) {
    const result = await page.evaluate((id) => {
      const image = document.getElementById(id);
      if (!image) return {found: false, selected: false};
      const button = image.querySelector('button.se-set-rep-image-button');
      if (!button) return {found: true, selected: false};
      if (!button.classList.contains('se-is-selected')) button.click();
      return {
        found: true,
        selected: button.classList.contains('se-is-selected'),
      };
    }, imageId).catch(() => ({found: false, selected: false}));
    if (result.found && result.selected) return true;
    await sleep(400);
  }
  return false;
}

async function inspectNaverImageLayout(page, placements) {
  return page.evaluate((items) => {
    const normalize = (value) => String(value || '').replace(/\s+/g, ' ').trim();
    const components = [...document.querySelectorAll('.se-component')]
      .filter((item) => item.offsetParent);
    const types = components.map((item) => item.classList.contains('se-image') ? 'image' : 'other');
    let consecutive = 0;
    let maxConsecutiveImages = 0;
    for (const type of types) {
      consecutive = type === 'image' ? consecutive + 1 : 0;
      maxConsecutiveImages = Math.max(maxConsecutiveImages, consecutive);
    }
    const paragraphs = [...document.querySelectorAll('.se-text-paragraph')]
      .filter((item) => item.offsetParent
        && !item.closest('.se-section-documentTitle, .se-documentTitle'));
    const firstTextIndex = components.findIndex((item) => item.classList.contains('se-text'));
    let anchored = 0;
    for (const placement of items) {
      const image = placement.imageId ? document.getElementById(placement.imageId) : null;
      const imageIndex = image ? components.indexOf(image) : -1;
      if (imageIndex < 0) continue;
      if (placement.targetText === '__BLOGFLOW_TOP__') {
        if (firstTextIndex >= 0 && imageIndex <= firstTextIndex) anchored += 1;
        continue;
      }
      const target = paragraphs
        .filter((item) => normalize(item.innerText || item.textContent) === normalize(placement.targetText))
        .at(-1);
      const targetIndex = target ? components.indexOf(target.closest('.se-component')) : -1;
      if (targetIndex >= 0 && imageIndex > targetIndex && imageIndex - targetIndex <= 2) anchored += 1;
    }
    return {
      requested: items.length,
      anchored,
      maxConsecutiveImages,
    };
  }, placements);
}

async function selectNaverParagraph(page, expectedValue, collapseStart = false) {
  const point = await page.evaluate(({expectedValue, collapseStart}) => {
    const normalize = (value) => String(value || '').replace(/\s+/g, ' ').trim();
    const nodes = [...document.querySelectorAll('.se-text-paragraph')]
      .filter((item) => item.offsetParent
        && !item.closest('.se-section-documentTitle, .se-documentTitle'));
    const target = expectedValue === '__BLOGFLOW_TOP__'
      ? nodes[0]
      : nodes.filter((item) => normalize(item.innerText || item.textContent) === normalize(expectedValue)).at(-1);
    if (!target) return null;
    target.scrollIntoView({block: 'center', inline: 'nearest'});
    const range = document.createRange();
    range.selectNodeContents(target);
    const rects = [...range.getClientRects()].filter((rect) => rect.width > 1 && rect.height > 1);
    const rect = collapseStart
      ? (rects[0] || target.getBoundingClientRect())
      : (rects.at(-1) || target.getBoundingClientRect());
    return {
      x: collapseStart ? rect.left + 2 : Math.max(rect.left + 2, rect.right - 2),
      y: rect.top + rect.height / 2,
    };
  }, {expectedValue, collapseStart}).catch(() => null);
  if (!point) return false;
  await page.mouse.click(point.x, point.y);
  await sleep(90);
  return page.evaluate(({expectedValue, collapseStart}) => {
    const normalize = (value) => String(value || '').replace(/\s+/g, ' ').trim();
    const nodes = [...document.querySelectorAll('.se-text-paragraph')]
      .filter((item) => item.offsetParent
        && !item.closest('.se-section-documentTitle, .se-documentTitle'));
    const target = expectedValue === '__BLOGFLOW_TOP__'
      ? nodes[0]
      : nodes.filter((item) => normalize(item.innerText || item.textContent) === normalize(expectedValue)).at(-1);
    if (!target) return false;
    target.focus({preventScroll: true});
    const selection = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(target);
    range.collapse(collapseStart);
    selection.removeAllRanges();
    selection.addRange(range);
    document.dispatchEvent(new Event('selectionchange', {bubbles: true}));
    return true;
  }, {expectedValue, collapseStart}).catch(() => false);
}

async function applyNaverNativeFormatting(page, blocks) {
  const headings = blocks
    .filter((item) => item?.kind === 'heading' && String(item.text || '').trim())
    .map((item) => String(item.text || '').replace(/\s+/g, ' ').trim());
  let styledHeadings = 0;
  for (const heading of headings) {
    if (!await selectNaverParagraph(page, heading)) continue;
    const menu = page.locator('.se-text-format-toolbar-button[data-name="text-format"]').first();
    if (!await menu.count()) continue;
    await menu.click();
    await sleep(160);
    const option = page.locator('button[data-name="text-format"][data-value="sectionTitle"]:visible').first();
    if (!await option.count()) {
      await page.keyboard.press('Escape').catch(() => {});
      continue;
    }
    await option.click();
    await sleep(180);
    styledHeadings += 1;
  }

  const paragraphIds = await page.evaluate(() => [
    ...document.querySelectorAll('.se-component.se-text .se-text-paragraph'),
  ].filter((item) => item.offsetParent && String(item.innerText || item.textContent || '').trim())
    .map((item) => item.id)
    .filter(Boolean));
  let leftAligned = 0;
  for (const paragraphId of paragraphIds) {
    const state = await page.evaluate((id) => {
      const target = document.getElementById(id);
      if (!target || !target.offsetParent) return null;
      return {
        text: String(target.innerText || target.textContent || '').replace(/\s+/g, ' ').trim(),
        leftAligned: target.classList.contains('se-text-paragraph-align-left'),
      };
    }, paragraphId).catch(() => null);
    if (!state) continue;
    if (state.leftAligned) {
      leftAligned += 1;
      continue;
    }
    if (!await selectNaverParagraph(page, state.text)) continue;
    const menu = page.locator(
      'button[data-name="align-drop-down-with-justify"]:not([data-value]):visible',
    ).first();
    if (!await menu.count()) continue;
    await menu.click();
    await sleep(100);
    const option = page.locator(
      'button[data-name="align-drop-down-with-justify"][data-value="left"]:visible',
    ).first();
    if (!await option.count()) {
      await page.keyboard.press('Escape').catch(() => {});
      continue;
    }
    await option.click();
    await sleep(120);
    const verified = await page.evaluate((id) => document.getElementById(id)
      ?.classList.contains('se-text-paragraph-align-left') || false, paragraphId);
    if (verified) leftAligned += 1;
  }
  return {headings: styledHeadings, leftAligned};
}

async function uploadNaverImage(page, image) {
  const selector = [
    '.se-image-toolbar-button[data-name="image"]',
    'button[data-group="documentToolbar"][data-name="image"]',
    '.se-insert-menu-button-image',
  ].join(', ');
  for (let attempt = 0; attempt < 3; attempt += 1) {
    const positioned = await positionNaverCaret(page, image.targetText);
    if (!positioned) throw new Error(`네이버 이미지 위치를 찾지 못했습니다: ${basename(image.path)}`);
    await sleep(250);
    const button = page.locator(selector).first();
    if (!await button.count()) throw new Error('네이버 이미지 첨부 버튼을 찾지 못했습니다.');
    const chooserPromise = page.waitForEvent('filechooser', {timeout: 4_000}).catch(() => null);
    await button.click({force: attempt > 0}).catch(() => {});
    const chooser = await chooserPromise;
    if (chooser) {
      await chooser.setFiles(image.path);
      return;
    }
    const input = page.locator('input[type="file"][accept*="image"]').last();
    if (await input.count()) {
      await input.setInputFiles(image.path);
      return;
    }
    await page.keyboard.press('Escape').catch(() => {});
    await sleep(700);
  }
  throw new Error(`네이버 이미지 파일 선택 창을 열지 못했습니다: ${basename(image.path)}`);
}

async function positionNaverCaret(page, targetText) {
  return selectNaverParagraph(page, targetText, targetText === '__BLOGFLOW_TOP__');
}

async function processEngagementSessionCommand(command) {
  const platform = command.platform === 'tistory' ? 'tistory' : 'naver';
  const {page, definition} = await ensurePage(platform);
  state.engagement[platform] = {
    ...(state.engagement[platform] || {}),
    state: 'opening',
    message: `${platform === 'tistory' ? '티스토리' : '네이버'} 소통 화면을 여는 중`,
    updatedAt: now(),
  };
  await saveState();
  if (command.action === 'close') {
    const entry = contexts.get(platform);
    if (entry) await entry.context.close().catch(() => {});
    contexts.delete(platform);
    state.engagement[platform] = {
      state: 'idle', message: '소통 화면을 닫았습니다.', updatedAt: now(),
    };
    await saveState();
    return;
  }
  const landingUrl = definition.resetUrl || definition.url;
  if (command.action === 'refresh' && page.url() && page.url() !== 'about:blank') {
    await page.reload({waitUntil: 'domcontentloaded'}).catch(() => {});
  } else {
    await page.goto(landingUrl, {waitUntil: 'domcontentloaded'});
  }
  await waitForStableDocument(page);
  await page.bringToFront();
  state.engagement[platform] = {
    ...(state.engagement[platform] || {}),
    state: 'session_ready',
    message: '소통 전용 브라우저 화면 준비 완료 · 로그인 상태를 확인해 주세요.',
    url: page.url(),
    updatedAt: now(),
  };
  await saveState();
}

async function processCommand(command) {
  const platform = command.platform === 'tistory' ? 'tistory' : 'naver';
  let {page, definition} = await ensurePage(platform);
  setPlatformState(platform, {state: 'opening', message: '플랫폼 편집기를 여는 중', loggedIn: false});
  await saveState();
  let status;
  if (command.mode === 'session') {
    if (!page.url().includes(platform === 'tistory' ? '/manage/newpost' : 'blog.naver.com/PostWriteForm')) {
      await page.goto(definition.url, {waitUntil: 'domcontentloaded'});
    } else {
      await page.reload({waitUntil: 'domcontentloaded'}).catch(() => {});
    }
    await page.bringToFront();
    status = await recoverEditorSession(page, platform, definition);
  } else {
    status = await resetEditorCycle(page, platform, definition);
    if (!status.editor) status = await recoverEditorSession(page, platform, definition);
  }
  if (!status.editor) {
    setPlatformState(platform, {
      state: 'login_required',
      loggedIn: false,
      message: '서버 편집 화면에서 로그인한 뒤 에디터를 열어 주세요.',
      url: page.url(),
    });
    await saveState();
    return;
  }
  setPlatformState(platform, {
    state: command.mode === 'session' ? 'ready' : 'injecting',
    loggedIn: true,
    message: command.mode === 'session' ? '로그인 세션 확인 완료' : '초안 자동 입력 중',
    url: page.url(),
  });
  await saveState();
  if (command.mode === 'session') return;
  const transfer = await readJson(TRANSFER_FILE, await readJson(join(DATA, 'editor-transfer.json'), {}));
  if (!transfer || transfer.platform !== platform || !transfer.html) {
    throw new Error('현재 플랫폼에 전달할 초안 패키지가 없습니다.');
  }
  let result;
  let lastFailure = null;
  for (let attempt = 1; attempt <= 2; attempt += 1) {
    try {
      result = platform === 'tistory'
        ? await injectTistory(page, transfer)
        : await injectNaver(page, transfer);
      lastFailure = null;
      break;
    } catch (error) {
      lastFailure = error;
      const diagnostics = await captureEditorFailure(
        page, platform, transfer, 'editor_injection', error, attempt,
      );
      if (!diagnostics.retryable || attempt >= 2) {
        error.errorCode = diagnostics.code;
        error.forensicFile = diagnostics.forensicFile;
        throw error;
      }
      await reportProgress(
        transfer,
        'editor_retrying',
        `${platform === 'tistory' ? '티스토리' : '네이버'} 편집기 상태를 초기화하고 1회 재시도합니다.`,
        93,
        '',
        {errorCode: diagnostics.code, forensicFile: diagnostics.forensicFile, retryAttempt: attempt},
      );
      if (page.isClosed()) {
        ({page, definition} = await ensurePage(platform));
      }
      const recovered = await resetEditorCycle(page, platform, definition);
      if (!recovered.editor) {
        const recoveryError = new Error('편집기 초기화 후 입력 영역을 다시 열지 못했습니다.');
        recoveryError.errorCode = isLoginPage(platform, page.url()) ? 'LOGIN_REQUIRED' : 'EDITOR_RECOVERY_FAILED';
        throw recoveryError;
      }
    }
  }
  if (!result && lastFailure) throw lastFailure;
  setPlatformState(platform, {
    state: 'review_ready',
    loggedIn: true,
    message: platform === 'naver'
      ? `제목·본문·소제목 ${result.headings || 0}개·왼쪽 정렬 ${result.leftAligned || 0}개·이미지 ${result.uploaded}장(${result.anchored || 0}/${result.requested || 0} 위치 확인)·AI 활용 ${result.aiDisclosures || 0}/${result.expectedAiDisclosures || 0}·대표사진 ${result.representativeSelected ? '확인' : '없음'} 입력 완료 · 발행 전 검토 대기`
      : `제목·본문·이미지 ${result.uploaded}장·대표사진 ${result.representativeSelected ? '확인' : '없음'} 입력 완료 · 발행 전 검토 대기`,
    url: page.url(),
    draftId: String(transfer.draftId || ''),
    jobId: String(transfer.jobId || ''),
    layoutAudit: result.layoutAudit || null,
  });
  await saveState();
}

async function pollCommands() {
  const commands = await readJson(COMMANDS_FILE, []);
  if (!Array.isArray(commands)) return;
  const processed = new Set(state.processedIds || []);
  for (const command of commands) {
    if (!command?.id || processed.has(command.id)) continue;
    if (ROLE_DEFINITION && command.role !== ROLE) continue;
    state.lastCommand = {...command, startedAt: now()};
    try {
      if (ROLE_KIND === 'engage') await processEngagementSessionCommand(command);
      else await processCommand(command);
      state.lastCommand = {...state.lastCommand, completedAt: now(), ok: true};
    } catch (error) {
      const platform = command.platform === 'tistory' ? 'tistory' : 'naver';
      if (ROLE_KIND === 'engage') {
        state.engagement[platform] = {
          ...(state.engagement[platform] || {}),
          state: 'error',
          message: error.message,
          updatedAt: now(),
        };
        state.lastCommand = {
          ...state.lastCommand,
          completedAt: now(),
          ok: false,
          error: error.message,
        };
        console.error(`[server-browser] ${ROLE} session:`, error);
        processed.add(command.id);
        state.processedIds = [...processed].slice(-100);
        await saveState();
        continue;
      }
      const transfer = await readJson(TRANSFER_FILE, await readJson(join(DATA, 'editor-transfer.json'), {}));
      const classification = classifyEditorFailure(error);
      const errorCode = String(error.errorCode || classification.code);
      setPlatformState(platform, {
        state: 'error',
        message: error.message,
        errorCode,
        forensicFile: String(error.forensicFile || ''),
      });
      await reportProgress(
        transfer,
        'editor_failed',
        `서버 에디터 입력 실패: ${error.message}`,
        100,
        error.message,
        {errorCode, forensicFile: String(error.forensicFile || '')},
      );
      state.lastCommand = {
        ...state.lastCommand,
        completedAt: now(),
        ok: false,
        error: error.message,
        errorCode,
        forensicFile: String(error.forensicFile || ''),
      };
      console.error(`[server-browser] ${platform}:`, error);
    }
    processed.add(command.id);
    state.processedIds = [...processed].slice(-100);
    await saveState();
  }
}

async function refreshLoginStates() {
  for (const [platform, entry] of contexts.entries()) {
    const page = entry.context.pages().find((item) => !item.isClosed());
    if (!page) continue;
    const status = await editorState(page, platform).catch(() => ({editor: false}));
    if (status.editor && state.platforms[platform]?.state === 'login_required') {
      setPlatformState(platform, {
        state: 'ready',
        loggedIn: true,
        message: '로그인 세션 확인 완료 · 초안 입력 준비',
        url: page.url(),
      });
      continue;
    }
    if (
      !status.editor
      && state.platforms[platform]?.state === 'login_required'
      && !isLoginPage(platform, page.url())
    ) {
      const definition = await platformDefinition(platform);
      setPlatformState(platform, {
        state: 'opening',
        loggedIn: true,
        message: '로그인 확인 · 새 글쓰기 화면으로 이동 중',
        url: page.url(),
      });
      await saveState();
      await page.goto(definition.url, {waitUntil: 'domcontentloaded'}).catch(() => {});
      const editor = await waitForEditor(page, platform);
      setPlatformState(platform, editor.editor
        ? {
            state: 'ready',
            loggedIn: true,
            message: '로그인 세션 확인 완료 · 초안 입력 준비',
            url: page.url(),
          }
        : {
            state: 'login_required',
            loggedIn: false,
            message: '서버 편집 화면에서 로그인을 완료해 주세요.',
            url: page.url(),
          });
    }
  }
}

async function shutdown() {
  for (const entry of contexts.values()) await entry.context.close().catch(() => {});
  process.exit(0);
}

process.on('SIGINT', shutdown);
process.on('SIGTERM', shutdown);

await mkdir(DATA, {recursive: true});
const previous = await readJson(STATE_FILE, {});
if (Array.isArray(previous.processedIds)) state.processedIds = previous.processedIds.slice(-100);
if (ROLE_DEFINITION && !Array.isArray(previous.processedIds)) {
  const legacy = await readJson(join(DATA, 'server-browser-state.json'), {});
  if (Array.isArray(legacy.processedIds)) state.processedIds = legacy.processedIds.slice(-100);
}
await saveState();
console.log(`[server-browser] ready role=${ROLE} on DISPLAY=${DISPLAY}`);

if (ROLE_DEFINITION && ROLE_KIND === 'engage') {
  await apiPost('/api/engage/recover', {
    platform: ROLE_PLATFORM,
    reason: '소통 브라우저 워커가 다시 시작되어 진행 중이던 작업을 재시도합니다.',
  }, 5_000).catch((error) => {
    console.error(`[server-browser] ${ROLE_PLATFORM} engage recovery:`, error);
  });
}

const engagementTasks = new Map();
function kickEngagement(platform) {
  if (engagementTasks.has(platform)) return;
  let settled = false;
  const watchdog = setTimeout(() => {
    if (settled) return;
    console.error(`[server-browser] ${platform} engage worker stalled for 180 seconds; restarting for recovery.`);
    process.exit(1);
  }, 180_000);
  const task = pollEngagement(platform)
    .catch((error) => console.error(`[server-browser] ${platform} engage poll:`, error))
    .finally(() => {
      settled = true;
      clearTimeout(watchdog);
      engagementTasks.delete(platform);
    });
  engagementTasks.set(platform, task);
}

while (true) {
  if (!ROLE_DEFINITION || ROLE_KIND === 'editor' || ROLE_KIND === 'engage') {
    await pollCommands();
  }
  if (!ROLE_DEFINITION || ROLE_KIND === 'editor') {
    await refreshLoginStates();
  }
  if (!ROLE_DEFINITION) {
    kickEngagement('naver');
    kickEngagement('tistory');
  } else if (ROLE_KIND === 'engage') {
    kickEngagement(ROLE_PLATFORM);
  }
  await saveState();
  await sleep(1000);
}

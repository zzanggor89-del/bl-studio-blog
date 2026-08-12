'use strict';

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

const state = {
  page: 'dashboard',
  health: null,
  config: null,
  stats: null,
  posts: [],
  jobs: [],
  keywordPage: 1,
  keywordPages: 1,
  keywordQuery: '',
  keywordTier: '',
  keywordInsightTab: 'catalog',
  keywordInsightCache: {},
  activeGeneratorJob: '',
  draftFilter: 'all',
  activeJobSignature: '',
  queueSignature: '',
  generatorOutline: [],
  generatorOutlineTitle: '',
  generatorAnalysis: null,
  generatorMode: 'keyword',
  generatorUrlInspection: null,
  reviewAssets: [],
  communityTargets: [],
  communityFilter: 'all',
  communityPlatform: 'naver',
  engage: null,
  engageTimer: null,
  autoEngage: null,
  autoEngageTimer: null,
};

const PIPELINE = [
  ['starting', '작업 시작'],
  ['analysis', '키워드·검색 의도 분석'],
  ['research', '최신 블로그·뉴스 수집'],
  ['topic', '주제와 제목 설계'],
  ['draft', 'DeepSeek 장문 초안'],
  ['images', '대표 이미지 + 본문 이미지 생성'],
  ['quality', '중복·근거·서식 검사'],
  ['saving', '로컬 저장·검토 대기'],
  ['completed', '준비 완료'],
];

const STAGE_ORDER = Object.fromEntries(PIPELINE.map(([key], index) => [key, index]));

async function api(path, body = null, method = null) {
  const options = {method: method || (body === null ? 'GET' : 'POST'), headers: {}};
  if (body !== null) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  let payload = {};
  try { payload = await response.json(); } catch (_error) { payload = {}; }
  if (!response.ok || payload?.error) {
    const error = new Error(payload?.error || `요청 실패 (${response.status})`);
    error.code = String(payload?.code || '');
    error.status = response.status;
    error.payload = payload;
    throw error;
  }
  return payload;
}

function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>'"]/g, (char) => ({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[char]));
}

function escapeAttr(value) { return escapeHtml(value).replace(/`/g, '&#96;'); }
function number(value) { return Number(value || 0).toLocaleString('ko-KR'); }
function compactDate(value) {
  if (!value) return '-';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return new Intl.DateTimeFormat('ko-KR', {month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit'}).format(date);
}
function basename(path) { return String(path || '').replace(/\\/g, '/').split('/').pop() || ''; }

function toast(message, error = false) {
  const root = $('#toast-container');
  const item = document.createElement('div');
  item.className = `toast${error ? ' error' : ''}`;
  item.textContent = message;
  root.appendChild(item);
  setTimeout(() => {
    item.classList.add('leaving');
    setTimeout(() => item.remove(), 180);
  }, error ? 5200 : 3200);
}

function setPage(name, {focus = true} = {}) {
  const next = $(`#page-${name}`);
  if (!next) return;
  $$('.page').forEach((page) => page.classList.toggle('active', page === next));
  $$('.nav-item[data-page]').forEach((item) => item.classList.toggle('active', item.dataset.page === name));
  state.page = name;
  $('#topbar-title').textContent = next.dataset.title || '';
  $('#page-eyebrow').textContent = next.dataset.eyebrow || '';
  $('.page-stage').scrollTop = 0;
  refreshPage(name);
  if (focus) next.querySelector('input, button, select, textarea')?.focus({preventScroll:true});
}

function refreshPage(name = state.page) {
  const routes = {
    dashboard: refreshDashboard,
    generator: refreshGeneratorStatus,
    bulk: refreshJobQueue,
    keyword: () => loadKeywordInsightTab(state.keywordInsightTab),
    blogcheck: refreshBlogCheck,
    community: refreshCommunity,
    drafts: refreshDrafts,
    settings: refreshSettings,
  };
  if (routes[name]) routes[name]().catch((error) => toast(error.message, true));
}

async function loadCore() {
  const [health, config, stats, posts] = await Promise.all([
    api('/api/health'), api('/api/config'), api('/api/stats'), api('/api/posts?summary=1'),
  ]);
  state.health = health;
  state.config = config;
  state.stats = stats;
  state.posts = posts;
  $('#app-version').textContent = health.version || '1.0';
  $('#nav-draft-count').textContent = number(posts.length);
  const community = await api(`/api/neighbor/targets?platform=${encodeURIComponent(state.communityPlatform)}`).catch(() => []);
  state.communityTargets = Array.isArray(community) ? community : [];
  $('#nav-community-count').textContent = number(state.communityTargets.filter((item) => item.status !== 'completed' && item.status !== 'skipped').length);
  await refreshDashboard();
  await refreshSettings();
}

async function refreshCommunity() {
  const [targets, engage, autoEngage] = await Promise.all([
    api(`/api/neighbor/targets?platform=${encodeURIComponent(state.communityPlatform)}`),
    api(`/api/engage/state?platform=${encodeURIComponent(state.communityPlatform)}`).catch(() => null),
    api('/api/engage/auto/state').catch(() => null),
  ]);
  state.communityTargets = Array.isArray(targets) ? targets : [];
  if (engage) state.engage = engage;
  if (autoEngage) state.autoEngage = autoEngage;
  const openCount = state.communityTargets.filter((item) => !['completed', 'skipped'].includes(item.status)).length;
  $('#nav-community-count').textContent = number(openCount);
  $('#community-summary').textContent = `후보 ${number(state.communityTargets.length)} · 확인 ${number(openCount)}`;
  renderCommunityTargets();
  renderCommunityPlatform();
  renderEngage();
  renderAutoEngage();
  ensureEngagePolling();
  ensureAutoEngagePolling();
}

function engageEligibleCount() {
  return state.communityTargets.filter((item) => !['completed', 'skipped'].includes(item.status)).length;
}

function fillEngageFields(config) {
  const fields = ['engage-like', 'engage-comment', 'engage-neighbor', 'engage-delay-min', 'engage-delay-max', 'engage-max-targets', 'engage-collect-max'];
  if (fields.some((id) => document.activeElement && document.activeElement.id === id)) return;
  $('#engage-like').checked = config.likeEnabled !== false;
  $('#engage-comment').checked = config.commentEnabled !== false;
  $('#engage-neighbor').checked = state.communityPlatform === 'naver' && config.neighborEnabled === true;
  $('#engage-delay-min').value = config.delayMinSec ?? 30;
  $('#engage-delay-max').value = config.delayMaxSec ?? 45;
  $('#engage-max-targets').value = config.maxTargets ?? 20;
  $('#engage-collect-max').value = config.collectMaxLinks ?? 30;
}

function renderEngage() {
  const engage = state.engage;
  if (!engage) return;
  const config = engage.config || {};
  if (!engage.running) fillEngageFields(config);
  const badge = $('#engage-badge');
  if (engage.running) {
    badge.textContent = engage.kind === 'collect' ? '수집 중' : '실행 중';
    badge.classList.add('active');
  } else {
    badge.textContent = engage.sessionId ? (engage.stopReason || '완료') : '대기';
    badge.classList.remove('active');
  }
  $('#engage-start').disabled = !!engage.running;
  $('#engage-collect').disabled = !!engage.running || state.communityPlatform !== 'naver';
  $('#engage-stop').disabled = !engage.running;
  if ($('#community-clear')) $('#community-clear').disabled = !!engage.running || !state.communityTargets.length;
  renderEngageProgress();
}

function renderEngageProgress() {
  const engage = state.engage;
  const panel = $('#engage-progress');
  const logBox = $('#engage-log');
  if (!engage || (!engage.running && !engage.sessionId)) {
    panel.classList.add('hidden');
    logBox.innerHTML = '';
    return;
  }
  panel.classList.remove('hidden');
  const total = engage.total || 0;
  const completed = engage.completed || 0;
  const percent = total ? Math.round((completed / total) * 100) : 0;
  $('#engage-progress-fill').style.width = `${percent}%`;
  $('#engage-progress-text').textContent = `${number(completed)}/${number(total)}`;
  let detail = '대기 중';
  if (engage.running && engage.current) {
    detail = `현재: ${engage.current.title || engage.current.url || engage.current.blogId || ''}`;
  } else if (engage.running && engage.waitingUntil) {
    const remain = Math.max(0, Math.ceil(engage.waitingUntil - Date.now() / 1000));
    detail = `다음 작업까지 약 ${remain}초 대기 중…`;
  } else if (engage.running) {
    detail = '다음 작업을 확인하는 중…';
  } else if (engage.sessionId) {
    const counts = [`완료 ${number(engage.done)}`, `건너뜀 ${number(engage.skipped)}`, `실패 ${number(engage.failed)}`];
    detail = `${engage.stopReason || '종료'} · ${counts.join(' · ')}`;
  }
  $('#engage-progress-detail').textContent = detail;
  const entries = (engage.log || []).slice(-12).reverse();
  logBox.innerHTML = entries.map((entry) => `<div class="engage-log-line ${escapeAttr(entry.level || 'info')}"><span>${escapeHtml((entry.time || '').slice(11, 19))}</span>${escapeHtml(entry.message || '')}</div>`).join('');
}

function ensureEngagePolling() {
  if (state.engageTimer || !state.engage || !state.engage.running) return;
  let ticks = 0;
  state.engageTimer = setInterval(async () => {
    ticks += 1;
    if (ticks % 3 === 0) {
      try {
        state.engage = await api(`/api/engage/state?platform=${encodeURIComponent(state.communityPlatform)}`);
      } catch (_error) { /* 다음 주기에 다시 연결 */ }
    }
    if (!state.engage || !state.engage.running) {
      clearInterval(state.engageTimer);
      state.engageTimer = null;
      refreshCommunity().catch(() => {});
      return;
    }
    renderEngageProgress();
  }, 1000);
}

function renderAutoEngage() {
  const auto = state.autoEngage;
  if (!auto) return;
  const badge = $('#engage-auto-badge');
  const start = $('#engage-auto-start');
  const stop = $('#engage-auto-stop');
  if (auto.running) {
    badge.textContent = '실행 중';
    badge.classList.add('active');
    start.disabled = true;
    stop.disabled = false;
  } else {
    badge.textContent = auto.sessionId ? (auto.stopReason || '완료') : '대기';
    badge.classList.remove('active');
    start.disabled = false;
    stop.disabled = true;
  }
  const options = auto.options || {};
  if (!auto.running) {
    $('#engage-auto-like').checked = options.likeEnabled !== false;
    $('#engage-auto-comment').checked = options.commentEnabled !== false;
    $('#engage-auto-daily-limit').value = options.dailyLimit ?? auto.dailyLimit ?? 10;
    $('#engage-auto-batch-size').value = options.batchSize ?? 2;
    $('#engage-auto-interval-min').value = options.intervalMinSec ?? 180;
    $('#engage-auto-interval-max').value = options.intervalMaxSec ?? 360;
  }
  const current = auto.running
    ? `${auto.currentPlatform === 'tistory' ? '티스토리' : '네이버'} · ${auto.currentKeyword || '다음 키워드 준비 중'}`
    : (auto.stopReason || '자동 순환은 꺼져 있습니다.');
  $('#engage-auto-status').textContent = `${current} · 오늘 ${number(auto.startedTargets)} / ${number(auto.dailyLimit || 10)}개 · 배치 ${number(auto.batches)}`;
  const entries = (auto.log || []).slice(-10).reverse();
  $('#engage-auto-log').innerHTML = entries.map((entry) => `<div class="engage-log-line ${escapeAttr(entry.level || 'info')}"><span>${escapeHtml((entry.time || '').slice(11, 19))}</span>${escapeHtml(entry.message || '')}</div>`).join('');
}

function ensureAutoEngagePolling() {
  if (state.autoEngageTimer || !state.autoEngage || !state.autoEngage.running) return;
  state.autoEngageTimer = setInterval(async () => {
    try { state.autoEngage = await api('/api/engage/auto/state'); } catch (_error) { /* 다음 주기에 다시 연결 */ }
    renderAutoEngage();
    if (!state.autoEngage?.running) {
      clearInterval(state.autoEngageTimer);
      state.autoEngageTimer = null;
      refreshCommunity().catch(() => {});
    }
  }, 5000);
}

function readAutoEngageForm() {
  const dailyLimit = Math.max(1, Math.min(50, Number($('#engage-auto-daily-limit').value) || 10));
  const batchSize = Math.max(1, Math.min(5, Number($('#engage-auto-batch-size').value) || 2));
  const intervalMinSec = Math.max(60, Number($('#engage-auto-interval-min').value) || 180);
  const intervalMaxSec = Math.max(intervalMinSec, Number($('#engage-auto-interval-max').value) || intervalMinSec);
  $('#engage-auto-daily-limit').value = dailyLimit;
  $('#engage-auto-batch-size').value = batchSize;
  $('#engage-auto-interval-min').value = intervalMinSec;
  $('#engage-auto-interval-max').value = intervalMaxSec;
  return {
    platforms: ['naver', 'tistory'],
    likeEnabled: $('#engage-auto-like').checked,
    commentEnabled: $('#engage-auto-comment').checked,
    dailyLimit,
    batchSize,
    intervalMinSec,
    intervalMaxSec,
    delayMinSec: 30,
    delayMaxSec: 45,
  };
}

async function startAutoEngage() {
  const form = readAutoEngageForm();
  if (!form.likeEnabled && !form.commentEnabled) return toast('자동 소통 동작을 하나 이상 선택하세요.', true);
  const button = $('#engage-auto-start');
  button.disabled = true;
  try {
    const result = await api('/api/engage/auto/start', form);
    state.autoEngage = result.state;
    renderAutoEngage();
    ensureAutoEngagePolling();
    toast('입력 없는 키워드 자동 순환을 시작했습니다.');
  } catch (error) {
    button.disabled = false;
    toast(error.message, true);
  }
}

async function stopAutoEngage() {
  try {
    const result = await api('/api/engage/auto/stop', {});
    state.autoEngage = result.state;
    renderAutoEngage();
  } catch (error) { toast(error.message, true); }
}

function readEngageForm() {
  const minSec = Math.max(30, Number($('#engage-delay-min').value) || 30);
  const maxSec = Math.max(minSec, Number($('#engage-delay-max').value) || minSec);
  $('#engage-delay-min').value = minSec;
  $('#engage-delay-max').value = maxSec;
  return {
    platform: state.communityPlatform,
    like: $('#engage-like').checked,
    comment: $('#engage-comment').checked,
    neighbor: state.communityPlatform === 'naver' && $('#engage-neighbor').checked,
    delayMinSec: minSec,
    delayMaxSec: maxSec,
    maxTargets: Math.max(1, Math.min(100, Number($('#engage-max-targets').value) || 20)),
  };
}

async function startEngage() {
  const form = readEngageForm();
  if (!form.like && !form.comment && !form.neighbor) return toast('실행할 동작을 하나 이상 선택하세요.', true);
  if (!engageEligibleCount()) return toast('실행할 소통 후보가 없습니다. 먼저 후보를 수집하세요.', true);
  const startButton = $('#engage-start');
  const originalLabel = startButton.textContent;
  startButton.disabled = true;
  startButton.textContent = form.comment ? '본문 읽는 중…' : '준비 중…';
  try {
    const result = await api('/api/engage/start', form);
    state.engage = result.state;
    renderEngage();
    ensureEngagePolling();
    const drafts = result.commentDrafts || {};
    const draftNotice = drafts.generated ? ` · 맞춤 댓글 ${number(drafts.generated)}개 준비` : '';
    const selection = result.selection || {};
    const selectionNotice = selection.selectedTargets !== undefined
      ? `후보 ${number(selection.selectedTargets)}명에서 실행 작업 ${number(selection.unitCount ?? result.state.total)}건`
      : `작업 ${number(result.state.total)}건`;
    toast(`자동 소통을 시작합니다. ${selectionNotice}${draftNotice}`);
  } catch (error) { toast(error.message, true); }
  finally {
    startButton.disabled = false;
    startButton.textContent = originalLabel;
  }
}

async function stopEngage() {
  try {
    const result = await api('/api/engage/stop', {platform: state.communityPlatform});
    state.engage = result.state;
    renderEngage();
  } catch (error) {
    toast(error.message, true);
  }
}

async function collectNeighborPosts() {
  if (state.communityPlatform !== 'naver') return toast('이웃 새글 수집은 네이버에서만 사용할 수 있습니다.', true);
  const maxLinks = Math.max(1, Math.min(100, Number($('#engage-collect-max').value) || 30));
  $('#engage-collect-max').value = maxLinks;
  try {
    const result = await api('/api/engage/collect', {maxLinks});
    state.engage = result.state;
    renderEngage();
    ensureEngagePolling();
    toast('이웃 새글 수집을 시작합니다. 소통 탭에서 진행됩니다.');
  } catch (error) { toast(error.message, true); }
}

function renderCommunityTargets() {
  const root = $('#community-list');
  const filter = state.communityFilter;
  const rows = state.communityTargets.filter((item) => filter === 'all' || item.status === filter);
  if (!rows.length) {
    root.innerHTML = '<div class="empty-state">조건에 맞는 소통 후보가 없습니다.</div>';
    return;
  }
  const isTistory = state.communityPlatform === 'tistory';
  root.innerHTML = rows.map((item) => `
    <article class="community-item" data-community-id="${escapeAttr(item.id)}">
      <div class="community-item-head"><div><span class="status-pill${item.status === 'draft_ready' ? '' : ' warn'}">${escapeHtml(item.status === 'draft_ready' ? '초안 준비' : item.status === 'completed' ? '처리 완료' : item.status === 'skipped' ? '건너뜀' : '후보')}</span><span class="platform-pill ${isTistory ? 'tistory' : 'naver'}">${isTistory ? '티스토리' : '네이버'}</span><strong>${escapeHtml(item.title || '제목 없음')}</strong><p>${escapeHtml(item.summary || item.sourceExcerpt || '본문 요약을 불러오면 AI 맞춤 문구가 생성됩니다.')}</p></div><span class="keyword-chip">${escapeHtml(item.keyword || '직접 추가')}</span></div>
      <div class="community-source-proof"><span>${escapeHtml(item.draftStale ? '이전 초안 · 원문 재확인 필요' : (item.draftProvider || '초안 대기'))}</span>${!item.draftStale && item.sourceCharCount ? `<span>원문 ${number(item.sourceCharCount)}자 중 ${number(item.sourceCharsSent || 0)}자 확인</span><span>반영 범위 ${Math.round(Number(item.sourceCoverage || 0) * 100)}%</span>` : '<span>원문 다시 읽기를 누르면 전체 공개 본문을 확인해 새 문구를 만듭니다</span>'}</div>
      <div class="community-drafts">
        <label>댓글 초안<textarea class="input community-comment" rows="3">${escapeHtml(item.commentDraft || '')}</textarea></label>
        ${isTistory ? '' : `<label>서로이웃 신청 문구<textarea class="input community-neighbor" rows="3">${escapeHtml(item.neighborMessageDraft || '')}</textarea></label>`}
      </div>
      <div class="community-actions"><button class="btn" data-community-open>글 확인</button><button class="btn" data-community-draft>${item.draftStale ? '원문 다시 읽기' : 'AI 맞춤 초안'}</button><button class="btn" data-community-copy="comment">댓글 복사</button>${isTistory ? '' : '<button class="btn" data-community-copy="neighbor">이웃 문구 복사</button>'}<button class="btn btn-primary" data-community-done>확인 완료</button><button class="btn btn-quiet" data-community-skip>건너뛰기</button></div>
    </article>
  `).join('');
  $$('[data-community-id]', root).forEach((card) => {
    const id = card.dataset.communityId;
    const item = state.communityTargets.find((row) => row.id === id);
    $('[data-community-open]', card).addEventListener('click', () => window.open(item.url, '_blank'));
    $('[data-community-draft]', card).addEventListener('click', () => generateCommunityDraft(id));
    $$('[data-community-copy]', card).forEach((button) => button.addEventListener('click', () => {
      if (item.draftStale) return toast('먼저 원문 다시 읽기를 눌러 최신 맞춤 초안을 준비하세요.', true);
      copyCommunityDraft(card, button.dataset.communityCopy);
    }));
    $('[data-community-done]', card).addEventListener('click', () => recordCommunityTarget(id, 'comment'));
    $('[data-community-skip]', card).addEventListener('click', () => recordCommunityTarget(id, 'skip'));
  });
}

async function collectCommunityTargets() {
  const keyword = $('#community-keyword').value.trim();
  const url = $('#community-url').value.trim();
  const platformLabel = state.communityPlatform === 'tistory' ? '티스토리' : '네이버 블로그';
  if (!keyword && !url) return toast(`키워드 또는 ${platformLabel} 글 주소를 입력하세요.`, true);
  const button = $('#community-collect');
  button.disabled = true;
  button.textContent = '수집 중…';
  try {
    const result = await api('/api/neighbor/collect', {platform:state.communityPlatform, keyword, url, limit:Number($('#community-limit').value || 10)});
    $('#community-url').value = '';
    const requested = Number(result.requested || 0);
    const shortfall = Number(result.shortfall || 0);
    const detail = requested && shortfall
      ? ` (요청 ${number(requested)}개 · 공개 검색에서 새 후보 ${number(result.added)}개 확인)`
      : '';
    toast(`관련 블로그 새 후보 ${number(result.added)}개를 수집했습니다.${detail}`);
    await refreshCommunity();
  } catch (error) { toast(error.message, true); }
  finally { button.disabled = false; button.textContent = '후보 수집'; }
}

async function generateCommunityDraft(id) {
  try {
    toast('게시물 내용을 읽고 맞춤 문구를 준비합니다.');
    await api('/api/neighbor/draft', {id});
    await refreshCommunity();
  } catch (error) { toast(error.message, true); }
}

async function copyCommunityDraft(card, kind) {
  const value = kind === 'neighbor' ? $('.community-neighbor', card).value : $('.community-comment', card).value;
  await navigator.clipboard.writeText(value);
  toast(kind === 'neighbor' ? '서로이웃 신청 문구를 복사했습니다.' : '댓글 초안을 복사했습니다.');
}

async function recordCommunityTarget(id, action) {
  try {
    await api('/api/neighbor/record', {id, action, result:'done'});
    await refreshCommunity();
  } catch (error) { toast(error.message, true); }
}

async function refreshDashboard() {
  const [stats, posts, active, sessionData] = await Promise.all([api('/api/stats'), api('/api/posts?summary=1'), api('/api/jobs/active'), api('/api/platform-session')]);
  state.stats = stats;
  state.posts = posts;
  state.jobs = active.jobs || [];
  state.sessions = sessionData.sessions || {};
  $('#nav-draft-count').textContent = number(posts.length);
  const cards = [
    ['작성 글', stats.posts, '로컬 보관 초안', 'rgba(79,139,255,.2)'],
    ['검토 대기', stats.pendingReview, '발행 전 사용자 확인', 'rgba(139,92,246,.2)'],
    ['생성 이미지', stats.assets, '대표 이미지·본문 배치용 자산', 'rgba(6,182,212,.2)'],
    ['수집 자료', stats.sources, '블로그·뉴스·공식자료', 'rgba(236,72,153,.18)'],
    ['누적 API 비용', `$${Number(stats.estimatedCostUsd || 0).toFixed(3)}`, stats.costSource === 'usage_ledger' ? '글·이미지·비전 호출 원장 추정' : '기존 글 메타데이터 추정', 'rgba(245,158,11,.18)'],
  ];
  $('#dashboard-stats').innerHTML = cards.map(([label, value, note, color]) => `
    <article class="metric-card" style="--metric-color:${color}"><span class="metric-label">${label}</span><strong class="metric-value">${typeof value === 'number' ? number(value) : escapeHtml(value)}</strong><span class="metric-note">${note}</span></article>
  `).join('');
  renderActiveJobs(state.jobs);
  renderPlatforms();
  renderRecentDrafts(posts.slice(0, 7));
}

function renderActiveJobs(jobs) {
  const root = $('#active-jobs');
  if (!jobs.length) {
    root.innerHTML = '<div class="empty-state">진행 중인 작업이 없습니다.<br>키워드 포스팅에서 새 글을 준비해 보세요.</div>';
    return;
  }
  root.innerHTML = jobs.slice(0, 6).map((job) => `
    <article class="job-row">
      <div class="job-row-head"><strong title="${escapeAttr(job.title || job.keyword)}">${escapeHtml(job.title || job.keyword || '작업')}</strong><span>${number(job.progress)}%</span></div>
      <div class="muted">${escapeHtml(job.stageLabel || statusLabel(job.status))}</div>
      ${job.status === 'failed' && job.error ? `<div class="job-error" title="${escapeAttr(job.error)}">${escapeHtml(job.error)}</div>` : ''}
      <div class="mini-progress"><span style="width:${Math.max(0, Math.min(100, Number(job.progress || 0)))}%"></span></div>
    </article>
  `).join('');
}

function renderPlatforms() {
  const config = state.config || {};
  const sessions = state.sessions || {};
  const rows = [
    ['N', '네이버 블로그', config.account?.blogId ? `blog.naver.com/${config.account.blogId}` : '블로그 ID 설정 필요', sessions.naver?.loggedIn === true],
    ['T', '티스토리', config.tistory?.blogUrl || config.tistory?.blogName || '블로그 주소 설정 필요', sessions.tistory?.loggedIn === true],
  ];
  $('#platform-status').innerHTML = rows.map(([icon, label, detail, ready]) => `
    <div class="platform-row"><span class="platform-icon">${icon}</span><div><strong>${label}</strong><p>${escapeHtml(detail)}</p></div><span class="platform-state">${ready ? '로그인 확인됨' : '로그인 확인 필요'}</span></div>
  `).join('');
}

function renderRecentDrafts(posts) {
  const root = $('#recent-drafts');
  if (!posts.length) {
    root.innerHTML = '<tr><td colspan="4"><div class="empty-state">아직 작성한 글이 없습니다.</div></td></tr>';
    return;
  }
  root.innerHTML = posts.map((post) => {
    const review = draftNeedsReview(post);
    return `<tr data-draft-id="${escapeAttr(post.id)}"><td title="${escapeAttr(post.title)}">${escapeHtml(post.title || '제목 없음')}</td><td>${escapeHtml(post.keyword || '-')}</td><td>${compactDate(post.updatedAt || post.createdAt)}</td><td><span class="status-pill${review ? ' warn' : ''}">${review ? '검토 필요' : '준비 완료'}</span></td></tr>`;
  }).join('');
  $$('tr[data-draft-id]', root).forEach((row) => row.addEventListener('dblclick', () => openDraftPreview(row.dataset.draftId)));
}

async function analyzeKeyword() {
  const keyword = $('#gen-keyword').value.trim();
  if (!keyword) return toast('키워드를 입력하세요.', true);
  const button = $('#analyze-keyword');
  button.disabled = true;
  button.textContent = '분석 중…';
  try {
    const [search, analysis] = await Promise.all([
      api('/api/keyword-search', {keyword}), api('/api/analyze', {keyword}),
    ]);
    const previousKeyword = state.generatorAnalysis?.keyword || '';
    state.generatorAnalysis = {...analysis, relatedKeywords: [...new Set([...(search.related || []), ...(analysis.suggestions || [])])].slice(0, 20)};
    if ((!$('#gen-title').value.trim() || previousKeyword !== keyword) && analysis.topics?.[0]?.title) $('#gen-title').value = analysis.topics[0].title;
    renderAnalysis(search, analysis);
  } catch (error) { toast(error.message, true); }
  finally { button.disabled = false; button.textContent = '분석'; }
}

function renderAnalysis(search, analysis) {
  const metrics = search.metrics || {};
  const related = [...new Set([...(search.related || []), ...(analysis.suggestions || [])])].slice(0, 12);
  const titleCandidates = analysis.topics || [];
  const root = $('#analysis-panel');
  root.classList.remove('empty-panel');
  root.innerHTML = `
    <div class="analysis-metrics">
      <div class="analysis-metric"><span>월간 검색량</span><strong>${search.found ? number(metrics.total_search) : '추정 중'}</strong></div>
      <div class="analysis-metric"><span>월간 발행량</span><strong>${search.found ? number(metrics.monthly_blog_issue) : '-'}</strong></div>
      <div class="analysis-metric"><span>기회점수</span><strong>${search.found ? number(metrics.opportunity_score) : '-'}</strong></div>
      <div class="analysis-metric"><span>검색 의도</span><strong>${escapeHtml(analysis.intent?.name || '정보형')}</strong></div>
    </div>
    <div class="chip-row">${related.map((item) => `<button class="chip" type="button">${escapeHtml(item)}</button>`).join('')}</div>
    <section class="title-opportunity-panel">
      <div class="title-opportunity-head"><div><span class="card-kicker">AI · READER TITLE LAB</span><strong>클릭 이유가 보이는 제목 후보</strong><p>상황·질문·비교·선택 문법을 섞어 제목과 썸네일의 핵심 메시지를 함께 설계합니다.</p></div><span class="guard-note">점수는 후보 비교용이며 노출 순위를 보장하지 않습니다.</span></div>
      <div class="title-candidate-grid">${titleCandidates.map((item, index) => {
        const report = item.opportunity || {};
        const questions = item.expectedQuestions || [];
        return `<article class="title-candidate${item.recommended ? ' recommended' : ''}">
          <div class="title-candidate-score"><strong>${number(report.score)}</strong><span>${escapeHtml(report.grade || '검토')}</span></div>
          <div class="title-candidate-copy"><div class="title-candidate-label">${item.recommended ? '<span class="status-pill">추천</span>' : `<span>후보 ${index + 1}</span>`}${item.style ? ` <span class="title-style-pill">${escapeHtml(item.style)}</span>` : ''}</div><h3>${escapeHtml(item.title || '')}</h3><p>${escapeHtml(item.reason || item.angle || '')}</p>${item.thumbnailText ? `<small class="thumbnail-suggestion">썸네일 문구 · ${escapeHtml(item.thumbnailText)}</small>` : ''}${questions.length ? `<small>예상 질문 · ${escapeHtml(questions.slice(0, 2).join(' · '))}</small>` : ''}</div>
          <button class="btn btn-quiet" type="button" data-title-choice="${index}">이 제목 사용</button>
        </article>`;
      }).join('') || '<div class="empty-state compact">제목 후보를 만들지 못했습니다.</div>'}</div>
    </section>
  `;
  $$('.chip', root).forEach((chip) => chip.addEventListener('click', () => {
    $('#gen-keyword').value = chip.textContent.trim();
    analyzeKeyword();
  }));
  $$('[data-title-choice]', root).forEach((button) => button.addEventListener('click', () => {
    const selected = titleCandidates[Number(button.dataset.titleChoice)] || {};
    $('#gen-title').value = selected.title || '';
    state.generatorOutline = [...(selected.outline || analysis.outline || [])];
    state.generatorOutlineTitle = selected.title || '';
    renderOutlineEditor();
    toast('선택한 제목과 전용 목차를 함께 적용했습니다.');
  }));
  const currentTitle = $('#gen-title').value.trim();
  const currentTopic = titleCandidates.find((item) => (item.title || '').trim() === currentTitle) || titleCandidates[0] || {};
  state.generatorOutline = [...(currentTopic.outline || analysis.outline || [])];
  state.generatorOutlineTitle = currentTopic.title || currentTitle;
  renderOutlineEditor();
  setAuthoringStep(2);
}

function setGeneratorMode(mode) {
  const next = ['keyword', 'url', 'review'].includes(mode) ? mode : 'keyword';
  state.generatorMode = next;
  $$('[data-generator-mode]').forEach((button) => {
    const active = button.dataset.generatorMode === next;
    button.classList.toggle('active', active);
    button.setAttribute('aria-selected', String(active));
  });
  $('#generator-url-panel')?.classList.toggle('hidden', next !== 'url');
  $('#generator-review-panel')?.classList.toggle('hidden', next !== 'review');
  const labels = {keyword:'핵심 키워드', url:'URL 글의 핵심 키워드', review:'후기 제품·주제'};
  const placeholders = {
    keyword:'예: 여름철 피부 관리, 화담숲 예약',
    url:'URL을 분석하면 제목에서 키워드를 제안합니다',
    review:'예: 제로이드 선크림 사용 후기',
  };
  $('#gen-keyword-label').textContent = labels[next];
  $('#gen-keyword').placeholder = placeholders[next];
  if (next === 'review' && $('#gen-tone').value === 'auto') $('#gen-tone').value = '경험형 후기';
  if (next !== 'review' && $('#gen-tone').value === '경험형 후기') $('#gen-tone').value = 'auto';
}

async function inspectGeneratorUrl() {
  const url = $('#gen-source-url').value.trim();
  if (!url) return toast('분석할 공개 URL을 입력하세요.', true);
  const button = $('#inspect-source-url');
  button.disabled = true;
  button.textContent = '본문 확인 중…';
  try {
    const result = await api('/api/content-input/inspect', {url});
    state.generatorUrlInspection = result;
    $('#gen-source-url').value = result.url || url;
    if (!$('#gen-keyword').value.trim()) $('#gen-keyword').value = result.suggestedKeyword || '';
    if (!$('#gen-title').value.trim()) $('#gen-title').value = result.suggestedTitle || '';
    const root = $('#source-inspection-result');
    root.classList.remove('empty-panel');
    root.innerHTML = `<strong>${escapeHtml(result.title || result.domain || '공개 페이지')}</strong><small>${escapeHtml(result.domain || '')} · 본문 ${number(result.fullLength || 0)}자 · ${escapeHtml(result.notice || '')}</small><span>${escapeHtml(result.excerpt || '')}</span>`;
    toast('URL 본문을 확인했습니다. 키워드를 분석해 제목과 목차를 검토하세요.');
  } catch (error) {
    state.generatorUrlInspection = null;
    toast(error.message, true);
  } finally {
    button.disabled = false;
    button.textContent = '무료 URL 분석';
  }
}

function renderReviewPhotos() {
  const root = $('#review-photo-list');
  if (!root) return;
  root.innerHTML = state.reviewAssets.map((asset, index) => `
    <article class="review-photo-row" data-review-photo="${escapeAttr(asset.id)}">
      <img src="${escapeAttr(asset.file || asset.sourceAssetFile || '')}" alt="${escapeAttr(asset.originalFileName || `후기 사진 ${index + 1}`)}">
      <div class="review-photo-meta"><strong>${index + 1}. ${escapeHtml(asset.originalFileName || '후기 원본')}</strong><small>${number(asset.width || 0)}×${number(asset.height || 0)} · AI 재생성 없음</small><div class="review-photo-actions"><button type="button" data-review-action="up" ${index === 0 ? 'disabled' : ''} aria-label="앞으로">←</button><button type="button" data-review-action="down" ${index === state.reviewAssets.length - 1 ? 'disabled' : ''} aria-label="뒤로">→</button><button type="button" data-review-action="remove" aria-label="선택 해제">×</button></div></div>
    </article>`).join('');
  $$('[data-review-photo]', root).forEach((row) => {
    $$('[data-review-action]', row).forEach((button) => button.addEventListener('click', () => {
      const index = state.reviewAssets.findIndex((item) => item.id === row.dataset.reviewPhoto);
      if (index < 0) return;
      if (button.dataset.reviewAction === 'remove') state.reviewAssets.splice(index, 1);
      if (button.dataset.reviewAction === 'up' && index > 0) [state.reviewAssets[index - 1], state.reviewAssets[index]] = [state.reviewAssets[index], state.reviewAssets[index - 1]];
      if (button.dataset.reviewAction === 'down' && index < state.reviewAssets.length - 1) [state.reviewAssets[index + 1], state.reviewAssets[index]] = [state.reviewAssets[index], state.reviewAssets[index + 1]];
      renderReviewPhotos();
    }));
  });
}

async function uploadReviewPhotos(event) {
  const input = event.currentTarget;
  const available = Math.max(0, 5 - state.reviewAssets.length);
  const files = [...(input.files || [])].slice(0, available);
  input.value = '';
  if (!files.length) return toast(available ? '선택한 사진이 없습니다.' : '후기 사진은 최대 5장까지 선택할 수 있습니다.', true);
  try {
    for (const file of files) {
      const dataBase64 = await fileAsDataUrl(file);
      const result = await api('/api/content-input/review-image', {
        fileName:file.name, mimeType:file.type, dataBase64,
      });
      state.reviewAssets.push(result.asset);
      renderReviewPhotos();
    }
    toast(`후기 원본 사진 ${files.length}장을 등록했습니다.`);
  } catch (error) { toast(error.message, true); }
}

function renderCommunityPlatform() {
  const isTistory = state.communityPlatform === 'tistory';
  $$('.community-platform-tabs [data-community-platform]').forEach((button) => {
    const active = button.dataset.communityPlatform === state.communityPlatform;
    button.classList.toggle('active', active);
    button.setAttribute('aria-selected', String(active));
  });
  $('#community-page-sub').textContent = isTistory
    ? '티스토리 공개 검색 결과를 수집하고 글 내용을 바탕으로 댓글 초안을 만듭니다. 등록 전에는 반드시 내용을 확인하세요.'
    : '네이버 공개 검색 결과를 수집하고 글 내용을 바탕으로 댓글·서로이웃 문구 초안을 만듭니다. 등록 전에는 반드시 내용을 확인하세요.';
  $('#community-url-label').textContent = `직접 추가할 ${isTistory ? '티스토리' : '네이버'} 글 주소`;
  $('#community-url').placeholder = isTistory ? 'https://example.tistory.com/123' : 'https://blog.naver.com/blogId/글번호';
  $('#engage-neighbor-field').classList.toggle('hidden', isTistory);
  $('#engage-collect-field').classList.toggle('hidden', isTistory);
  $('#engage-collect').classList.toggle('hidden', isTistory);
  if (isTistory) $('#engage-neighbor').checked = false;
  $('#engage-platform-note').textContent = isTistory
    ? '로그인된 티스토리 세션으로 서버 브라우저에서 공감·댓글을 처리합니다. 같은 글은 성공 이력을 기준으로 다시 처리하지 않으며 글 사이에는 최소 30초 간격을 둡니다.'
    : '로그인된 네이버 세션으로 서버 브라우저에서 공감·댓글·서로이웃을 처리합니다. 같은 글은 성공 이력을 기준으로 다시 처리하지 않으며 글 사이에는 최소 30초 간격을 둡니다.';
  $('#engage-delay-help').textContent = isTistory
    ? '한 블로그에서 공감·댓글을 마친 뒤 다음 블로그로 넘어가기 전 기다립니다.'
    : '한 블로그에서 공감·댓글·서로이웃 신청을 마친 뒤 다음 블로그로 넘어가기 전 기다립니다.';
  const openBrowserButton = $('#engage-open-browser');
  if (openBrowserButton) openBrowserButton.textContent = `${isTistory ? '티스토리' : '네이버'} 소통 화면 열기`;
}

async function openEngagementBrowser() {
  const platform = state.communityPlatform === 'tistory' ? 'tistory' : 'naver';
  const role = `${platform}-engage`;
  const remoteWindow = window.open('about:blank', '_blank');
  try {
    const result = await api('/api/server-browser/open', {platform, role, mode:'session'});
    const browserUrl = result.browserUrl;
    if (!browserUrl) throw new Error('소통 브라우저 주소를 받지 못했습니다.');
    if (remoteWindow) remoteWindow.location.replace(browserUrl);
    else window.open(browserUrl, '_blank');
    toast(`${platform === 'tistory' ? '티스토리' : '네이버'} 소통 전용 화면을 열었습니다.`);
  } catch (error) {
    remoteWindow?.close();
    toast(error.message, true);
  }
}

async function switchCommunityPlatform(platform) {
  if (!['naver', 'tistory'].includes(platform) || platform === state.communityPlatform) return;
  if (state.engageTimer) {
    clearInterval(state.engageTimer);
    state.engageTimer = null;
  }
  state.communityPlatform = platform;
  state.engage = null;
  state.communityFilter = 'all';
  $$('.community-filters [data-community-filter]').forEach((button) => button.classList.toggle('active', button.dataset.communityFilter === 'all'));
  renderCommunityPlatform();
  await refreshCommunity();
}

async function clearCommunityTargets() {
  if (!state.communityTargets.length) return toast('삭제할 소통 후보가 없습니다.');
  if (!window.confirm(`소통 후보 ${number(state.communityTargets.length)}개를 모두 삭제할까요?\n댓글·공감·서로이웃 성공 이력은 중복 방지를 위해 보존됩니다.`)) return;
  const button = $('#community-clear');
  button.disabled = true;
  button.textContent = '삭제 중…';
  try {
    const result = await api('/api/neighbor/clear', {platform:state.communityPlatform});
    await refreshCommunity();
    toast(`소통 후보 ${number(result.deleted)}개를 삭제했습니다. 성공 이력은 보존됩니다.`);
  } catch (error) { toast(error.message, true); }
  finally { button.textContent = '후보 전체삭제'; }
}

async function refreshOutlineForTitle(silent = false) {
  const keyword = $('#gen-keyword').value.trim();
  const title = $('#gen-title').value.trim();
  if (!keyword || !title || (state.generatorOutlineTitle === title && state.generatorOutline.length >= 3)) return;
  const analysis = state.generatorAnalysis || {};
  const topic = (analysis.topics || []).find((item) => (item.title || '').trim() === title);
  if (topic?.outline?.length >= 3) {
    state.generatorOutline = [...topic.outline];
    state.generatorOutlineTitle = title;
    renderOutlineEditor();
    return;
  }
  if (!silent) toast('수정한 제목에 맞춰 목차를 다시 설계합니다.');
  const result = await api('/api/outline', {
    keyword,
    title,
    intent: analysis.intent || '정보형',
    relatedKeywords: analysis.relatedKeywords || analysis.suggestions || [],
    expectedQuestions: topic?.expectedQuestions || [],
  });
  state.generatorOutline = [...(result.outline || [])];
  state.generatorOutlineTitle = title;
  renderOutlineEditor();
}

function setAuthoringStep(step) {
  $$('[data-authoring-step]').forEach((item) => {
    const value = Number(item.dataset.authoringStep || 0);
    item.classList.toggle('active', value === step);
    item.classList.toggle('done', value < step);
  });
}

function renderOutlineEditor() {
  const editor = $('#outline-editor');
  const root = $('#outline-list');
  if (!editor || !root) return;
  editor.classList.remove('hidden');
  root.innerHTML = state.generatorOutline.map((heading, index) => `<div class="outline-item" data-outline-index="${index}"><span class="outline-order">${index + 1}</span><input class="input" value="${escapeAttr(heading)}" aria-label="${index + 1}번째 소제목"><div class="outline-actions"><button type="button" data-outline-action="up" aria-label="위로">↑</button><button type="button" data-outline-action="down" aria-label="아래로">↓</button><button type="button" data-outline-action="delete" aria-label="삭제">×</button></div></div>`).join('') || '<div class="empty-state compact">소제목을 추가하세요.</div>';
  $$('.outline-item', root).forEach((row) => {
    const index = Number(row.dataset.outlineIndex);
    $('input', row).addEventListener('input', (event) => { state.generatorOutline[index] = event.target.value; });
    $$('[data-outline-action]', row).forEach((button) => button.addEventListener('click', () => {
      const action = button.dataset.outlineAction;
      if (action === 'delete') state.generatorOutline.splice(index, 1);
      if (action === 'up' && index > 0) [state.generatorOutline[index - 1], state.generatorOutline[index]] = [state.generatorOutline[index], state.generatorOutline[index - 1]];
      if (action === 'down' && index < state.generatorOutline.length - 1) [state.generatorOutline[index + 1], state.generatorOutline[index]] = [state.generatorOutline[index], state.generatorOutline[index + 1]];
      renderOutlineEditor();
    }));
  });
}

function renderPipeline(stage = '', status = '') {
  const root = $('#pipeline-track');
  const current = stage === 'failed' ? -1 : (STAGE_ORDER[stage] ?? 0);
  root.innerHTML = PIPELINE.map(([key, label], index) => {
    const cls = status === 'completed' || index < current ? 'done' : index === current && status !== 'queued' ? 'active' : '';
    return `<div class="pipeline-step ${cls}">${label}</div>`;
  }).join('');
}

function generatorRequestPayload() {
  const platforms = [];
  if ($('#gen-naver').checked) platforms.push('naver');
  if ($('#gen-tistory').checked) platforms.push('tistory');
  return {
    kind: 'keyword_pipeline',
    keyword: $('#gen-keyword').value.trim(),
    title: $('#gen-title').value.trim(),
    tone: $('#gen-tone').value,
    length: 'long',
    generateImages: $('#gen-images').checked,
    imageCount: Number($('#gen-image-count').value || 3),
    platforms,
    outline: state.generatorOutline.map((item) => item.trim()).filter(Boolean),
    contentMode: state.generatorMode,
    sourceUrl: state.generatorMode === 'url' ? ($('#gen-source-url')?.value.trim() || '') : '',
    reviewNotes: state.generatorMode === 'review' ? ($('#gen-review-notes')?.value.trim() || '') : '',
    reviewAssetIds: state.generatorMode === 'review' ? state.reviewAssets.map((item) => item.id).filter(Boolean) : [],
  };
}

function renderPreflight(report) {
  const root = $('#generator-preflight');
  if (!root) return;
  const generation = report?.generationChecks || [];
  const editorRows = Object.entries(report?.editorChecks || {}).flatMap(([platform, value]) =>
    (value?.checks || []).map((item) => ({...item, platform}))
  );
  const estimate = report?.estimate || {};
  const statusLabel = (status) => status === 'pass' ? '준비' : status === 'block' ? '확인 필요' : '참고';
  root.classList.remove('hidden');
  root.innerHTML = `
    <div class="preflight-head"><div><span class="card-kicker">FREE PREFLIGHT</span><strong>유료 호출 전 준비 점검</strong></div><span class="status-pill ${report?.generationReady ? '' : 'warn'}">${report?.generationReady ? '생성 가능' : '생성 보류'}</span></div>
    <div class="preflight-grid">
      ${generation.map((item) => `<article class="preflight-check ${escapeAttr(item.status)}"><span>${statusLabel(item.status)}</span><div><strong>${escapeHtml(item.label)}</strong><small>${escapeHtml(item.detail)}</small>${item.status === 'block' && item.action ? `<small class="warn-text">${escapeHtml(item.action)}</small>` : ''}</div></article>`).join('')}
    </div>
    <details class="preflight-editor"><summary>에디터 준비 상태 · 원고 생성과는 별도</summary><div class="preflight-grid">${editorRows.map((item) => `<article class="preflight-check ${escapeAttr(item.status)}"><span>${escapeHtml(item.platform === 'tistory' ? 'T' : 'N')}</span><div><strong>${escapeHtml(item.label)}</strong><small>${escapeHtml(item.detail)}</small></div></article>`).join('')}</div></details>
    <div class="preflight-cost"><strong>예상 비용 $${Number(estimate.minimum || 0).toFixed(4)}~$${Number(estimate.maximum || 0).toFixed(4)}</strong><small>${escapeHtml(estimate.basis || '호출 전 추정치')} · 실제 비용은 글별 원장에 기록됩니다.</small></div>`;
}

async function startGenerator() {
  let requestPayload = generatorRequestPayload();
  const keyword = requestPayload.keyword;
  if (!keyword) return toast('키워드를 입력하세요.', true);
  if (requestPayload.contentMode === 'url') {
    if (!requestPayload.sourceUrl) return toast('참고할 공개 URL을 입력하세요.', true);
    if (!state.generatorUrlInspection || state.generatorUrlInspection.url !== requestPayload.sourceUrl) return toast('무료 URL 분석으로 공개 본문을 먼저 확인하세요.', true);
  }
  if (requestPayload.contentMode === 'review' && !requestPayload.reviewNotes) return toast('직접 사용한 상황과 관찰 메모를 입력하세요.', true);
  if (!requestPayload.platforms.length) return toast('발행 준비할 플랫폼을 하나 이상 선택하세요.', true);
  const button = $('#start-generator');
  button.disabled = true;
  button.classList.add('loading');
    $('.button-label', button).textContent = '작업 등록 중';
  try {
    const preflight = await api('/api/preflight', requestPayload);
    renderPreflight(preflight);
    if (!preflight.generationReady) throw new Error('유료 호출 전 준비 점검에서 확인이 필요한 항목이 있습니다.');
    await refreshOutlineForTitle(true);
    requestPayload = generatorRequestPayload();
    const result = await api('/api/jobs/start', requestPayload);
    state.activeGeneratorJob = result.job.id;
    $('#generator-status').textContent = result.job.stageLabel || '작업을 시작합니다.';
    $('#generator-result').classList.add('hidden');
    $('#generator-result').innerHTML = '';
    resetGeneratorButton();
    resetGeneratorComposer();
    toast('검토한 제목과 목차로 대기열에 등록했습니다. 다음 키워드를 계속 준비할 수 있습니다.');
    pollGeneratorJob(result.job.id);
  } catch (error) {
    toast(error.message, true);
    button.disabled = false;
    button.classList.remove('loading');
    $('.button-label', button).textContent = '검토본을 대기열에 추가';
  }
}

function resetGeneratorComposer() {
  $('#gen-keyword').value = '';
  $('#gen-title').value = '';
  if ($('#gen-source-url')) $('#gen-source-url').value = '';
  if ($('#gen-review-notes')) $('#gen-review-notes').value = '';
  state.generatorUrlInspection = null;
  state.reviewAssets = [];
  const sourceResult = $('#source-inspection-result');
  if (sourceResult) {
    sourceResult.classList.add('empty-panel');
    sourceResult.textContent = 'URL 본문은 문맥 자료와 공식 근거 후보를 구분해 기존 Evidence Catalog로 전달합니다.';
  }
  renderReviewPhotos();
  state.generatorAnalysis = null;
  $('#generator-preflight')?.classList.add('hidden');
  state.generatorOutline = [];
  state.generatorOutlineTitle = '';
  const analysis = $('#analysis-panel');
  analysis.classList.add('empty-panel');
  analysis.innerHTML = '<span>키워드를 입력하면 검색량·연관어·검색 의도를 먼저 보여드립니다.</span>';
  $('#outline-editor').classList.add('hidden');
  $('#outline-list').innerHTML = '';
  setAuthoringStep(1);
  requestAnimationFrame(() => $('#gen-keyword').focus({preventScroll:true}));
}

async function pollGeneratorJob(jobId = state.activeGeneratorJob) {
  if (!jobId || state.activeGeneratorJob !== jobId) return;
  try {
    const job = await api(`/api/jobs/${encodeURIComponent(jobId)}`);
    if (state.activeGeneratorJob !== jobId) return;
    updateGeneratorJob(job);
    if (['queued','running'].includes(job.status)) setTimeout(() => pollGeneratorJob(jobId), 1200);
  } catch (error) {
    if (state.activeGeneratorJob !== jobId) return;
    $('#generator-status').textContent = error.message;
    toast(error.message, true);
    resetGeneratorButton();
  }
}

function updateGeneratorJob(job) {
  const progress = Math.max(0, Math.min(100, Number(job.progress || 0)));
  $('#job-progress-value').textContent = `${progress}%`;
  $('#job-progress-bar').style.width = `${progress}%`;
  $('#generator-status').textContent = job.stageLabel || statusLabel(job.status);
  renderPipeline(job.stage, job.status);
  if (job.status === 'completed') {
    const draftId = job.draftId || job.result?.draftId;
    $('#generator-result').classList.remove('hidden');
    $('#generator-result').innerHTML = `<button class="btn btn-primary" data-preview="${escapeAttr(draftId)}">완성 글 확인</button><button class="btn" data-go="drafts">작성글 관리</button>`;
    $('#generator-result [data-preview]')?.addEventListener('click', () => openDraftPreview(draftId));
    $('#generator-result [data-go]')?.addEventListener('click', () => setPage('drafts'));
    toast('초안·이미지·플랫폼별 검토본이 준비되었습니다.');
    resetGeneratorButton();
    refreshDashboard();
  } else if (['failed','blocked','interrupted'].includes(job.status)) {
    const retryAvailable = job.diagnostics?.retryAvailable || job.metadata?.retryAvailable || job.recoverable;
    $('#generator-status').textContent = `실패: ${job.error || job.metadata?.blockReason || '원인을 확인하지 못했습니다.'}`;
    $('#generator-result').classList.remove('hidden');
    $('#generator-result').innerHTML = `<button class="btn" type="button" data-generator-details>오류 상세</button>${retryAvailable ? '<button class="btn btn-primary" type="button" data-generator-resume>완료 단계 유지하고 이어하기</button>' : ''}`;
    $('[data-generator-details]', $('#generator-result'))?.addEventListener('click', () => openJobDiagnostics(job.id));
    $('[data-generator-resume]', $('#generator-result'))?.addEventListener('click', (event) => resumeKeywordJob(job.id, event.currentTarget));
    toast(job.error || '글 준비에 실패했습니다.', true);
    resetGeneratorButton();
  }
}

function resetGeneratorButton() {
  const button = $('#start-generator');
  button.disabled = false;
  button.classList.remove('loading');
  $('.button-label', button).textContent = '검토본을 대기열에 추가';
}

async function refreshGeneratorStatus() {
  renderPipeline();
  if (state.activeGeneratorJob) return pollGeneratorJob(state.activeGeneratorJob);
  const active = await api('/api/jobs/active');
  const job = (active.jobs || []).find((item) => item.kind === 'keyword_pipeline');
  if (job) {
    state.activeGeneratorJob = job.id;
    updateGeneratorJob(job);
    if (['queued','running'].includes(job.status)) setTimeout(() => pollGeneratorJob(job.id), 1200);
  }
}

async function enqueueBulkJobs(scheduled = false) {
  let keywords = [...new Set($('#bulk-keywords').value.split(/\r?\n|,/).map((item) => item.trim()).filter(Boolean))];
  if (!keywords.length) return toast('한 줄에 하나씩 키워드를 입력하세요.', true);
  const platforms = [];
  if ($('#bulk-naver').checked) platforms.push('naver');
  if ($('#bulk-tistory').checked) platforms.push('tistory');
  if (!platforms.length) return toast('네이버 또는 티스토리를 하나 이상 선택하세요.', true);
  if (scheduled) {
    const targetCount = Math.max(1, Math.min(200, Number($('#schedule-target').value || 10)));
    const minIntervalMinutes = Math.max(1, Math.min(1440, Number($('#schedule-min').value || 60)));
    const maxIntervalMinutes = Math.max(minIntervalMinutes, Math.min(1440, Number($('#schedule-max').value || 120)));
    if (keywords.length < targetCount) {
      const expanded = await api('/api/schedule/expand', {keywords, targetCount});
      keywords = [...new Set((expanded.keywords || []).map((item) => String(item).trim()).filter(Boolean))].slice(0, targetCount);
      if (keywords.length < targetCount) throw new Error(`세부 주제를 ${targetCount}개까지 만들지 못했습니다. 현재 ${keywords.length}개를 찾았습니다.`);
      toast(`입력 키워드에서 서로 다른 세부 주제 ${keywords.length}개를 선정했습니다.`);
    }
    await api('/api/schedule/start', {
      targetCount,
      minIntervalMinutes,
      maxIntervalMinutes,
      autoPublish: $('#schedule-auto-publish').checked,
    });
    if (keywords.length > targetCount) keywords.splice(targetCount);
  }
  const button = $('#enqueue-bulk');
  const scheduleButton = $('#start-scheduled-publish');
  button.disabled = true;
  if (scheduleButton) scheduleButton.disabled = true;
  button.textContent = '등록 중…';
  let success = 0;
  const failures = [];
  for (const keyword of keywords) {
    try {
      await api('/api/jobs/start', {kind:'keyword_pipeline', keyword, generateImages:$('#bulk-images').checked, imageCount:Number($('#bulk-image-count').value || 3), length:$('#bulk-length').value, tone:$('#bulk-tone').value, platforms});
      success += 1;
    } catch (error) { failures.push(`${keyword}: ${error.message}`); }
  }
  button.disabled = false;
  if (scheduleButton) scheduleButton.disabled = false;
  button.textContent = '준비 시작';
  if (success) {
    $('#bulk-keywords').value = '';
    toast(`${success}개 키워드를 등록했습니다. ${scheduled ? '예약 설정에 따라 순서대로 진행됩니다.' : '현재 작업 뒤에 순서대로 진행됩니다.'}`);
  }
  if (failures.length) toast(failures[0], true);
  refreshJobQueue();
}

async function enqueueBulk() {
  try { await enqueueBulkJobs(false); } catch (error) { toast(error.message, true); }
}

async function startScheduledPublish() {
  try {
    await enqueueBulkJobs(true);
    toast($('#schedule-auto-publish').checked ? '예약 발행을 시작했습니다. 로그인 세션과 예약 시간을 기준으로 자동 진행됩니다.' : '예약 준비를 시작했습니다. 발행 전 검토 대기 상태로 유지됩니다.');
  } catch (error) { toast(error.message, true); }
}

function renderScheduleRuntime(runtime = {}) {
  const root = $('#schedule-runtime-status');
  if (!root) return;
  const next = runtime.nextExecutionAt ? ` · 다음 ${formatScheduleDate(runtime.nextExecutionAt)}${runtime.nextTitle ? ` · ${runtime.nextTitle}` : ''}` : '';
  root.className = `schedule-runtime${runtime.paused ? ' paused' : runtime.enabled ? ' running' : ''}`;
  root.textContent = `${runtime.message || '예약 상태를 확인하지 못했습니다.'} · 대기 ${number(runtime.pendingCount || 0)}건${runtime.activeCount ? ` · 진행 ${number(runtime.activeCount)}건` : ''}${next}`;
  const pauseButton = $('#pause-scheduled-publish');
  const resumeButton = $('#resume-scheduled-publish');
  if (pauseButton) pauseButton.disabled = runtime.paused || (!runtime.enabled && !runtime.activeCount);
  if (resumeButton) resumeButton.disabled = !runtime.canResume;
}

async function pauseScheduledPublish() {
  try {
    const result = await api('/api/schedule/pause');
    renderScheduleRuntime(result.state || {});
    toast('새 예약 시작을 일시정지했습니다. 이미 입력 중인 에디터는 현재 작업을 마칩니다.');
    refreshJobQueue();
  } catch (error) { toast(error.message, true); }
}

async function resumeScheduledPublish() {
  try {
    const result = await api('/api/schedule/resume');
    renderScheduleRuntime(result.state || {});
    toast('보존된 예약 작업을 재개했습니다. 지난 예약 시각은 안전한 다음 간격으로 다시 배치됩니다.');
    refreshJobQueue();
  } catch (error) { toast(error.message, true); }
}

async function refreshJobQueue() {
  const [response, scheduleRuntime] = await Promise.all([
    api('/api/jobs?limit=120'),
    api('/api/schedule/state').catch(() => ({})),
  ]);
  renderScheduleRuntime(scheduleRuntime);
  const allJobs = (response.jobs || []).filter((job) => ['keyword_pipeline','batch_generate','editor_transfer','publish_review'].includes(job.kind));
  const platformJobs = allJobs.filter((job) => ['editor_transfer','publish_review'].includes(job.kind));
  const platformDraftIds = new Set(platformJobs.map((job) => String(job.draftId || '')).filter(Boolean));
  const grouped = new Map();
  const rank = (job) => {
    if (['queued','running','waiting_editor'].includes(job.status)) return 4;
    if (job.kind === 'publish_review' && ['waiting_review','completed'].includes(job.status)) return 3;
    if (job.kind === 'editor_transfer' && job.status === 'waiting_review') return 2;
    return 1;
  };
  for (const job of platformJobs) {
    const key = `${job.draftId || job.keyword}:${job.platform || 'all'}`;
    const current = grouped.get(key);
    if (!current || rank(job) > rank(current) || (rank(job) === rank(current) && String(job.updatedAt || '') > String(current.updatedAt || ''))) grouped.set(key, job);
  }
  const jobs = allJobs.filter((job) => {
    if (job.kind === 'keyword_pipeline' && job.status === 'completed' && platformDraftIds.has(String(job.draftId || ''))) return false;
    if (['editor_transfer','publish_review'].includes(job.kind)) return grouped.get(`${job.draftId || job.keyword}:${job.platform || 'all'}`)?.id === job.id;
    return true;
  });
  state.jobs = jobs;
  const articleGroups = new Map();
  const standaloneJobs = [];
  for (const job of jobs) {
    if (['editor_transfer','publish_review'].includes(job.kind) && job.draftId) {
      const key = String(job.draftId);
      if (!articleGroups.has(key)) articleGroups.set(key, []);
      articleGroups.get(key).push(job);
    } else {
      standaloneJobs.push(job);
    }
  }
  const articleJobs = [...articleGroups.entries()].map(([draftId, entries]) => {
    const orderedEntries = [...entries].sort((left, right) => (left.platform === 'naver' ? -1 : 1) - (right.platform === 'naver' ? -1 : 1));
    const primary = orderedEntries.find((item) => item.platform === 'naver') || orderedEntries[0];
    const hasAttention = orderedEntries.some((item) => ['failed','blocked','interrupted','waiting_review','submitted_unconfirmed'].includes(item.status));
    const hasActive = orderedEntries.some((item) => ['queued','running','waiting_editor'].includes(item.status));
    const allCompleted = orderedEntries.every((item) => item.status === 'completed');
    const status = allCompleted ? 'completed' : hasAttention ? 'blocked' : hasActive ? 'queued' : primary.status;
    const scheduled = orderedEntries.find((item) => ['queued','running','waiting_editor'].includes(item.status) && item.metadata?.scheduleAt) || primary;
    const reasons = orderedEntries
      .filter((item) => ['failed','blocked','interrupted','waiting_review','submitted_unconfirmed'].includes(item.status))
      .map((item) => `${item.platform === 'tistory' ? '티스토리' : '네이버'}: ${item.metadata?.blockReason || item.stageLabel || statusLabel(item.status)}`);
    return {
      ...primary,
      id: `article:${draftId}`,
      status,
      progress: Math.min(...orderedEntries.map((item) => Number(item.progress || 0))),
      platform: '',
      platformJobs: orderedEntries,
      stageLabel: hasAttention ? '플랫폼별 확인 필요' : allCompleted ? '플랫폼 발행 완료' : '예약 발행 대기',
      metadata: {...(scheduled.metadata || {}), blockReason: reasons.join(' · ')},
    };
  });
  const displayJobs = [...articleJobs, ...standaloneJobs].sort((left, right) => String(right.createdAt || '').localeCompare(String(left.createdAt || '')));
  const root = $('#job-queue');
  const visibleJobs = displayJobs.slice(0, 12);
  const signature = jobs.map((job) => `${job.id}:${job.status}:${job.progress}:${job.stage}:${job.updatedAt || ''}:${job.metadata?.scheduleAt || ''}:${job.metadata?.autoPublish || false}:${job.metadata?.blockReason || ''}:${job.error || ''}`).join('|');
  const active = displayJobs.filter((job) => ['queued','running','waiting_editor'].includes(job.status)).length;
  const completed = displayJobs.filter((job) => job.status === 'completed').length;
  const needsReview = displayJobs.filter((job) => ['waiting_review'].includes(job.status)).length;
  const failed = displayJobs.filter((job) => ['failed','blocked','interrupted','submitted_unconfirmed'].includes(job.status)).length;
  const platformTaskCount = articleJobs.reduce((total, job) => total + job.platformJobs.length, 0);
  $('#queue-summary').textContent = `글 ${articleJobs.length} · 플랫폼 작업 ${platformTaskCount}`;
  $('#bulk-running').textContent = number(active);
  $('#bulk-completed').textContent = number(completed);
  $('#bulk-failed').textContent = number(needsReview + failed);
  if (!jobs.length) {
    state.queueSignature = '';
    root.innerHTML = '<div class="empty-state">아직 등록된 작업이 없습니다. 키워드를 입력하고 준비를 시작하세요.</div>';
    return;
  }
  if (signature === state.queueSignature) return;
  state.queueSignature = signature;
  root.innerHTML = visibleJobs.map((job) => `
    <article class="queue-item" data-job-row="${escapeAttr(job.id)}">
      <div class="queue-title"><strong title="${escapeAttr(job.title || job.keyword)}">${escapeHtml(job.title || job.keyword || kindLabel(job.kind))}</strong><small>${escapeHtml(kindLabel(job.kind))}${job.platform ? ` · ${escapeHtml(job.platform === 'tistory' ? '티스토리' : '네이버')}` : ''} · ${compactDate(job.createdAt)}</small></div>
      <div class="queue-stage"><div class="muted" title="${escapeAttr(job.metadata?.blockReason || '')}">${escapeHtml(job.stageLabel || statusLabel(job.status))}</div>${job.status === 'failed' && job.error ? `<div class="job-error" title="${escapeAttr(job.error)}">${escapeHtml(job.error)}</div>` : ''}${platformStatusMarkup(job)}${scheduleStatusMarkup(job)}<div class="queue-progress-line"><div class="mini-progress"><span style="width:${Math.max(0, Math.min(100, Number(job.progress || 0)))}%"></span></div><small>${Math.max(0, Math.min(100, Number(job.progress || 0)))}%</small></div></div>
      <div class="queue-tail"><span class="status-pill ${['failed','blocked','interrupted','submitted_unconfirmed'].includes(job.status) ? 'warn' : ''}">${statusLabel(job.status)}</span>${job.kind === 'keyword_pipeline' && ['failed','blocked','interrupted'].includes(job.status) ? `<div class="job-actions"><button class="btn btn-quiet" type="button" data-job-details="${escapeAttr(job.id)}">상세</button>${job.metadata?.retryAvailable ? `<button class="btn btn-primary" type="button" data-job-resume="${escapeAttr(job.id)}">이어하기</button>` : ''}</div>` : ''}</div>
    </article>
  `).join('');
  $$('[data-job-details]', root).forEach((button) => button.addEventListener('click', () => openJobDiagnostics(button.dataset.jobDetails)));
  $$('[data-platform-audit-job]', root).forEach((button) => button.addEventListener('click', () => openJobDiagnostics(button.dataset.platformAuditJob)));
  $$('[data-job-resume]', root).forEach((button) => button.addEventListener('click', () => resumeKeywordJob(button.dataset.jobResume, button)));
  updateScheduleCountdowns();
}

async function resumeKeywordJob(jobId, button = null) {
  if (!jobId) return;
  if (button) button.disabled = true;
  try {
    const result = await api('/api/jobs/resume', {id:jobId});
    state.activeGeneratorJob = result.job?.id || jobId;
    toast('완료된 원고·이미지는 유지하고 실패 단계부터 이어갑니다.');
    await refreshJobQueue();
    pollGeneratorJob(state.activeGeneratorJob);
  } catch (error) {
    toast(error.message, true);
    if (button) button.disabled = false;
  }
}

async function openJobDiagnostics(jobId) {
  try {
    const job = await api(`/api/jobs/${encodeURIComponent(jobId)}`);
    const diagnostics = job.diagnostics || {};
    const failure = diagnostics.failure || {};
    const checkpoints = diagnostics.checkpoints || {};
    const usage = diagnostics.usage || {};
    const events = (job.events || []).slice(0, 8);
    const packageAudit = job.metadata?.editorPackageAudit || job.metadata?.preflightPackageAudit || job.metadata?.postPublishAudit || {};
    const packageAuditChecks = Array.isArray(packageAudit.checks) ? packageAudit.checks : [];
    const packageAuditMarkup = packageAuditChecks.length ? `<section class="inspector-panel ${packageAudit.passed === true ? '' : 'warn'}"><div class="inspector-head"><span class="card-kicker">PUBLISH PACKAGE</span><strong>${packageAudit.passed === true ? '검사 통과' : '확인 필요'}</strong></div><p>${escapeHtml(packageAudit.stage === 'pre_editor' ? '에디터 입력 전 패키지' : packageAudit.url ? '실제 공개 글 재점검' : '에디터 입력 결과')} · ${escapeHtml(packageAudit.platform === 'tistory' ? '티스토리' : '네이버')}</p>${packageAuditChecks.map((item) => `<small class="${item.passed ? '' : 'warn-text'}">${item.passed ? '✓' : '!'} ${escapeHtml(item.label || item.code)} · ${escapeHtml(item.message || `${item.observed ?? '-'} / ${item.expected ?? '-'}`)}</small>`).join('')}</section>` : '';
    const root = $('#modal-root');
    root.classList.remove('hidden');
    root.innerHTML = `<section class="modal-card job-diagnostics"><header class="modal-head"><div><span class="card-kicker">JOB DIAGNOSTICS</span><h2>${escapeHtml(job.title || job.keyword || '작업 상세')}</h2><p>실패 단계와 보존된 결과, 재개 시 추가 호출 범위를 확인합니다.</p></div><button class="modal-close" aria-label="닫기">×</button></header><div class="diagnostic-grid"><section class="inspector-panel ${failure.code ? 'warn' : ''}"><div class="inspector-head"><span class="card-kicker">FAILURE</span><strong>${escapeHtml(failure.code || statusLabel(job.status))}</strong></div><p>${escapeHtml(failure.message || job.error || job.stageLabel || '오류 정보가 없습니다.')}</p><small>실패 단계 ${escapeHtml(failure.stage || job.metadata?.failedStage || job.stage || '-')}</small>${failure.action ? `<small class="warn-text">조치: ${escapeHtml(failure.action)}</small>` : ''}</section><section class="inspector-panel"><div class="inspector-head"><span class="card-kicker">CHECKPOINTS</span><strong>${number((checkpoints.stages || []).length)}개 보존</strong></div><p>${escapeHtml((checkpoints.stages || []).join(' → ') || '저장된 체크포인트 없음')}</p><small>유료 결과 보존: ${escapeHtml((checkpoints.preservedPaidStages || []).join(', ') || '없음')}</small></section>${packageAuditMarkup}<section class="inspector-panel"><div class="inspector-head"><span class="card-kicker">COST LEDGER</span><strong>$${Number(usage.estimatedCostUsd || 0).toFixed(4)} 추정</strong></div><p>호출 ${number(usage.requests || 0)}회 · 계산 가능 실제 비용 $${Number(usage.actualCostUsd || 0).toFixed(4)}</p><small>이미지 판매처 단가는 범위 추정이며 정확 비용으로 표시하지 않습니다.</small></section><section class="inspector-panel diagnostic-events"><div class="inspector-head"><span class="card-kicker">TIMELINE</span><strong>최근 단계</strong></div>${events.map((item) => `<div><span>${escapeHtml(item.stage || '-')}</span><small>${escapeHtml(item.message || item.status || '')}</small></div>`).join('') || '<p>기록된 이벤트가 없습니다.</p>'}</section></div><div class="modal-actions">${diagnostics.retryAvailable ? `<button class="btn btn-primary" type="button" data-diagnostic-resume="${escapeAttr(job.id)}">실패 단계부터 이어하기</button>` : ''}<button class="btn" type="button" data-diagnostic-close>닫기</button></div></section>`;
    $('.modal-close', root).addEventListener('click', closeModal);
    $('[data-diagnostic-close]', root).addEventListener('click', closeModal);
    $('[data-diagnostic-resume]', root)?.addEventListener('click', async (event) => {
      await resumeKeywordJob(job.id, event.currentTarget);
      closeModal();
    });
    root.addEventListener('click', (event) => { if (event.target === root) closeModal(); }, {once:true});
  } catch (error) { toast(error.message, true); }
}

function platformStatusMarkup(job) {
  if (!Array.isArray(job.platformJobs)) return '';
  return `<div class="platform-status-list">${job.platformJobs.map((item) => {
    const label = item.platform === 'tistory' ? '티스토리' : '네이버';
    const warning = ['failed','blocked','interrupted','waiting_review','submitted_unconfirmed'].includes(item.status);
    const hasAudit = Boolean(item.metadata?.editorPackageAudit || item.metadata?.preflightPackageAudit || item.metadata?.postPublishAudit);
    return hasAudit
      ? `<button type="button" class="platform-status ${warning ? 'warn' : ''}" data-platform-audit-job="${escapeAttr(item.id)}" title="발행 패키지 검사 결과 보기">${label} · ${escapeHtml(statusLabel(item.status))}</button>`
      : `<span class="platform-status ${warning ? 'warn' : ''}" title="${escapeAttr(item.metadata?.blockReason || item.stageLabel || '')}">${label} · ${escapeHtml(statusLabel(item.status))}</span>`;
  }).join('')}</div>`;
}

function scheduleStatusMarkup(job) {
  if (job.kind !== 'publish_review' && !Array.isArray(job.platformJobs)) return '';
  const source = Array.isArray(job.platformJobs)
    ? (job.platformJobs.find((item) => !['failed','blocked','interrupted','waiting_review','submitted_unconfirmed'].includes(item.status) && item.metadata?.scheduleAt) || job.platformJobs[0])
    : job;
  const metadata = source.metadata || {};
  const scheduleAt = String(metadata.scheduleAt || '');
  const blockReason = String(metadata.blockReason || '');
  const postAuditState = String(metadata.postPublishAuditState || '');
  if (postAuditState === 'needs_review') {
    const issues = metadata.postPublishAudit?.blockingIssues || [];
    return `<div class="queue-schedule blocked" title="${escapeAttr(issues.join(', '))}"><span>공개 글 확인 필요</span><strong>${escapeHtml(issues.join(' · ') || '발행 후 구조 검사에서 확인할 항목이 있습니다.')}</strong></div>`;
  }
  if (postAuditState === 'pending') {
    return `<div class="queue-schedule"><span>공개 글 재점검 예약</span><strong>${escapeHtml(metadata.postPublishAuditDueAt ? formatScheduleDate(metadata.postPublishAuditDueAt) : '대기 중')}</strong></div>`;
  }
  if (postAuditState === 'completed') {
    return '<div class="queue-schedule"><span>공개 글 점검 완료</span><strong>이미지·표·FAQ·관련 글 확인</strong></div>';
  }
  if (source.status === 'blocked') {
    const reason = blockReason || '근거 자료 검수에서 차단되어 자동발행하지 않습니다.';
    return `<div class="queue-schedule blocked" title="${escapeAttr(reason)}"><span>자동발행 중지</span><strong>${escapeHtml(reason)}</strong></div>`;
  }
  if (source.status === 'submitted_unconfirmed') {
    const reason = blockReason || '발행 제출 후 원격 완료 화면을 확인하지 못했습니다. 중복 방지를 위해 재시도 전 원격 글을 먼저 확인하세요.';
    return `<div class="queue-schedule blocked" title="${escapeAttr(reason)}"><span>발행 여부 확인 필요</span><strong>${escapeHtml(reason)}</strong></div>`;
  }
  if (!scheduleAt) return metadata.autoPublish ? '<div class="queue-schedule"><span>예약 시각 계산 중</span></div>' : '';
  return `<div class="queue-schedule" data-schedule-at="${escapeAttr(scheduleAt)}" data-auto-publish="${metadata.autoPublish ? 'true' : 'false'}"><span class="schedule-date">${escapeHtml(formatScheduleDate(scheduleAt))}</span><strong class="schedule-countdown">계산 중</strong></div>`;
}

function formatScheduleDate(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '예약 시각 미확인';
  return new Intl.DateTimeFormat('ko-KR', {month:'numeric', day:'numeric', weekday:'short', hour:'numeric', minute:'2-digit'}).format(date);
}

function countdownLabel(value, autoPublish) {
  const target = new Date(value);
  if (Number.isNaN(target.getTime())) return '시각 확인 필요';
  if (!autoPublish) return '사용자 검토 후 발행';
  const remaining = target.getTime() - Date.now();
  if (remaining <= 0) return '발행 시각 도달 · 처리 대기';
  const totalMinutes = Math.ceil(remaining / 60000);
  const days = Math.floor(totalMinutes / 1440);
  const hours = Math.floor((totalMinutes % 1440) / 60);
  const minutes = totalMinutes % 60;
  if (days) return `${days}일 ${hours}시간 ${minutes}분 남음`;
  if (hours) return `${hours}시간 ${minutes}분 남음`;
  return `${minutes}분 남음`;
}

function updateScheduleCountdowns() {
  $$('[data-schedule-at]').forEach((node) => {
    const target = $('.schedule-countdown', node);
    if (target) target.textContent = countdownLabel(node.dataset.scheduleAt, node.dataset.autoPublish === 'true');
  });
}

async function clearJobHistory() {
  if (!window.confirm('작업현황의 완료·실패·검토·중단·복구 대기 기록을 삭제할까요?\n작성글과 이미지는 삭제되지 않습니다.')) return;
  try {
    const result = await api('/api/jobs/delete', {history:true});
    toast(`작업 기록 ${number(result.deleted || 0)}개를 삭제했습니다. 글과 이미지는 유지됩니다.`);
    state.queueSignature = '';
    await refreshJobQueue();
  } catch (error) { toast(error.message, true); }
}

function kindLabel(kind) {
  return ({keyword_pipeline:'글·이미지 생성',batch_generate:'대량 글 생성',editor_transfer:'에디터 입력',publish_review:'발행 검토'}[kind] || kind || '작업');
}
function statusLabel(status) {
  return ({queued:'대기',running:'진행 중',completed:'완료',failed:'실패',waiting_editor:'에디터 대기',waiting_review:'검토 대기',blocked:'확인 필요',interrupted:'복구 대기',submitted_unconfirmed:'발행 여부 확인',cancelled:'취소'}[status] || status || '-');
}

function prepareInsightKeyword(keyword) {
  setPage('generator', {focus:false});
  $('#gen-keyword').value = keyword;
  $('#gen-keyword').focus({preventScroll:true});
  toast(`'${keyword}' 키워드를 글 작성에 넣었습니다.`);
}

function renderInsightNotice(data) {
  return `<p class="insight-notice">${escapeHtml(data.notice || '')}<span>${escapeHtml(data.source || '')} · ${escapeHtml(compactDate(data.observedAt))}</span></p>`;
}

async function loadKeywordInsightTab(tab = 'catalog', force = false) {
  state.keywordInsightTab = tab;
  $$('.insight-tab').forEach((button) => {
    const active = button.dataset.insightTab === tab;
    button.classList.toggle('active', active);
    button.setAttribute('aria-selected', String(active));
  });
  const catalog = $('#keyword-catalog-panel');
  const panel = $('#keyword-insight-panel');
  catalog.hidden = tab !== 'catalog';
  panel.classList.toggle('active', tab !== 'catalog');
  if (tab === 'catalog') return loadKeywordCatalog(state.keywordPage);
  if (tab === 'smartblock') {
    panel.innerHTML = `<section class="card smartblock-tool"><div><span class="card-kicker">ON-DEMAND CHECK</span><h2>스마트블록 후보 진단</h2><p>네이버 통합검색의 공개 화면 신호와 연관 키워드 구조를 현재 시점에 확인합니다.</p></div><form id="smartblock-form" class="search-line"><input id="smartblock-keyword" class="input" placeholder="예: 화담숲 예약" autocomplete="off"><button class="btn btn-primary" type="submit">후보 확인</button></form><div id="smartblock-result" class="smartblock-result empty-state compact">키워드를 입력하면 필요할 때만 검색 화면을 확인합니다.</div></section>`;
    $('#smartblock-form').addEventListener('submit', runSmartblockCheck);
    return;
  }
  if (tab === 'drugs') {
    return loadDrugKeywordInsights('', force);
  }
  if (!force && state.keywordInsightCache[tab]) return renderKeywordInsightRows(tab, state.keywordInsightCache[tab]);
  panel.innerHTML = '<section class="card insight-loading"><span class="loading-orb"></span><strong>키워드 신호를 불러오는 중입니다.</strong></section>';
  const path = tab === 'realtime' ? '/api/keyword-insights/realtime?limit=30' : '/api/keyword-insights/golden?limit=50';
  const data = await api(path);
  state.keywordInsightCache[tab] = data;
  renderKeywordInsightRows(tab, data);
}

async function loadDrugKeywordInsights(query = '', force = false) {
  const panel = $('#keyword-insight-panel');
  const cacheKey = `drugs:${query.trim()}`;
  panel.innerHTML = `<section class="card drug-discovery-head"><div><span class="card-kicker">OFFICIAL DRUG DISCOVERY</span><h2>오늘의 의약품 글 후보</h2><p>기작성 제품은 제외하고 제형을 고르게 섞습니다. 검색하면 식약처 전체 데이터에서 제품명을 직접 확인합니다.</p></div><form id="drug-insight-form" class="search-line"><input id="drug-insight-query" class="input" value="${escapeAttr(query)}" placeholder="식약처 제품명 직접 검색, 예: 타이레놀정" autocomplete="off"><button class="btn btn-primary" type="submit">검색</button></form></section><section class="card insight-loading"><span class="loading-orb"></span><strong>공식 제품 매칭을 확인하는 중입니다.</strong></section>`;
  $('#drug-insight-form').addEventListener('submit', (event) => {
    event.preventDefault();
    loadDrugKeywordInsights($('#drug-insight-query').value.trim(), true).catch((error) => toast(error.message, true));
  });
  let data = !force ? state.keywordInsightCache[cacheKey] : null;
  if (!data) {
    const params = new URLSearchParams({q:query.trim(), limit:'12'});
    data = await api(`/api/keyword-insights/drugs?${params.toString()}`);
    state.keywordInsightCache[cacheKey] = data;
  }
  renderDrugKeywordInsights(data, query);
}

function renderDrugKeywordInsights(data, query = '') {
  const panel = $('#keyword-insight-panel');
  const rows = data.keywords || [];
  panel.innerHTML = `<section class="card drug-discovery-head"><div><span class="card-kicker">OFFICIAL DRUG DISCOVERY</span><h2>${data.mode === 'direct-search' ? '식약처 제품명 검색 결과' : '오늘의 의약품 글 후보'}</h2><p>${data.mode === 'direct-search' ? '로컬 키워드 목록에 없어도 식약처 전체 데이터에서 직접 찾습니다.' : '기작성 제품은 제외하고 제형을 고르게 섞어 오늘 살펴볼 후보를 보여줍니다.'}</p></div><form id="drug-insight-form" class="search-line"><input id="drug-insight-query" class="input" value="${escapeAttr(query)}" placeholder="식약처 제품명 직접 검색, 예: 타이레놀정" autocomplete="off"><button class="btn btn-primary" type="submit">검색</button></form></section>${renderInsightNotice(data)}${!data.configured ? '<section class="card empty-state">식약처 공공데이터 인증키가 연결되지 않았습니다. 플랫폼·설정에서 먼저 연결해 주세요.</section>' : !rows.length ? `<section class="card empty-state">${query ? '식약처에서 일치하는 제품을 찾지 못했습니다. 포장에 적힌 정확한 제품명으로 다시 검색해 주세요.' : '기작성 제품을 제외한 오늘의 공식 확인 후보가 없습니다.'}</section>` : `<section class="drug-opportunity-grid">${rows.map((row) => `<article class="card drug-opportunity-card"><div class="drug-card-head"><div><span class="status-badge success">식약처 확인</span><h3>${escapeHtml(row.productName)}</h3><p>${escapeHtml(row.manufacturer || '업체 정보 확인')} ${row.dosageForm ? `· ${escapeHtml(row.dosageForm)}` : ''}</p>${row.officialProductName && row.officialProductName !== row.productName ? `<p class="drug-official-name" title="${escapeAttr(row.officialProductName)}">공식 매칭 ${escapeHtml(row.officialProductName)}</p>` : ''}</div><div class="drug-demand"><strong>${row.demandAvailable ? number(row.totalSearch) : '공식'}</strong><span>${row.demandAvailable ? '월 검색/수요' : '직접 검색'}</span></div></div><div class="drug-metrics"><span>검색 제품 ${escapeHtml(row.keyword)}</span>${row.demandAvailable ? `<span>월 발행 ${number(row.monthlyBlogIssue)}</span><span>기회 ${number(row.opportunityScore)}</span>` : '<span>로컬 수요 데이터 없음</span>'}</div>${(row.ingredients || []).length ? `<p class="drug-ingredients"><strong>확인된 주성분</strong> ${escapeHtml(row.ingredients.slice(0, 3).join(', '))}</p>` : ''}<div class="drug-topic-list">${(row.topics || []).map((topic) => `<button type="button" class="drug-topic" data-drug-product="${escapeAttr(row.keyword)}" data-drug-topic="${escapeAttr(topic.title)}"><span>${escapeHtml(topic.kind)}</span>${escapeHtml(topic.title)}</button>`).join('')}</div><button class="btn btn-primary drug-prepare" type="button" data-use-keyword="${escapeAttr(row.keyword)}">이 제품으로 글 준비</button></article>`).join('')}</section>`}`;
  $('#drug-insight-form').addEventListener('submit', (event) => {
    event.preventDefault();
    loadDrugKeywordInsights($('#drug-insight-query').value.trim(), true).catch((error) => toast(error.message, true));
  });
  $$('[data-use-keyword]', panel).forEach((button) => button.addEventListener('click', () => prepareInsightKeyword(button.dataset.useKeyword)));
  $$('[data-drug-topic]', panel).forEach((button) => button.addEventListener('click', () => {
    prepareInsightKeyword(button.dataset.drugProduct);
    toast(`추천 각도: ${button.dataset.drugTopic}`);
  }));
}

function renderKeywordInsightRows(tab, data) {
  const panel = $('#keyword-insight-panel');
  const rows = data.keywords || [];
  const heading = tab === 'realtime' ? '지금 검색이 빠르게 늘어난 주제' : '수요 대비 공급 기회가 좋은 키워드';
  const kicker = tab === 'realtime' ? 'LIVE SIGNAL' : 'LOCAL GOLD SCORE';
  panel.innerHTML = `<section class="card insight-summary"><div><span class="card-kicker">${kicker}</span><h2>${heading}</h2></div><button class="btn btn-quiet" data-refresh-insight="${tab}">${tab === 'realtime' ? '새로고침' : '다시 계산'}</button></section>${renderInsightNotice(data)}${tab === 'realtime' ? `<section class="card table-card"><div class="table-wrap"><table class="data-table insight-table"><thead><tr><th>순위</th><th>키워드</th><th>급상승 규모</th><th>관찰 시각</th><th></th></tr></thead><tbody>${rows.map((row) => `<tr><td class="rank-cell">${number(row.rank)}</td><td class="keyword-name">${escapeHtml(row.keyword)}</td><td>${escapeHtml(row.trafficLabel)}</td><td>${escapeHtml(compactDate(row.published))}</td><td><button class="btn btn-quiet insight-use" data-use-keyword="${escapeAttr(row.keyword)}">글 준비</button></td></tr>`).join('')}</tbody></table></div></section>` : `<section class="golden-grid">${rows.map((row) => `<article class="golden-card"><div class="golden-score"><strong>${number(row.goldenScore)}</strong><span>점</span></div><div class="golden-content"><div class="golden-title"><h3>${escapeHtml(row.keyword)}</h3><span class="trend-chip">${escapeHtml(row.trendLabel)}</span></div><p>${row.measurement_mode === 'signal' ? `수요 신호 ${number(row.demand_signal)}점` : `월 검색 ${number(row.total_search)} · 월 발행 ${number(row.monthly_blog_issue)}`}</p><div class="score-parts"><span>수요 ${number(row.scoreBreakdown?.demand)}</span><span>공급기회 ${number(row.scoreBreakdown?.supplyOpportunity)}</span><span>${escapeHtml(row.confidence)}</span></div></div><button class="btn btn-quiet insight-use" data-use-keyword="${escapeAttr(row.keyword)}">글 준비</button></article>`).join('')}</section>`}`;
  $$('[data-use-keyword]', panel).forEach((button) => button.addEventListener('click', () => prepareInsightKeyword(button.dataset.useKeyword)));
  $('[data-refresh-insight]', panel)?.addEventListener('click', (event) => loadKeywordInsightTab(event.currentTarget.dataset.refreshInsight, true).catch((error) => toast(error.message, true)));
}

async function runSmartblockCheck(event) {
  event.preventDefault();
  const keyword = $('#smartblock-keyword').value.trim();
  if (!keyword) return toast('확인할 키워드를 입력하세요.', true);
  const root = $('#smartblock-result');
  root.className = 'smartblock-result';
  root.innerHTML = '<span class="loading-orb"></span> 검색 화면 신호를 확인하고 있습니다.';
  try {
    const data = await api('/api/keyword-insights/smartblock', {keyword});
    const label = data.status === 'candidate' ? '후보 신호 있음' : data.status === 'not_observed' ? '현재 신호 미관찰' : '판정 보류';
    root.innerHTML = `<div class="smartblock-verdict"><strong>${escapeHtml(label)}</strong><span>신뢰도 ${number(data.confidence)}%</span></div><p>${escapeHtml(data.notice)}</p><div class="signal-list">${(data.signals || []).map((signal) => `<span>${escapeHtml(signal)}</span>`).join('')}</div><div class="related-chip-list">${(data.related || []).map((item) => `<button type="button" data-use-keyword="${escapeAttr(item)}">${escapeHtml(item)}</button>`).join('')}</div>`;
    $$('[data-use-keyword]', root).forEach((button) => button.addEventListener('click', () => prepareInsightKeyword(button.dataset.useKeyword)));
  } catch (error) {
    root.innerHTML = `<p class="error-text">${escapeHtml(error.message)}</p>`;
  }
}

async function loadKeywordCatalog(page = 1) {
  state.keywordPage = Math.max(1, page);
  const params = new URLSearchParams({q:state.keywordQuery, tier:state.keywordTier || 'all', sort:'total', direction:'desc', page:String(state.keywordPage), limit:'60'});
  const data = await api(`/api/keyword-intelligence?${params.toString()}`);
  state.keywordPages = data.pages || 1;
  $('#catalog-meta').textContent = `총 ${number(data.catalogTotal)}건 · ${data.source || '로컬 데이터'}`;
  const root = $('#keyword-table-body');
  if (!(data.keywords || []).length) {
    root.innerHTML = '<tr><td colspan="7"><div class="empty-state">조건에 맞는 키워드가 없습니다.</div></td></tr>';
  } else {
    root.innerHTML = data.keywords.map((row) => `
      <tr data-keyword="${escapeAttr(row.keyword)}">
        <td><span class="grade-badge grade-${escapeAttr(row._tier_name)}">${escapeHtml(row._tier_name)}</span></td>
        <td class="keyword-name"><span>${escapeHtml(row.keyword)}</span>${(row.related_keywords || []).length ? `<button class="related-icon" type="button" data-related-keyword="${escapeAttr(row.keyword)}" title="연관 키워드 보기" aria-label="${escapeAttr(row.keyword)} 연관 키워드">⛓</button>` : ''}</td><td>${row.measurement_mode === 'signal' ? `<span class="signal-value">수요 ${number(row.demand_signal)}점</span>` : number(row.total_search)}</td><td>${row.publication_available === false ? '-' : number(row.monthly_blog_issue)}</td><td>${row.measurement_mode === 'signal' ? '-' : number(row.pc_search)}</td><td>${row.measurement_mode === 'signal' ? '-' : number(row.mobile_search)}</td><td>${number(row.opportunity_score)}</td>
      </tr>
    `).join('');
    $$('tr[data-keyword]', root).forEach((row) => row.addEventListener('click', () => {
      $('#single-keyword').value = row.dataset.keyword;
      setPage('kwsearch');
      searchSingleKeyword();
    }));
    $$('[data-related-keyword]', root).forEach((button) => button.addEventListener('click', (event) => {
      event.stopPropagation();
      const row = data.keywords.find((item) => item.keyword === button.dataset.relatedKeyword);
      openRelatedKeywords(button.dataset.relatedKeyword, row?.related_keywords || []);
    }));
  }
  renderKeywordPager();
}

async function collectKeywordSignals() {
  const input = $('#catalog-search');
  const keywords = input.value.split(/,|\r?\n/).map((item) => item.trim()).filter(Boolean);
  if (!keywords.length) return toast('수집할 기준 키워드를 입력하세요. 쉼표로 여러 개를 넣을 수 있습니다.', true);
  const button = $('#catalog-collect');
  const note = $('#catalog-collect-note');
  button.disabled = true;
  button.textContent = '수집 시작 중…';
  try {
    const response = await api('/api/keyword-catalog/refresh', {keywords, candidateLimit:Math.min(40, Math.max(12, keywords.length * 12))});
    const jobId = response.job?.id;
    if (!jobId) throw new Error('수집 작업 ID를 받지 못했습니다.');
    while (true) {
      const job = await api(`/api/jobs/${encodeURIComponent(jobId)}`);
      note.textContent = `${job.stageLabel || '수집 중'} · ${Math.max(0, Math.min(100, Number(job.progress || 0)))}%`;
      if (job.status === 'completed') {
        note.textContent = `${job.stageLabel} · 공식 검색량이 아닌 공개 검색 수요 신호는 별도로 표시됩니다.`;
        state.keywordQuery = keywords[0];
        await loadKeywordCatalog(1);
        toast(job.stageLabel || '자체 키워드 데이터 수집을 완료했습니다.');
        break;
      }
      if (job.status === 'failed') throw new Error(job.error || job.stageLabel || '수집에 실패했습니다.');
      await new Promise((resolve) => setTimeout(resolve, 1200));
    }
  } catch (error) {
    note.textContent = `수집 실패: ${error.message}`;
    toast(error.message, true);
  } finally {
    button.disabled = false;
    button.textContent = '자체 데이터 수집';
  }
}

function openRelatedKeywords(keyword, related) {
  const root = $('#modal-root');
  const items = [...new Set((related || []).map((item) => String(item).trim()).filter(Boolean))].slice(0, 24);
  root.classList.remove('hidden');
  root.innerHTML = `<section class="modal-card related-modal"><header class="modal-head"><div><span class="card-kicker">RELATED KEYWORDS</span><h2>⛓ “${escapeHtml(keyword)}” 연관 키워드</h2></div><button class="modal-close" aria-label="닫기">×</button></header><p class="muted related-modal-note">클릭하면 키워드 검색 화면에서 해당 세부 키워드를 바로 확인합니다.</p><div class="chip-row related-chip-list">${items.map((item) => `<button class="chip" type="button" data-use-related="${escapeAttr(item)}">${escapeHtml(item)}</button>`).join('') || '<span class="muted">연관 키워드가 없습니다.</span>'}</div></section>`;
  $('.modal-close', root).addEventListener('click', closeModal);
  root.addEventListener('click', (event) => { if (event.target === root) closeModal(); }, {once:true});
  $$('[data-use-related]', root).forEach((button) => button.addEventListener('click', () => {
    $('#single-keyword').value = button.dataset.useRelated;
    closeModal();
    setPage('kwsearch');
    searchSingleKeyword();
  }));
}

function renderKeywordPager() {
  const root = $('#keyword-pager');
  const start = Math.max(1, state.keywordPage - 2);
  const end = Math.min(state.keywordPages, start + 4);
  const pages = [];
  if (state.keywordPage > 1) pages.push(`<button data-page="${state.keywordPage - 1}">‹</button>`);
  for (let page = start; page <= end; page++) pages.push(`<button class="${page === state.keywordPage ? 'active' : ''}" data-page="${page}">${page}</button>`);
  if (state.keywordPage < state.keywordPages) pages.push(`<button data-page="${state.keywordPage + 1}">›</button>`);
  root.innerHTML = pages.join('');
  $$('button', root).forEach((button) => button.addEventListener('click', () => loadKeywordCatalog(Number(button.dataset.page))));
}

async function searchSingleKeyword() {
  const keyword = $('#single-keyword').value.trim();
  if (!keyword) return toast('검색할 키워드를 입력하세요.', true);
  const root = $('#keyword-snapshot');
  root.classList.remove('empty-panel');
  root.innerHTML = '<div class="empty-state">키워드 데이터를 조회하고 있습니다…</div>';
  try {
    const data = await api('/api/keyword-search', {keyword});
    const metrics = data.metrics || {};
    const signalMode = metrics.measurement_mode === 'signal';
    const legacyMode = metrics.measurement_mode === 'legacy';
    const related = data.related || metrics.related_keywords || [];
    const evidence = data.keywordEvidence || {};
    const candidates = data.candidates || [];
    const overlap = data.contentOverlap || {};
    const history = data.history || [];
    const confidenceLabel = evidence.confidence === 'high' ? '높음' : evidence.confidence === 'medium' ? '보통' : evidence.confidence === 'low' ? '낮음' : '측정 없음';
    const freshnessLabel = evidence.fresh ? '유효한 관찰값' : evidence.observedAt ? '갱신 필요' : '관찰 시각 없음';
    root.innerHTML = `
      <section class="card">
        <div class="snapshot-head"><div><span class="card-kicker">SEARCH SNAPSHOT</span><h2>${escapeHtml(data.requestedKeyword || keyword)}</h2><p class="muted">${escapeHtml((data.providers || []).join(' · ') || data.source || '측정 자료 없음')}</p></div><span class="grade-badge grade-${escapeAttr(metrics._tier_name || 'DATA')}">${escapeHtml(metrics._tier_name || (data.found ? 'DATA' : 'NO DATA'))}</span></div>
        ${!data.found ? `<div class="keyword-match-alert"><strong>정확히 일치하는 측정값이 없습니다.</strong><span>다른 키워드의 수치를 대신 붙이지 않았습니다. 아래 유사 후보는 직접 선택할 때만 조회됩니다.</span></div>` : ''}
        <div class="snapshot-grid">
          <div class="snapshot-card"><span>${signalMode ? '공개 수요 신호' : '월간 검색량'}</span><strong>${data.found ? (signalMode ? `${number(metrics.demand_signal)}점` : number(metrics.total_search)) : '-'}</strong></div>
          <div class="snapshot-card"><span>PC / Mobile</span><strong>${data.found && !signalMode ? `${number(metrics.pc_search)} / ${number(metrics.mobile_search)}` : '-'}</strong></div>
          <div class="snapshot-card"><span>월간 발행량</span><strong>${data.found && metrics.publication_available !== false ? number(metrics.monthly_blog_issue) : '-'}</strong></div>
          <div class="snapshot-card"><span>공급 포화도</span><strong>${data.found ? escapeHtml(data.saturation?.label || '계산 불가') : '-'}</strong><small>${data.saturation?.value != null ? `검색 1천회당 발행 ${number(data.saturation.value)}` : ''}</small></div>
        </div>
        <div class="keyword-evidence-grid">
          <article><span>자료 신뢰도</span><strong>${escapeHtml(confidenceLabel)}</strong><small>${escapeHtml(freshnessLabel)}</small></article>
          <article><span>관찰 시각</span><strong>${escapeHtml(evidence.observedAt ? compactDate(evidence.observedAt) : '기록 없음')}</strong><small>${escapeHtml(evidence.source && evidence.source !== 'none' ? evidence.source : '출처 없음')}</small></article>
          <article><span>내 글 중복 위험</span><strong>${overlap.level === 'high' ? '높음' : overlap.level === 'medium' ? '주의' : '낮음'}</strong><small>${number(overlap.count || 0)}건 유사</small></article>
          <article><span>작성 분야</span><strong>${escapeHtml((data.authorityCategories || []).join(' · ') || '직접 입력')}</strong><small>분야 일치 여부</small></article>
        </div>
        ${history.length > 1 ? `<div class="keyword-history"><span class="card-kicker">OBSERVATION HISTORY</span><div>${history.slice(-8).map((item) => `<span title="${escapeAttr(item.observed_date || item.observed_at || '')}" style="--history-value:${Math.max(8, Math.min(100, Number(item.opportunity || item.demand_signal || 0)))}%"></span>`).join('')}</div><small>최근 ${number(history.length)}회 관찰의 기회·수요 신호</small></div>` : ''}
        ${candidates.length && !data.found ? `<div class="related-panel candidate-panel"><span class="card-kicker">SIMILAR, NOT SUBSTITUTED</span><p>아래 값은 요청 키워드의 수치가 아닙니다.</p><div class="chip-row">${candidates.map((item) => `<button class="chip" data-candidate="${escapeAttr(item.keyword)}">${escapeHtml(item.keyword)}</button>`).join('')}</div></div>` : ''}
        <div class="related-panel"><span class="card-kicker">RELATED KEYWORDS</span><div class="chip-row">${related.slice(0,18).map((item) => `<button class="chip" data-related="${escapeAttr(item)}">${escapeHtml(item)}</button>`).join('') || '<span class="muted">연관 키워드가 없습니다.</span>'}</div></div>
        <div class="composer-actions"><span class="guard-note">${legacyMode ? '이전 자료라 출처·관찰 시각이 없어 수치 신뢰도가 낮습니다. 글 작성은 가능하지만 수치 인용은 피하세요.' : signalMode ? '수요 신호와 기회점수는 자동완성·공개 발행량으로 계산한 추정치이며 공식 검색량이 아닙니다.' : data.measurementNotice}</span><button class="btn btn-primary" id="write-searched-keyword">이 키워드로 글 작성</button></div>
      </section>`;
    $$('[data-related]', root).forEach((button) => button.addEventListener('click', () => { $('#single-keyword').value = button.dataset.related; searchSingleKeyword(); }));
    $$('[data-candidate]', root).forEach((button) => button.addEventListener('click', () => { $('#single-keyword').value = button.dataset.candidate; searchSingleKeyword(); }));
    $('#write-searched-keyword')?.addEventListener('click', () => { $('#gen-keyword').value = data.requestedKeyword || keyword; setPage('generator'); analyzeKeyword(); });
  } catch (error) {
    root.innerHTML = `<div class="empty-state">${escapeHtml(error.message)}</div>`;
  }
}

async function refreshBlogCheck() {
  const input = $('#blog-check-input');
  const platform = $('#blog-check-platform')?.value || 'naver';
  if (input && !input.value.trim()) input.value = platform === 'tistory' ? (state.config?.tistory?.blogUrl || state.config?.tistory?.blogName || '') : (state.config?.account?.blogId || '');
}

function renderBlogCheckResult(data) {
  const root = $('#blog-check-result');
  const recent = data.recent || [];
  const contentMetrics = data.contentMetrics || {};
  const indexedLabel = data.searchAvailable ? number(data.indexedCount) : '확인 불가';
  const sourceState = data.platform === 'tistory' ? (data.rssUsed || data.sitemapAvailable ? `확인 ${number(data.sitemapCount || data.recentCount)}` : '제한됨') : (data.searchAvailable ? '완료' : '제한됨');
  const technical = data.technicalChecks || {};
  const technicalRows = Object.entries(technical).filter(([key]) => !['note','robotsError'].includes(key)).map(([key, value]) => `<span class="status-pill ${['pass','platform_managed'].includes(String(value)) ? '' : 'warn'}">${escapeHtml(key)}: ${escapeHtml(String(value))}</span>`).join('');
  root.innerHTML = `<div class="blog-check-summary"><div class="snapshot-card"><span>공개 최근 글</span><strong>${number(data.recentCount)}</strong></div><div class="snapshot-card"><span>${escapeHtml(data.indexLabel || '검색 표본 노출')}</span><strong>${indexedLabel}</strong></div><div class="snapshot-card"><span>실본문 평균 글자수</span><strong>${contentMetrics.measuredCount ? number(contentMetrics.averageCharCountNoWhitespace) : '-'}</strong><small>공백 제외 · ${number(contentMetrics.measuredCount)}건</small></div><div class="snapshot-card"><span>실본문 평균 이미지</span><strong>${contentMetrics.measuredCount ? number(contentMetrics.averageImageCount) : '-'}</strong></div><div class="snapshot-card"><span>${escapeHtml(data.sourceLabel || '공개 자료 점검')}</span><strong>${sourceState}</strong></div></div><p class="guard-note blog-check-note">${escapeHtml(data.note || '검색 결과 한 페이지를 이용한 표본이며 실제 색인·순위·조회수를 보장하지 않습니다.')}</p><div class="related-panel"><span class="card-kicker">TECHNICAL READINESS</span><div class="chip-row">${technicalRows || '<span class="muted">플랫폼 기술 상태를 확인하지 못했습니다.</span>'}</div><small class="muted">${escapeHtml(technical.note || '실제 색인 확정은 플랫폼의 Search Console·관리 도구에서 확인하세요.')}</small></div><div class="table-wrap"><table class="data-table blog-check-table"><thead><tr><th>최근 공개 글</th><th>실본문 글자수</th><th>이미지</th><th>구분 제목</th><th>검색 표본</th></tr></thead><tbody>${recent.map((item) => { const measured = item.contentMetrics || {}; return `<tr><td><a href="${escapeAttr(item.url)}" target="_blank" rel="noreferrer">${escapeHtml(item.title)}</a><small>${escapeHtml(item.published || '')}</small></td><td>${measured.available ? number(measured.charCountNoWhitespace) : '-'}</td><td>${measured.available ? number(measured.imageCount) : '-'}</td><td>${measured.available ? number(measured.headingComponents) : '-'}</td><td><span class="status-pill ${item.indexed === false ? 'warn' : ''}">${item.indexed === true ? '표본 노출 확인' : item.indexed === false ? '이 표본에는 없음' : '점검 불가'}</span></td></tr>`; }).join('') || '<tr><td colspan="5"><div class="empty-state">공개 홈에서 최근 글 링크를 찾지 못했습니다.</div></td></tr>'}</tbody></table></div>`;
}

async function runBlogCheck() {
  const blog = $('#blog-check-input').value.trim();
  const platform = $('#blog-check-platform')?.value || 'naver';
  if (!blog) return toast(`${platform === 'tistory' ? '티스토리' : '네이버'} 블로그 주소를 입력하세요.`, true);
  const button = $('#run-blog-check');
  const root = $('#blog-check-result');
  button.disabled = true;
  button.textContent = '점검 중…';
  root.innerHTML = `<div class="empty-state">공개 글과 ${platform === 'tistory' ? 'Google' : '네이버'} 검색 표본을 비교하고 있습니다…</div>`;
  try {
    const data = await api('/api/blog-check', {blog, platform});
    if (!data.ok) throw new Error(data.error || '블로그 점검에 실패했습니다.');
    renderBlogCheckResult(data);
    toast(`최근 공개 글 ${number(data.recentCount)}개 점검을 완료했습니다.`);
  } catch (error) {
    root.innerHTML = `<div class="empty-state">${escapeHtml(error.message)}</div>`;
    toast(error.message, true);
  } finally {
    button.disabled = false;
    button.textContent = '점검 시작';
  }
}

function draftNeedsReview(post) {
  const stateValue = post.qualityState || post.qualityGate?.state || post.qualityGate?.status || '';
  if (stateValue) return stateValue !== 'publish_ready';
  return ((post.checks || {}).checks || []).some((check) => ['차단','확인 필요'].includes(check.status));
}

const QUALITY_STATE_LABELS = {
  hard_block:'자동발행 보류', manual_hold:'자동발행 검토',
  pass_unapproved:'수동 준비 가능', publish_ready:'자동발행 준비 완료',
};

const QUALITY_REASON_LABELS = {
  price_claim_without_evidence:'가격 비교 근거 부족',
  efficacy_claim_without_evidence:'효과 표현 근거 부족',
  numeric_claim_without_evidence:'수치 표현 근거 부족',
  numeric_claim_without_exact_supported_value:'수치 근거 불일치',
  diagnosis_claim_without_evidence:'진단 관련 표현 근거 부족',
  treatment_claim_without_evidence:'치료 관련 표현 근거 부족',
  dosage_claim_without_evidence:'용법·용량 표현 근거 부족',
  side_effect_claim_without_evidence:'부작용 표현 근거 부족',
  risk_reduction_claim_without_evidence:'위험 감소 표현 근거 부족',
  authoritative_evidence_required:'공식 근거 필요',
  required_domain_review_missing:'건강·전문 주제 검토 필요',
  general_claim_without_evidence:'일반 사실 근거 확인',
  actual_image_not_inspected:'이미지 자동 분석 미완료',
  representative_image_requires_approval:'대표 이미지 최종 확인 필요',
  representative_image_not_inspected:'대표 이미지 확인 필요',
  representative_image_missing:'대표 이미지 미지정',
  image_fit_below_reuse_threshold:'이미지와 문단의 관련성 확인',
  empty_outline:'목차 구조 확인',
};

function qualityStateLabel(gate = {}) {
  const value = gate.state || gate.status || '';
  return QUALITY_STATE_LABELS[value] || value || '검수 정보 없음';
}

function gateReasonCode(item) {
  const code = typeof item === 'string' ? item : String(item?.code || item?.message || '확인 필요');
  const label = QUALITY_REASON_LABELS[code] || code;
  const count = typeof item === 'object' ? Number(item?.count || 1) : 1;
  return count > 1 ? `${label} ${count}건` : label;
}

function gateReasonList(items = []) {
  const counts = new Map();
  items.forEach((item) => {
    const code = typeof item === 'string' ? item : String(item?.code || item?.message || '확인 필요');
    const label = QUALITY_REASON_LABELS[code] || code;
    counts.set(label, (counts.get(label) || 0) + Number(typeof item === 'object' ? item?.count || 1 : 1));
  });
  return [...counts.entries()].map(([label, count]) => count > 1 ? `${label} ${count}건` : label);
}

async function refreshDrafts() {
  state.posts = await api('/api/posts?summary=1');
  $('#nav-draft-count').textContent = number(state.posts.length);
  const needle = $('#draft-search')?.value.trim().toLowerCase() || '';
  const list = state.posts.filter((post) => {
    const review = draftNeedsReview(post);
    if (state.draftFilter === 'ready' && review) return false;
    if (state.draftFilter === 'review' && !review) return false;
    return !needle || `${post.title || ''} ${post.keyword || ''}`.toLowerCase().includes(needle);
  });
  const root = $('#draft-list');
  if (!list.length) {
    root.innerHTML = '<div class="empty-state">표시할 작성글이 없습니다.</div>';
    return;
  }
  root.innerHTML = list.map((post) => {
    const review = draftNeedsReview(post);
    const imageCount = Number(post.generatedImageCount ?? (post.generatedImages || []).filter((item) => item.status === 'generated' || item.file).length);
    const gateStatus = post.qualityState || post.qualityGate?.state || post.qualityGate?.status || '';
    const gateLabel = qualityStateLabel({state:gateStatus});
    const hasTistory = (post.platforms || []).includes('tistory');
    const tistoryTitle = post.platformTitles?.tistory || '';
    const platformBadges = `<span class="status-pill">네이버 원고</span>${hasTistory ? '<span class="status-pill">티스토리 별도 원고</span>' : '<span class="status-pill warn">티스토리 미생성</span>'}`;
    const tistoryAction = hasTistory
      ? '<button class="primary-action" data-action="tistory">티스토리 준비</button>'
      : '<button class="primary-action" data-action="tistory-regenerate">티스토리 재시도</button>';
    return `
      <article class="draft-row" data-draft-id="${escapeAttr(post.id)}">
        <div class="draft-main"><div><strong class="draft-title" title="${escapeAttr(post.title)}">${escapeHtml(post.title || '제목 없음')}</strong>${tistoryTitle ? `<small class="draft-platform-title">티스토리 · ${escapeHtml(tistoryTitle)}</small>` : ''}<div class="draft-meta"><span>${escapeHtml(post.keyword || '-')}</span><span>이미지 ${imageCount}장</span><span>${compactDate(post.updatedAt || post.createdAt)}</span>${platformBadges}<span class="status-pill${gateStatus === 'publish_ready' ? '' : ' warn'}">${escapeHtml(gateLabel)}</span></div></div></div>
        <div class="draft-actions"><button data-action="preview">미리보기</button><button class="primary-action" data-action="naver">네이버 준비</button>${tistoryAction}<button data-action="delete" title="삭제">×</button></div>
      </article>`;
  }).join('');
  $$('.draft-row', root).forEach((row) => {
    const id = row.dataset.draftId;
    $('[data-action="preview"]', row).addEventListener('click', () => openDraftPreview(id));
    $('[data-action="naver"]', row).addEventListener('click', (event) => openEditor(id, 'naver', {}, event.currentTarget));
    $('[data-action="tistory"]', row)?.addEventListener('click', (event) => openEditor(id, 'tistory', {}, event.currentTarget));
    $('[data-action="tistory-regenerate"]', row)?.addEventListener('click', (event) => regenerateTistoryVariant(id, event.currentTarget));
    $('[data-action="delete"]', row).addEventListener('click', () => deleteDraft(id));
  });
}

async function regenerateTistoryVariant(id, triggerButton = null) {
  const originalLabel = triggerButton?.textContent || '티스토리 재시도';
  if (triggerButton) {
    triggerButton.disabled = true;
    triggerButton.textContent = '티스토리 생성 중…';
  }
  try {
    await api('/api/platform-variant', {
      draftId:id,
      platform:'tistory',
      regenerate:true,
    });
    toast('티스토리 원고만 재생성했습니다. 발행 편집기는 열지 않았습니다.');
    await refreshDrafts();
    await refreshDashboard();
  } catch (error) {
    toast(error.message, true);
    if (triggerButton) {
      triggerButton.disabled = false;
      triggerButton.textContent = originalLabel;
    }
  }
}

async function deleteDraft(id) {
  const post = state.posts.find((item) => item.id === id);
  if (!confirm(`“${post?.title || '이 글'}”을 로컬에서 삭제할까요?`)) return;
  try {
    await api('/api/posts/delete', {ids:[id], deleteAssets:true});
    toast('작성글과 연결 자산을 삭제했습니다.');
    refreshDrafts();
    refreshDashboard();
  } catch (error) { toast(error.message, true); }
}

async function getDraft(id) {
  const cached = state.posts.find((item) => item.id === id);
  return cached && !cached._summary ? cached : await api(`/api/posts/${encodeURIComponent(id)}`);
}

function claimReviewMarkup(draft) {
  const documentModel = draft.documentV3 || draft.documentV2 || draft.document || {};
  const claims = (draft.claimLedgerV2?.claims || documentModel.claims || draft.evidenceLedger?.claims || [])
    .filter((item) => item && typeof item === 'object')
    .sort((left, right) => {
      const supported = (item) => ['supported', 'verified'].includes(String(item?.status || '').toLowerCase());
      return Number(supported(left)) - Number(supported(right));
    });
  const evidence = (draft.evidenceItems || documentModel.evidence || draft.evidenceLedger?.sources || []).filter((item) => item && typeof item === 'object');
  const evidenceById = new Map(evidence.flatMap((item) => [[String(item.id || ''), item], [String(item.evidenceId || ''), item], [String(item.sourceId || ''), item]]));
  if (!claims.length) return '<section class="inspector-panel"><div class="inspector-head"><span class="card-kicker">CLAIMS</span><strong>주장·근거 연결</strong></div><div class="empty-state compact">감사할 주장 원장이 없습니다.</div></section>';
  const unresolvedCount = claims.filter((claim) => !['supported', 'verified'].includes(String(claim.status || '').toLowerCase())).length;
  return `<section class="inspector-panel"><div class="inspector-head"><span class="card-kicker">CLAIMS</span><strong>주장·근거 연결</strong></div><p>미지원 주장 ${number(unresolvedCount)}건을 먼저 표시합니다. 건강·의약품 글은 일반 블로그가 아니라 공식 자료로 보완하세요.</p>${claims.slice(0, 24).map((claim) => { const refs = [...new Set([...(claim.evidenceIds || []), ...(claim.sourceIds || [])].map((id) => evidenceById.get(String(id))).filter(Boolean))]; const status = String(claim.status || '').toLowerCase(); const warning = !['supported', 'verified'].includes(status); const authoritativeRequired = ['efficacy','risk_reduction','diagnosis','treatment','dosage','side_effect','numeric'].includes(String(claim.claimType || '').toLowerCase()); const action = warning ? (authoritativeRequired ? '조치: 공식 근거 추가 또는 표현 삭제' : '조치: 근거 추가 또는 사실 단정 완화') : `근거 ${refs.length}건`; const allowedNumbers = (claim.allowedNumbers || []).map((item) => typeof item === 'object' ? [item.value, item.unit, item.qualifier].filter(Boolean).join(' ') : String(item)).filter(Boolean); return `<article class="claim-audit ${warning ? 'warn' : ''}"><strong>${escapeHtml(claim.statement || '주장 내용 없음')}</strong><small>${escapeHtml(claim.claimType || 'factual_claim')} · 위험 ${escapeHtml(claim.riskLevel || 'medium')} · ${escapeHtml(action)} ${allowedNumbers.length ? `· 허용 수치 ${escapeHtml(allowedNumbers.join(', '))}` : ''}</small>${refs.slice(0, 3).map((ref) => `<a href="${escapeAttr(ref.url || '#')}" target="_blank" rel="noreferrer">${escapeHtml(ref.title || ref.url || ref.excerpt || '근거 열기')}</a>`).join('')}</article>`; }).join('')}</section>`;
}

function evidenceReviewMarkup(draft) {
  const sources = (draft.sourceRecords || []).filter((item) => item && typeof item === 'object');
  const evidence = (draft.evidenceItems || []).filter((item) => item && typeof item === 'object');
  const collectedOfficial = sources.filter((item) => item.official).length;
  const used = evidence.filter((item) => item.usedAsEvidence || (item.supports || []).length);
  const usedOfficial = used.filter((item) => item.official).length;
  const stale = evidence.filter((item) => ['expired','stale','undated'].includes(String(item.freshness || '').toLowerCase()) || item.usable === false).length;
  const conflicts = evidence.filter((item) => item.contradicts || item.relation === 'contradicts').length;
  const locatorText = (item) => Object.entries(item.locator || {}).filter(([, value]) => value !== '' && value !== null && value !== undefined).map(([key, value]) => `${key} ${value}`).join(' · ');
  return `<section class="inspector-panel"><div class="inspector-head"><span class="card-kicker">EVIDENCE</span><strong>자료·근거 원장</strong></div><div class="evidence-metrics"><span>수집 자료 <strong>${number(sources.length)}</strong></span><span>수집 공식 <strong>${number(collectedOfficial)}</strong></span><span>실제 사용 <strong>${number(used.length)}</strong></span><span>사용 공식 <strong>${number(usedOfficial)}</strong></span><span class="${stale ? 'warn-text' : ''}">만료·미확인 <strong>${number(stale)}</strong></span><span class="${conflicts ? 'warn-text' : ''}">충돌 <strong>${number(conflicts)}</strong></span></div>${evidence.slice(0, 30).map((item) => { const supports = item.supports || []; const warning = item.usable === false || ['expired','stale','undated'].includes(String(item.freshness || '').toLowerCase()) || item.contradicts; return `<article class="evidence-row evidence-detail ${warning ? 'warn' : ''}"><span>${item.official ? '공식' : escapeHtml(item.authorityTier || '자료')}</span><div><a href="${escapeAttr(item.url || '#')}" target="_blank" rel="noreferrer"><strong>${escapeHtml(item.title || item.excerpt || item.url || '근거')}</strong></a><small>${escapeHtml(item.publishedAt || '발행일 미확인')} · 유효 ${escapeHtml(item.validUntil || '기한 미지정')} · ${escapeHtml(item.jurisdiction || '관할 미확인')}</small><small>${escapeHtml(item.supportScope || 'candidate')} · supports ${supports.length ? escapeHtml(supports.join(', ')) : '없음'}${locatorText(item) ? ` · ${escapeHtml(locatorText(item))}` : ''}</small></div></article>`; }).join('') || '<div class="empty-state compact">연결된 EvidenceItem이 없습니다.</div>'}</section>`;
}

function reviewTypesForDraft(draft) {
  const risk = String(draft.topicRisk?.domain || draft.topicRisk?.category || draft.topicRisk || '').toLowerCase();
  const values = ['editorial', 'visual', 'publish_preview'];
  if (/medical|health|의료|건강/.test(risk)) values.push('medical');
  else if (/finance|stock|financial|금융|주식/.test(risk)) values.push('financial');
  else if (/legal|law|법률|정책/.test(risk)) values.push('legal');
  return values;
}

function publishReviewMarkup(draft, queue) {
  const allItems = (queue || []).filter((item) => String(item.draftId || '') === String(draft.id || ''));
  const items = allItems.filter((item) => item.autoPublish === true || item.desiredSettings?.autoPublish === true);
  if (!items.length) return '<section class="inspector-panel"><div class="inspector-head"><span class="card-kicker">PUBLISH FLOW</span><strong>수동 준비는 별도 승인 불필요</strong></div><p>네이버 준비 또는 티스토리 준비를 누르면 바로 에디터로 전달됩니다. 플랫폼 에디터에서 글과 이미지를 확인한 뒤 최종 발행하세요.</p></section>';
  const reviewTypes = reviewTypesForDraft(draft);
  return `<section class="inspector-panel"><div class="inspector-head"><span class="card-kicker">PUBLISH APPROVAL</span><strong>정확한 revision 승인</strong></div><p>표시된 글·근거·이미지·공개 설정을 확인한 뒤 플랫폼별로 승인합니다. 수정하면 승인은 자동 무효화됩니다.</p>${items.map((item) => {
    const gate = item.qualityGate || {};
    const stateValue = item.qualityState || gate.state || 'pass_unapproved';
    const terminal = ['published','completed'].includes(item.status) || stateValue === 'publish_ready';
    const reasons = gateReasonList([...(gate.hardFailures || []), ...(gate.manualHolds || [])]);
    return `<article class="claim-audit ${stateValue === 'hard_block' ? 'warn' : ''}" data-review-queue-id="${escapeAttr(item.id)}"><strong>${item.platform === 'tistory' ? '티스토리' : '네이버'} · ${escapeHtml(qualityStateLabel({state:stateValue}))}</strong><small>revision ${escapeHtml(String(item.revisionHash || draft.revisionHashV2 || '').slice(0, 16) || '없음')} · 공개 설정 ${escapeHtml(item.desiredSettings?.visibility || 'public')}</small>${reasons.length ? `<small>남은 항목: ${escapeHtml(reasons.join(' · '))}</small>` : ''}<div class="review-type-list">${reviewTypes.map((type) => `<label><input type="checkbox" data-review-type value="${escapeAttr(type)}" checked> ${escapeHtml(type)}</label>`).join('')}</div><textarea class="input" data-review-notes rows="2" placeholder="검토 메모(선택)"></textarea><button type="button" class="primary-action" data-approve-review ${terminal ? 'disabled' : ''}>${terminal ? '승인 완료' : '이 revision 승인'}</button></article>`;
  }).join('')}</section>`;
}

async function approveReviewItem(card, draftId) {
  const id = card.dataset.reviewQueueId;
  const reviewTypes = $$('[data-review-type]:checked', card).map((input) => input.value);
  if (!reviewTypes.includes('editorial') || !reviewTypes.includes('publish_preview')) throw new Error('편집 검토와 최종 미리보기 검토는 필수입니다.');
  const result = await api('/api/queue/approve', {id, reviewerId:'local-user', reviewTypes, notes:$('[data-review-notes]', card)?.value.trim() || ''});
  toast(`${result.item?.platform === 'tistory' ? '티스토리' : '네이버'} 승인과 발행 준비를 완료했습니다.`);
  await refreshDrafts();
  await openDraftPreview(draftId);
}

async function openDraftPreview(id) {
  if (!id) return;
  try {
    const [draft, queue] = await Promise.all([getDraft(id), api('/api/queue')]);
    const images = contractImages(draft);
    const html = documentPreviewHtml(draft);
    const tistoryVariant = draft.platformVariants?.tistory && typeof draft.platformVariants.tistory === 'object'
      ? {...draft.platformVariants.tistory, id:draft.id}
      : null;
    const tistoryHtml = tistoryVariant ? documentPreviewHtml(tistoryVariant) : '';
    const independence = tistoryVariant?.platformIndependenceAudit || draft.platformIndependenceAudit || {};
    const platformPreview = `<div class="platform-preview-grid"><section class="platform-preview-pane"><div class="platform-preview-head"><span>네이버</span><small>상황·실행 중심 독립 문서</small></div><h1>${escapeHtml(draft.title || '')}</h1>${html}</section>${tistoryVariant ? `<section class="platform-preview-pane"><div class="platform-preview-head"><span>티스토리</span><small>근거·비교 중심 독립 문서</small></div><h1>${escapeHtml(tistoryVariant.title || '')}</h1>${tistoryHtml}</section>` : `<section class="platform-preview-pane empty-platform"><div class="platform-preview-head"><span>티스토리</span></div><div class="empty-state compact">티스토리 독립 문서는 아직 생성되지 않았습니다.</div></section>`}</div>`;
    const documentModel = draft.documentV3 || draft.documentV2 || draft.document || {};
    const quality = documentModel.quality || {};
    const sections = documentModel.sections || [];
    const gate = draft.qualityGateV2 || (draft.checks || {}).qualityGateV2 || draft.qualityGate || (draft.checks || {}).qualityGate || {};
    const gateLabel = qualityStateLabel(gate);
    const gateReasons = gateReasonList([...(gate.hardFailures || []), ...(gate.manualHolds || [])]);
    const root = $('#modal-root');
    root.classList.remove('hidden');
    root.innerHTML = `<section class="modal-card review-workspace"><header class="modal-head"><div><span class="card-kicker">ARTICLE REVIEW</span><h2>${escapeHtml(draft.title || '미리보기')}</h2><p>플랫폼별 독립 문서·근거·이미지와 실제 발행 revision을 같은 화면에서 검토합니다.</p></div><button class="modal-close" aria-label="닫기">×</button></header><div class="review-summary"><span>revision <strong>${escapeHtml(String(draft.revisionHashV2 || gate.revisionHash || '').slice(0, 12) || '-')}</strong></span><span>위험도 <strong>${escapeHtml(String(draft.topicRisk?.level || draft.topicRisk || '일반'))}</strong></span><span>이미지 <strong>${number(images.length)}</strong></span><span>품질 게이트 <strong>${escapeHtml(gateLabel)}</strong></span><span>플랫폼 독립성 <strong>${independence.bodySimilarity === undefined ? '-' : `${Math.round(Number(independence.bodySimilarity) * 100)}% 유사`}</strong></span></div><div class="review-layout"><article class="article-preview">${platformPreview}</article><aside class="review-inspector"><section class="inspector-panel ${gate.state === 'hard_block' ? 'warn' : ''}"><div class="inspector-head"><span class="card-kicker">QUALITY CONTRACT</span><strong>${escapeHtml(gateLabel)}</strong></div>${gateReasons.length ? `<p>${escapeHtml(gateReasons.join(' · '))}</p>` : '<p>자동 검사에서 해결되지 않은 항목이 없습니다. 사람 승인은 여전히 필요합니다.</p>'}</section><section class="inspector-panel ${independence.failures?.length ? 'warn' : ''}"><div class="inspector-head"><span class="card-kicker">PLATFORM INDEPENDENCE</span><strong>네이버·티스토리 독립성</strong></div><p>실패 ${(independence.failures || []).length}건 · 경고 ${(independence.warnings || []).length}건 · 가치 단위 N ${number(independence.naverContract?.exclusiveValueUnits?.length || 0)} / T ${number(independence.tistoryContract?.exclusiveValueUnits?.length || 0)}</p>${[...(independence.failures || []), ...(independence.warnings || [])].length ? `<small>${escapeHtml([...(independence.failures || []), ...(independence.warnings || [])].join(' · '))}</small>` : '<small>플랫폼 독립성 자동 검사에서 남은 항목이 없습니다.</small>'}</section><section class="inspector-panel"><div class="inspector-head"><span class="card-kicker">FRESHNESS</span><strong>자료 검증 시점</strong></div><p>조사 ${escapeHtml(draft.freshnessAudit?.researchCompletedAt || draft.researchAsOf || '미확인')} · 원장 검증 ${escapeHtml(draft.freshnessAudit?.ledgerVerifiedAt || '미확인')}</p></section><section class="inspector-panel"><div class="inspector-head"><span class="card-kicker">ORIGINAL VALUE</span><strong>이 글만의 독자 기여</strong></div><p>${escapeHtml(gate.originality?.uniqueContribution || draft.articlePlan?.uniqueContribution || '사람 검토에서 고유한 기여를 정해야 합니다.')}</p></section><section class="inspector-panel"><div class="inspector-head"><span class="card-kicker">SECTION STATUS</span><strong>구조화 목차</strong></div>${sections.map((section) => `<div class="section-audit"><span class="audit-dot ${escapeAttr(section.status || 'complete')}"></span><div><strong>${escapeHtml(section.heading)}</strong><small>${escapeHtml(section.sectionId || section.id || '')}</small></div></div>`).join('') || '<div class="empty-state compact">섹션 정보가 없습니다.</div>'}</section><section class="inspector-panel"><div class="inspector-head"><span class="card-kicker">IMAGE PLAN</span><strong>실제 이미지·배치·대표 이미지</strong></div><div class="image-review-list">${images.map((image, index) => imageReviewCard(image, index, sections)).join('') || '<div class="empty-state compact">생성된 이미지가 없습니다.</div>'}</div><small>대표 이미지: ${escapeHtml(draft.representativeAssetId || '미선택')}</small></section>${claimReviewMarkup(draft)}${evidenceReviewMarkup(draft)}${publishReviewMarkup(draft, queue)}</aside></div></section>`;
    $('.modal-close', root).addEventListener('click', closeModal);
    bindImageReviewActions(root, draft);
    $$('[data-approve-review]', root).forEach((button) => button.addEventListener('click', async () => {
      button.disabled = true;
      try { await approveReviewItem(button.closest('[data-review-queue-id]'), draft.id); }
      catch (error) { toast(error.message, true); button.disabled = false; }
    }));
    root.addEventListener('click', (event) => { if (event.target === root) closeModal(); }, {once:true});
  } catch (error) { toast(error.message, true); }
}

function imageReviewCard(image, index, sections) {
  const src = image.url || `/media/${encodeURIComponent(basename(image.file))}`;
  const isRepresentative = image.isRepresentative === true || (image.role || image.assetRole) === 'representative';
  const options = sections.map((item) => { const sectionId = item.sectionId || item.id || ''; return `<option value="${escapeAttr(sectionId)}" ${sectionId === image.sectionId ? 'selected' : ''}>${escapeHtml(item.heading)}</option>`; }).join('');
  const approved = image.status === 'approved' || image.approved === true;
  const actualStatus = image.actualAuditStatus === 'inspected' ? '실제 픽셀 검사 완료' : '실제 픽셀 검사 필요';
  const defects = (image.visualDefects || []).join(' · ');
  const fit = image.fitScore === undefined || image.fitScore === null ? '미산정' : `${Math.round(Number(image.fitScore) * 100)}%`;
  return `<article class="image-review-card${isRepresentative ? ' representative-image-card' : ''}" data-image-id="${escapeAttr(image.id || image.assetId)}"><img src="${escapeAttr(src)}" alt="${escapeAttr(image.alt || '')}"><div class="image-review-meta"><span class="status-pill ${approved ? '' : 'warn'}">${approved ? '이미지 확인됨' : '이미지 검토'}</span>${isRepresentative ? '<span class="title-style-pill">대표 이미지 · 본문 최상단</span>' : ''}<small>${escapeHtml(actualStatus)} · 적합도 ${escapeHtml(fit)} · ${escapeHtml(image.decision || '검토 전')}</small><small>${isRepresentative ? '본문 첫 이미지 + 플랫폼 대표 이미지로 사용' : `sectionId ${escapeHtml(image.sectionId || '미배치')} · conceptId ${escapeHtml(image.conceptId || '미지정')}`}</small>${defects ? `<small class="warn-text">결함: ${escapeHtml(defects)}</small>` : ''}${image.visibleText || image.ocrText ? `<small class="${isRepresentative ? '' : 'warn-text'}">${isRepresentative ? '대표 이미지 문구: ' : '보이는 글자: '}${escapeHtml(image.visibleText || image.ocrText)}</small>` : ''}${image.actualDescription ? `<small>실제 장면: ${escapeHtml(image.actualDescription)}</small>` : ''}${image.nearDuplicateMatches?.length || image.crossArticleSemanticMatches?.length ? `<small>과거 글 유사 이미지 ${number((image.nearDuplicateMatches || image.crossArticleSemanticMatches || []).length)}건</small>` : ''}${isRepresentative ? '<div class="image-role-note">이 이미지를 글 맨 위에 넣고 동일 파일을 대표사진으로 지정합니다.</div>' : `<select class="input image-section-select" aria-label="이미지 배치 소제목">${options}</select>`}<textarea class="input image-prompt-input" rows="3" aria-label="이미지 프롬프트">${escapeHtml(image.prompt || '')}</textarea><input class="input image-alt-input" value="${escapeAttr(image.alt || '')}" aria-label="대체 설명"><div class="image-review-actions"><button type="button" data-image-action="up">↑</button><button type="button" data-image-action="down">↓</button><button type="button" data-image-action="save">저장</button><button type="button" class="primary-action" data-image-action="approve" ${approved ? 'disabled' : ''}>${approved ? '확인됨' : '확인 표시'}</button><button type="button" class="primary-action" data-image-action="regenerate">재생성</button>${isRepresentative ? '' : '<button type="button" class="danger-action" data-image-action="delete">삭제</button>'}</div></div></article>`;
}

async function bindImageReviewActions(root, draft) {
  $$('.image-review-card', root).forEach((card, index, cards) => {
    $$('[data-image-action]', card).forEach((button) => button.addEventListener('click', async () => {
      const action = button.dataset.imageAction;
      if (action === 'delete' && !confirm('이 이미지를 글에서 삭제할까요?')) return;
      const order = action === 'up' ? Math.max(0, index - 1) : action === 'down' ? Math.min(cards.length - 1, index + 1) : index;
      button.disabled = true;
      try {
        await api('/api/posts/image', {
          draftId:draft.id, imageId:card.dataset.imageId,
          action:action === 'save' || action === 'up' || action === 'down' ? 'update' : action,
          order, sectionId:$('.image-section-select', card)?.value || '',
          prompt:$('.image-prompt-input', card).value.trim(), alt:$('.image-alt-input', card).value.trim(),
        });
        toast(action === 'regenerate' ? '선택 이미지가 새 이미지로 교체되었습니다.' : action === 'delete' ? '이미지를 삭제했습니다.' : action === 'approve' ? '실제 이미지를 확인한 자산으로 승인했습니다.' : '이미지 배치 정보를 저장했습니다.');
        await refreshDrafts();
        await openDraftPreview(draft.id);
      } catch (error) { toast(error.message, true); button.disabled = false; }
    }));
  });
}

function documentPreviewHtml(draft) {
  const documentModel = draft.documentV3 || draft.documentV2 || draft.document || {};
  const blocks = [...(documentModel.blocks || [])]
    .filter((block) => block && block.render !== false && block.type !== 'image')
    .sort((a, b) => Number(a.order || 0) - Number(b.order || 0));
  const images = contractImages(draft);
  if (!blocks.length) return previewHtml(draft.content || '', images);
  const imageBySection = new Map();
  images.forEach((item) => {
    const key = item.sectionId || item.targetSectionId || '';
    if (key && !imageBySection.has(key)) imageBySection.set(key, []);
    if (key) imageBySection.get(key).push(item);
  });
  const output = [];
  const inserted = new Set();
  const insertSectionImages = (sectionId) => {
    (imageBySection.get(sectionId) || []).forEach((image) => {
      const id = image.assetId || image.id || image.file;
      if (inserted.has(id)) return;
      inserted.add(id);
      const src = image.url || `/media/${encodeURIComponent(basename(image.file))}`;
      output.push(`<figure data-asset-id="${escapeAttr(image.assetId || image.id || '')}" data-section-id="${escapeAttr(sectionId || '')}"><img src="${escapeAttr(src)}" alt="${escapeAttr(image.alt || image.section || '')}">${image.alt ? `<figcaption>${escapeHtml(image.alt)}</figcaption>` : ''}</figure>`);
    });
  };
  blocks.forEach((block) => {
    if (block.type === 'heading') {
      const level = Math.min(4, Math.max(2, Number(block.level || 2)));
      output.push(`<h${level}>${inlineMarkdown(block.text || '')}</h${level}>`);
      insertSectionImages(block.sectionId || '');
    } else if (block.type === 'paragraph') output.push(`<p>${inlineMarkdown(block.text || '')}</p>`);
    else if (block.type === 'list') {
      const style = block.style || (block.ordered ? 'numbered' : 'bullet');
      const tag = style === 'numbered' ? 'ol' : 'ul';
      const klass = style === 'checklist' ? ' class="document-checklist"' : '';
      output.push(`<${tag}${klass}>${(block.items || []).map((item) => `<li>${inlineMarkdown(typeof item === 'object' ? item.text || '' : item)}</li>`).join('')}</${tag}>`);
    }
    else if (block.type === 'callout' || block.type === 'quote') output.push(`<blockquote>${inlineMarkdown(block.text || '')}</blockquote>`);
    else if (block.type === 'separator') output.push('<hr>');
    else if (block.type === 'table') {
      const columns = block.columns || [];
      output.push(`<div class="document-table-wrap"><table><thead><tr>${columns.map((column) => `<th>${inlineMarkdown(column.label || '')}</th>`).join('')}</tr></thead><tbody>${(block.rows || []).map((row) => `<tr>${(row || []).map((cell) => `<td>${inlineMarkdown(typeof cell === 'object' ? cell.text || '' : cell)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`);
    } else if (block.type === 'faq_group') {
      output.push('<section class="document-faq"><h2>자주 묻는 질문</h2>');
      (block.items || []).forEach((item, index) => {
        output.push(`<article><h3>Q${index + 1}. ${inlineMarkdown(item.question || '')}</h3>${(item.answerBlocks || []).map((answer) => `<p>${inlineMarkdown(answer.text || '')}</p>`).join('')}</article>`);
      });
      output.push('</section>');
    } else if (block.type === 'references') {
      const entries = (block.entries || []).filter((entry) => entry.url);
      if (entries.length) output.push(`<section class="document-references"><h2>참고 자료</h2><ul>${entries.map((entry) => `<li><a href="${escapeAttr(entry.url)}" target="_blank" rel="noreferrer">${escapeHtml(entry.title || entry.url)}</a>${entry.publishedAt ? ` <small>${escapeHtml(entry.publishedAt)}</small>` : ''}</li>`).join('')}</ul></section>`);
    }
  });
  return output.join('');
}

function closeModal() {
  const root = $('#modal-root');
  root.classList.add('hidden');
  root.innerHTML = '';
}

function inlineMarkdown(value) {
  let text = escapeHtml(value);
  text = text.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noreferrer">$1</a>');
  text = text.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  text = text.replace(/`([^`]+)`/g, '<code>$1</code>');
  return text;
}

function plainMarkdown(value) {
  let text = String(value || '');
  text = text.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '$1');
  text = text.replace(/\*\*([^*]+)\*\*/g, '$1');
  text = text.replace(/__([^_]+)__/g, '$1');
  text = text.replace(/`([^`]+)`/g, '$1');
  text = text.replace(/~~([^~]+)~~/g, '$1');
  return text.replace(/\s+/g, ' ').trim();
}

function cleanMarkdown(markdown) {
  const lines = String(markdown || '').replace(/\r\n?/g, '\n').split('\n');
  while (lines.length && !lines[0].trim()) lines.shift();
  if (/((요청하신|제공해주신).{0,60}(초안|작성))/.test(lines[0] || '')) lines.shift();
  const planning = /^(?:#{1,6}\s*)?(?:[-*+]\s*)?(?:이미지\s*(?:제안|아이디어|프롬프트|구상|설명)|(?:image|visual)\s*(?:suggestion|prompt|idea|plan))\s*\d*/i;
  let skipReferences = false;
  let skipTags = false;
  return lines.filter((raw) => {
    const line = raw.trim();
    const heading = /^#{1,6}\s+/.test(line);
    if (planning.test(line)) return false;
    if (/^(?:#{1,6}\s*)?(?:참고\s*자료|출처|references?|sources?)\s*$/i.test(line)) { skipReferences = true; return false; }
    if (skipReferences && heading) skipReferences = false;
    if (/^(?:#{1,6}\s*)?태그\s*$/i.test(line)) { skipTags = true; return false; }
    if (skipTags && heading) skipTags = false;
    if (skipTags) return false;
    return !skipReferences && !line.includes('[확인 필요]');
  }).join('\n').trim();
}

function markdownBlocks(markdown) {
  const lines = cleanMarkdown(markdown).split('\n');
  const blocks = [];
  let paragraph = [];
  let list = [];
  const flushParagraph = () => { if (paragraph.length) { const source = paragraph.join(' '); const text = plainMarkdown(source); blocks.push({kind:'paragraph', text:`${text}\n`, html:`<p>${inlineMarkdown(source)}<br></p>`}); paragraph = []; } };
  const flushList = () => { if (list.length) { blocks.push({kind:'list', text:`${list.map((item) => `• ${plainMarkdown(item)}`).join('\n')}\n\n`, html:`<ul>${list.map((item) => `<li>${inlineMarkdown(item)}</li>`).join('')}</ul><p><br></p>`}); list = []; } };
  for (const raw of lines) {
    const line = raw.trim();
    if (!line) { flushParagraph(); flushList(); continue; }
    const heading = line.match(/^(#{1,6})\s+(.+)$/);
    if (/^(?:-{3,}|_{3,}|\*{3,})$/.test(line)) { flushParagraph(); flushList(); blocks.push({kind:'separator', text:'\n\n', html:'<p><br><br></p>'}); continue; }
    if (heading) { flushParagraph(); flushList(); const text = plainMarkdown(heading[2]); blocks.push({kind:'heading', level:Math.min(3, heading[1].length), text:`${text}\n\n`, html:`<p><strong>${inlineMarkdown(heading[2])}</strong><br><br></p>`}); continue; }
    const bullet = line.match(/^[-*+]\s+(.+)$/);
    if (bullet) { flushParagraph(); list.push(bullet[1]); continue; }
    if (line.startsWith('|')) continue;
    if (line.startsWith('>')) { flushParagraph(); flushList(); const source = line.replace(/^>\s?/, ''); const text = plainMarkdown(source); blocks.push({kind:'quote', text:`${text}\n\n`, html:`<p><strong>${inlineMarkdown(source)}</strong><br><br></p>`}); continue; }
    paragraph.push(line);
  }
  flushParagraph(); flushList();
  return blocks.slice(0, 90);
}

function structuredEditorBlocks(documentModel) {
  const output = [];
  const add = (source, suffix, payload) => output.push({
    blockId:suffix ? `${source.blockId || ''}:${suffix}` : (source.blockId || ''),
    sourceBlockId:source.blockId || '', sourceType:source.type || payload.kind,
    sectionId:source.sectionId || '', ...payload,
  });
  [...(documentModel.blocks || [])]
    .filter((block) => block && block.render !== false && block.type !== 'image')
    .sort((a, b) => Number(a.order || 0) - Number(b.order || 0))
    .forEach((block) => {
      if (block.type === 'heading') add(block, '', {kind:'heading', level:block.level || 2, text:`${plainMarkdown(block.text)}\n\n`, html:`<p><strong>${inlineMarkdown(block.text)}</strong><br><br></p>`});
      else if (block.type === 'paragraph') add(block, '', {kind:'paragraph', text:`${plainMarkdown(block.text)}\n`, html:`<p>${inlineMarkdown(block.text)}<br></p>`});
      else if (block.type === 'list') {
        const items = (block.items || []).map((item) => typeof item === 'object' ? String(item.text || '') : String(item || ''));
        const style = block.style || (block.ordered ? 'numbered' : 'bullet');
        const tag = style === 'numbered' ? 'ol' : 'ul';
        const marker = (index) => style === 'numbered' ? `${index + 1}.` : style === 'checklist' ? '□' : '•';
        add(block, '', {kind:'list', text:`${items.map((item, index) => `${marker(index)} ${plainMarkdown(item)}`).join('\n')}\n\n`, html:`<${tag}>${items.map((item) => `<li>${style === 'checklist' ? '□ ' : ''}${inlineMarkdown(item)}</li>`).join('')}</${tag}><p><br></p>`});
      } else if (block.type === 'callout' || block.type === 'quote') add(block, '', {kind:'quote', text:`${plainMarkdown(block.text)}\n\n`, html:`<blockquote>${inlineMarkdown(block.text)}</blockquote><p><br></p>`});
      else if (block.type === 'separator') add(block, '', {kind:'separator', text:'\n\n', html:'<hr><p><br></p>'});
      else if (block.type === 'table') {
        const labels = (block.columns || []).map((column) => String(column.label || ''));
        const rows = (block.rows || []).map((row) => (row || []).map((cell) => typeof cell === 'object' ? String(cell.text || '') : String(cell || '')));
        const textRows = [labels, ...rows].map((row) => row.join(' | ')).join('\n');
        add(block, '', {kind:'table', text:`${textRows}\n\n`, html:`<table><thead><tr>${labels.map((label) => `<th>${inlineMarkdown(label)}</th>`).join('')}</tr></thead><tbody>${rows.map((row) => `<tr>${row.map((cell) => `<td>${inlineMarkdown(cell)}</td>`).join('')}</tr>`).join('')}</tbody></table><p><br></p>`});
      } else if (block.type === 'faq_group') {
        add(block, 'heading', {kind:'heading', level:2, text:'자주 묻는 질문\n\n', html:'<p><strong>자주 묻는 질문</strong><br><br></p>'});
        (block.items || []).forEach((item, index) => {
          add(block, `q${index + 1}`, {kind:'heading', level:3, text:`Q${index + 1}. ${plainMarkdown(item.question)}\n\n`, html:`<p><strong>Q${index + 1}. ${inlineMarkdown(item.question)}</strong><br><br></p>`});
          (item.answerBlocks || []).forEach((answer, answerIndex) => add(block, `q${index + 1}a${answerIndex + 1}`, {kind:'paragraph', text:`${plainMarkdown(answer.text)}\n`, html:`<p>${inlineMarkdown(answer.text)}<br></p>`}));
        });
      } else if (block.type === 'references') {
        const entries = (block.entries || []).filter((entry) => entry.url);
        if (!entries.length) return;
        add(block, 'heading', {kind:'heading', level:2, text:'확인한 공식 자료\n\n', html:'<p><strong>확인한 공식 자료</strong><br><br></p>'});
        const links = entries.map((entry) => ({title:plainMarkdown(entry.title || entry.url), url:String(entry.url || '')}));
        // Naver SmartEditor strips anchors from pasted HTML and turns a raw URL
        // into a large preview card.  Keep the visible block title-only and let
        // the desktop host attach each URL with Naver's native link command.
        add(block, 'items', {kind:'list', links, text:`${links.map((entry) => `• ${entry.title}`).join('\n')}\n\n`, html:`<ul>${links.map((entry) => `<li><a href="${escapeAttr(entry.url)}">${escapeHtml(entry.title)}</a></li>`).join('')}</ul><p><br></p>`});
      }
    });
  return output;
}

function contractImages(draft) {
  const assetsById = new Map();
  [...(draft.imageAssetsV2 || []), ...(draft.generatedImages || [])]
    .filter((item) => item && typeof item === 'object')
    .forEach((item) => {
      const key = String(item.assetId || item.id || item.file || item.localPath || item.path || '');
      if (!key) return;
      assetsById.set(key, {...(assetsById.get(key) || {}), ...item});
    });
  const placements = new Map((draft.imagePlacementsV2 || []).map((item) => [String(item.assetId || ''), item]));
  const manifestSlots = Array.isArray(draft.imageManifest?.slots) ? draft.imageManifest.slots : [];
  if (!manifestSlots.length) throw new Error('활성 이미지 manifest가 없어 에디터 패키지를 만들 수 없습니다.');
  const manifestAssets = manifestSlots.map((slot) => {
    const assetId = String(slot?.selectedBinding?.assetId || '');
    const asset = assetsById.get(assetId);
    if (!asset) return null;
    const placement = placements.get(assetId) || {};
    return {
      ...asset,
      ...placement,
      manifestSlotId:slot.slotId || '',
      layoutRole:slot.layoutRole || '',
      semanticIntent:slot.semanticIntent || '',
      id:asset.id || assetId,
      assetId,
      file:asset.file || asset.localPath || asset.path || '',
      sectionId:slot.sectionId || placement.targetSectionId || asset.sectionId || '',
      isRepresentative:slot.layoutRole === 'hero',
    };
  }).filter(Boolean);
  return manifestAssets.map((asset) => {
    const assetId = String(asset.assetId || asset.id || '');
    const placement = placements.get(assetId) || {};
    return {...asset, ...placement, id:asset.id || assetId, assetId, file:asset.file || asset.localPath || asset.path || '', sectionId:placement.targetSectionId || asset.sectionId || ''};
  }).filter((item) => item.file && item.requiresRegeneration !== true && item.placementStatus !== 'orphan' && !['exclude','exclude_or_regenerate'].includes(item.decision));
}

function buildEditorPackage(draft) {
  const content = cleanMarkdown(draft.content || '');
  const structuredDocument = draft.documentV3 || draft.documentV2 || draft.document || {};
  const sourceBlocks = (structuredDocument.blocks || []).filter((block) => block && block.render !== false && block.type !== 'image').sort((a, b) => Number(a.order || 0) - Number(b.order || 0));
  const blocks = sourceBlocks.length ? structuredEditorBlocks(structuredDocument) : markdownBlocks(content);
  // Low-fit, orphaned, or unverified assets remain in the review inspector but
  // never enter a live editor package.
  const images = contractImages(draft);
  const hasManifest = Array.isArray(draft.imageManifest?.slots) && draft.imageManifest.slots.length > 0;
  const manifestHeroId = String((draft.imageManifest?.slots || []).find((slot) => slot?.layoutRole === 'hero')?.selectedBinding?.assetId || '');
  const representativeId = manifestHeroId || String(draft.representativeAssetId || '');
  const representative = images.find((image) => String(image.assetId || image.id || '') === representativeId)
    || images.find((image) => image.isRepresentative === true || ['representative','cover'].includes(String(image.role || image.assetRole || '').toLowerCase()));
  const bodyImages = images.filter((image) => image !== representative);
  if (hasManifest && !representative) throw new Error('활성 이미지 manifest의 대표 이미지 binding을 찾지 못했습니다.');
  const bodyAnchors = bodyImages.map((image) => {
    const exactBlock = image.sectionId ? blocks.find((block) => block.kind === 'heading' && block.sectionId === image.sectionId) : null;
    if (hasManifest && !exactBlock) throw new Error(`이미지 manifest sectionId가 현재 문서에 없습니다: ${image.sectionId || '(empty)'}`);
    return {assetId:image.assetId || image.id || '', file:image.file, sectionId:image.sectionId || '', afterBlockId:image.afterBlockId || '', section:image.section || '', alt:image.alt || image.section || draft.keyword || '', targetText:exactBlock?.text.trim() || '', aiGenerated:image.aiGenerated !== false};
  });
  const representativeAnchor = representative ? {
    assetId:representative.assetId || representative.id || '',
    file:representative.file,
    sectionId:'',
    afterBlockId:'',
    section:'대표 이미지',
    alt:representative.alt || `${draft.keyword || draft.title || ''} 대표 이미지`,
    targetText:'__BLOGFLOW_TOP__',
    placement:'top',
    isRepresentative:true,
    aiGenerated:representative.aiGenerated !== false,
  } : null;
  const anchors = representativeAnchor ? [representativeAnchor, ...bodyAnchors] : bodyAnchors;
  const used = new Set();
  const output = ['<article class="bl-studio-copy" data-bl-images="1">'];
  if (representativeAnchor) {
    used.add(representativeAnchor.file);
    output.push(`<span class="blogflow-image-marker" data-blogflow-tistory-anchor="top" data-blogflow-asset-id="${escapeAttr(representativeAnchor.assetId)}" data-blogflow-file="${escapeAttr(representativeAnchor.file)}" data-section="대표 이미지" data-alt="${escapeAttr(representativeAnchor.alt)}" data-ai-generated="${representativeAnchor.aiGenerated ? 'true' : 'false'}"></span>`);
  }
  output.push(`<h1>${escapeHtml(draft.title || '')}</h1>`);
  for (let blockIndex = 0; blockIndex < blocks.length; blockIndex += 1) {
    const block = blocks[blockIndex];
    if (block.kind === 'heading') {
      output.push(`<h${block.level}>${inlineMarkdown(block.text.trim())}</h${block.level}>`);
    } else output.push(block.html);
    const matched = anchors.filter((item) => !used.has(item.file) && (
      (item.afterBlockId && item.afterBlockId === block.sourceBlockId)
      || (item.sectionId && item.sectionId === block.sectionId && (block.kind === 'heading' || (item.sectionId === 'intro' && blockIndex === 0)))
      || (!item.sectionId && item.targetText === block.text.trim())
    ));
    matched.forEach((anchor) => {
      used.add(anchor.file);
      output.push(`<span class="blogflow-image-marker" data-blogflow-asset-id="${escapeAttr(anchor.assetId)}" data-blogflow-file="${escapeAttr(anchor.file)}" data-section-id="${escapeAttr(anchor.sectionId)}" data-section="${escapeAttr(anchor.section)}" data-alt="${escapeAttr(anchor.alt)}" data-ai-generated="${anchor.aiGenerated ? 'true' : 'false'}"></span>`);
    });
  }
  // Unanchored assets are intentionally omitted. Appending them at the end was
  // the source of the old "three images in a row" failure.
  output.push('</article>');
  const holder = document.createElement('div');
  holder.innerHTML = output.join('');
  const sourceBlockTypeCounts = sourceBlocks.reduce((counts, block) => ({...counts, [block.type]:(counts[block.type] || 0) + 1}), {});
  const usedImages = images.filter((image) => used.has(image.file));
  usedImages.sort((a, b) => (a === representative ? -1 : b === representative ? 1 : 0));
  return {html:output.join(''), text:holder.textContent.trim(), blocks, images:usedImages, imageAnchors:anchors.filter((anchor) => used.has(anchor.file)), sourceBlockIds:sourceBlocks.map((block) => block.blockId || ''), sourceBlockTypeCounts};
}

async function launchPlatformEditor(platform, fallbackUrl, reservedWindow = null) {
  const nativeApi = window.pywebview?.api;
  if (nativeApi?.open_platform_editor) {
    const result = await nativeApi.open_platform_editor(platform);
    if (!result?.ok) throw new Error(result?.error || '플랫폼 편집기 호스트를 열지 못했습니다.');
    return result;
  }
  const remoteWindow = reservedWindow || window.open('about:blank', '_blank');
  try {
    const result = await api('/api/server-browser/open', {platform, mode:'draft'});
    const browserUrl = result.browserUrl || '/browser/vnc.html?autoconnect=1&resize=scale&path=browser/websockify';
    if (remoteWindow) remoteWindow.location.replace(browserUrl);
    else window.open(browserUrl, '_blank');
    return {...result, serverBrowser:true};
  } catch (error) {
    if (remoteWindow) remoteWindow.location.replace(fallbackUrl);
    else window.open(fallbackUrl, '_blank');
    throw error;
  }
}

function naverBlogSlug(value) {
  const raw = String(value || '').trim();
  if (!raw) return '';
  try {
    const candidate = /^https?:\/\//i.test(raw) ? raw : `https://${raw}`;
    const parsed = new URL(candidate);
    if (!['blog.naver.com', 'm.blog.naver.com'].includes(parsed.hostname.toLowerCase())) throw new Error('not naver');
    return (parsed.pathname.split('/').filter(Boolean)[0] || '').replace(/[^a-zA-Z0-9_-]/g, '');
  } catch (_error) {
    return raw.split('/')[0].replace(/[^a-zA-Z0-9_-]/g, '');
  }
}

function renderReservedEditorStatus(targetWindow, platform, stateName, message, payload = {}) {
  if (!targetWindow || targetWindow.closed) return;
  const platformLabel = platform === 'tistory' ? '티스토리' : '네이버';
  const failed = stateName === 'failed';
  const readiness = payload?.readiness || {};
  const counts = readiness.slotCount
    ? `대표 이미지 ${Number(readiness.heroCount || 0)}/${Number(readiness.requiredHeroCount || 1)} · 본문 이미지 ${Number(readiness.bodyCount || 0)}/${Number(readiness.requiredBodyCount || 3)} · 검증 완료 ${Number(readiness.boundCount || 0)}/${Number(readiness.slotCount || 0)}`
    : '';
  const nextAction = String(payload?.nextAction || (failed ? 'BL Studio 원고 검토 화면에서 표시된 항목을 보완한 뒤 다시 준비해 주세요.' : '글과 이미지의 최종 상태를 확인하고 있습니다.'));
  const html = `<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${escapeHtml(platformLabel)} 에디터 준비</title><style>
    *{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0e1018;color:#f6f7fb;font-family:Pretendard,"Noto Sans KR","Malgun Gothic",sans-serif}.card{width:min(560px,calc(100vw - 40px));padding:32px;border:1px solid #2b3040;border-radius:22px;background:#171a25;box-shadow:0 24px 70px rgba(0,0,0,.38)}.eyebrow{margin:0 0 10px;color:${failed ? '#ff8f88' : '#76e4d2'};font-size:12px;font-weight:800;letter-spacing:.14em}.card h1{margin:0 0 14px;font-size:26px}.message{margin:0;color:#d9ddea;font-size:16px;line-height:1.65}.counts{margin:18px 0 0;padding:14px 16px;border-radius:13px;background:#10131c;color:#bfc8dd;line-height:1.55}.next{margin:14px 0 0;color:#98a4bd;font-size:14px;line-height:1.55}.actions{display:flex;gap:10px;margin-top:24px}.actions button{border:0;border-radius:11px;padding:11px 16px;font:inherit;font-weight:750;cursor:pointer}.primary{background:#5c7cfa;color:#fff}.secondary{background:#272c3b;color:#dbe0ee}
  </style></head><body><main class="card"><p class="eyebrow">${failed ? 'PREPARATION STOPPED' : 'EDITOR PREPARATION'}</p><h1>${escapeHtml(platformLabel)} 에디터 ${failed ? '준비 중단' : '준비 중'}</h1><p class="message">${escapeHtml(message)}</p>${counts ? `<p class="counts">${escapeHtml(counts)}</p>` : ''}<p class="next">${escapeHtml(nextAction)}</p>${failed ? '<div class="actions"><button class="primary" onclick="window.opener&&window.opener.focus()">BL Studio로 돌아가기</button><button class="secondary" onclick="window.close()">창 닫기</button></div>' : ''}</main></body></html>`;
  try {
    targetWindow.document.open();
    targetWindow.document.write(html);
    targetWindow.document.close();
  } catch (_error) {
    // The window may already have navigated cross-origin; never interrupt the
    // platform editor merely because its status page can no longer be updated.
  }
}

async function openEditor(id, platform, automation = {}, triggerButton = null) {
  const originalLabel = triggerButton?.textContent || '';
  // Reserve the remote browser tab while this call still belongs to the
  // user's click. Waiting for draft and image packaging first lets popup
  // blockers discard the later window.open call.
  const nativeEditorAvailable = Boolean(window.pywebview?.api?.open_platform_editor);
  const reservedEditorWindow = nativeEditorAvailable ? null : window.open('about:blank', '_blank');
  renderReservedEditorStatus(reservedEditorWindow, platform, 'loading', '저장된 글, 이미지 4장, 플랫폼별 문서를 확인하고 있습니다.');
  let editorLaunchAttempted = false;
  if (triggerButton) {
    triggerButton.disabled = true;
    triggerButton.textContent = '준비 중…';
  }
  try {
    let draft = await getDraft(id);
    if (platform === 'tistory') {
      let variant = draft.platformVariants?.tistory;
      if (!variant) {
        toast('티스토리용 제목과 글 구조를 별도로 준비하고 있습니다.');
        const result = await api('/api/platform-variant', {draftId:draft.id, platform:'tistory', regenerate:false});
        draft = result.post;
        variant = result.variant;
      }
      draft = {...variant, id:draft.id, generatedImages:draft.generatedImages || variant.generatedImages || []};
    }
    const packageData = buildEditorPackage(draft);
    const structuredDocument = draft.documentV3 || draft.documentV2 || draft.document || {};
    const manifestHeroId = String((draft.imageManifest?.slots || []).find((slot) => slot?.layoutRole === 'hero')?.selectedBinding?.assetId || '');
    const representativeAssetId = manifestHeroId || draft.representativeAssetId || (!draft.imageManifest ? (packageData.images[0]?.assetId || packageData.images[0]?.id || '') : '');
    const transferResult = await api('/api/editor-transfer', {platform, draftId:id, keyword:draft.keyword || '', title:draft.title || '', category:draft.category || '', tags:draft.tags || [], html:packageData.html, text:packageData.text, blocks:packageData.blocks, images:packageData.images, imageAnchors:packageData.imageAnchors, sourceBlockIds:packageData.sourceBlockIds, sourceBlockTypeCounts:packageData.sourceBlockTypeCounts, document:structuredDocument, documentSchemaVersion:Number(structuredDocument.schemaVersion || 3), revisionHash:draft.revisionHashV2 || draft.revisionHash || draft.documentRevisionHash || '', desiredSettings:{visibility:'public', tags:draft.tags || [], representativeAssetId}, queueId:automation.queueId || '', autoPublish:automation.autoPublish === true});
    if (transferResult.packageAudit?.passed !== true) throw new Error('플랫폼 발행 패키지 사전 검사를 통과하지 못했습니다.');
    if (platform === 'naver') {
      const blogId = naverBlogSlug(state.config?.account?.blogId || state.config?.account?.blogUrl);
      if (!blogId) { setPage('settings'); throw new Error('네이버 블로그 ID를 먼저 저장하세요.'); }
      editorLaunchAttempted = true;
      await launchPlatformEditor('naver', `https://blog.naver.com/PostWriteForm.naver?blogId=${encodeURIComponent(blogId)}`, reservedEditorWindow);
    } else {
      const raw = String(state.config?.tistory?.blogUrl || state.config?.tistory?.blogName || '').trim().replace(/^https?:\/\//i, '').replace(/\/.*$/, '');
      const host = raw.endsWith('.tistory.com') ? raw : `${raw}.tistory.com`;
      if (!raw) { setPage('settings'); throw new Error('티스토리 블로그 주소를 먼저 저장하세요.'); }
      editorLaunchAttempted = true;
      await launchPlatformEditor('tistory', `https://${host}/manage/newpost`, reservedEditorWindow);
    }
    toast(automation.autoPublish ? `${platform === 'naver' ? '네이버' : '티스토리'} 예약 발행 에디터를 열었습니다. 로그인 세션과 발행 결과를 확인합니다.` : `${platform === 'naver' ? '네이버' : '티스토리'} 에디터 탭을 열었습니다. 내용 확인 후 최종 발행을 직접 클릭하세요.`);
  } catch (error) {
    if (!editorLaunchAttempted) {
      renderReservedEditorStatus(
        reservedEditorWindow,
        platform,
        'failed',
        error.message,
        error.payload || {},
      );
    }
    toast(error.message, true);
  } finally {
    if (triggerButton) {
      triggerButton.disabled = false;
      triggerButton.textContent = originalLabel;
    }
  }
}

function previewHtml(markdown, images = []) {
  const blocks = markdownBlocks(markdown);
  const slots = images.length ? [...new Set(images.map((_item, index) => Math.max(1, Math.round(((index + 1) * blocks.length) / (images.length + 1)))))] : [];
  const output = [];
  blocks.forEach((block, index) => {
    if (block.kind === 'heading') output.push(`<h${block.level}>${inlineMarkdown(block.text.trim())}</h${block.level}>`);
    else output.push(block.html);
    const imageIndex = slots.indexOf(index + 1);
    if (imageIndex >= 0 && images[imageIndex]) {
      const image = images[imageIndex];
      const src = image.url || `/media/${encodeURIComponent(basename(image.file))}`;
      output.push(`<img src="${escapeAttr(src)}" alt="${escapeAttr(image.alt || image.section || '')}">`);
    }
  });
  return output.join('');
}

function renderProductAssets(assets = []) {
  const root = $('#product-asset-list');
  if (!root) return;
  if (!assets.length) {
    root.innerHTML = '<div class="empty-state compact">등록된 제품 원본이 없습니다. 실제 제품 사진을 등록하면 같은 제품 글에서 우선 참조합니다.</div>';
    return;
  }
  root.innerHTML = assets.map((asset) => {
    const src = asset.file || asset.sourceAssetFile || '';
    const sourceLabel = {operator_upload:'운영자 보유', manufacturer_official:'제조사 공식', mfds_official:'MFDS 공식'}[asset.sourceKind] || '검증 원본';
    return `<article class="product-asset-row"><img src="${escapeAttr(src)}" alt="${escapeAttr(asset.productName || '제품 원본')}"><div><strong>${escapeHtml(asset.productName || '제품명 없음')}</strong><small>${number(asset.width || 0)}×${number(asset.height || 0)} · ${escapeHtml(sourceLabel)}</small>${asset.sourceUrl ? `<a href="${escapeAttr(asset.sourceUrl)}" target="_blank" rel="noopener">원본 출처 확인</a>` : '<small>출처 URL 미입력 · 운영자 보유 원본</small>'}</div><button class="btn btn-quiet" type="button" data-archive-product-asset="${escapeAttr(asset.id)}">보관</button></article>`;
  }).join('');
  $$('[data-archive-product-asset]', root).forEach((button) => button.addEventListener('click', async () => {
    if (!confirm('이 제품 원본을 새 글에서 사용하지 않도록 보관할까요? 파일은 복구를 위해 삭제하지 않습니다.')) return;
    button.disabled = true;
    try {
      const result = await api('/api/product-assets/archive', {id:button.dataset.archiveProductAsset});
      renderProductAssets(result.assets || []);
      toast('제품 원본을 보관 처리했습니다. 기존 글과 파일은 유지됩니다.');
    } catch (error) { toast(error.message, true); button.disabled = false; }
  }));
}

function fileAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(new Error(`${file.name || '이미지'} 파일을 읽지 못했습니다.`));
    reader.readAsDataURL(file);
  });
}

async function uploadProductAsset() {
  const productName = $('#product-asset-name')?.value.trim() || '';
  const sourceKind = $('#product-asset-kind')?.value || 'operator_upload';
  const sourceUrl = $('#product-asset-source')?.value.trim() || '';
  const file = $('#product-asset-file')?.files?.[0];
  if (!productName) return toast('실제 포장과 일치하는 정확한 제품명을 입력하세요.', true);
  if (!file) return toast('제품 사진 파일을 선택하세요.', true);
  if (file.size > 10 * 1024 * 1024) return toast('제품 이미지는 10MB 이하여야 합니다.', true);
  const button = $('#upload-product-asset');
  button.disabled = true;
  button.textContent = '원본 확인 중…';
  try {
    const dataBase64 = await fileAsDataUrl(file);
    const result = await api('/api/product-assets/upload', {
      productName, sourceKind, sourceUrl, fileName:file.name, mimeType:file.type, dataBase64,
    });
    renderProductAssets(result.assets || []);
    $('#product-asset-name').value = '';
    $('#product-asset-source').value = '';
    $('#product-asset-file').value = '';
    toast('검증 제품 원본을 등록했습니다. 같은 제품 글의 대표 이미지 참조에 사용됩니다.');
  } catch (error) { toast(error.message, true); }
  finally { button.disabled = false; button.textContent = '검증 원본 등록'; }
}

async function refreshSettings() {
  const [config, health, sessionData, productAssets] = await Promise.all([api('/api/config'), api('/api/health'), api('/api/platform-session'), api('/api/product-assets')]);
  state.config = config;
  state.health = health;
  $('#naver-blog-id').value = config.account?.blogId || '';
  if ($('#naver-login-id')) $('#naver-login-id').value = config.account?.loginId || '';
  $('#tistory-blog-url').value = config.tistory?.blogUrl || config.tistory?.blogName || '';
  $('#writing-model').value = config.ai?.writingModel || 'deepseek-v4-flash';
  $('#model-routing').value = config.ai?.modelRouting || 'auto';
  const imageModel = config.ai?.imageModel || health.imageModel || '';
  $('#image-model').value = imageModel || 'gpt-image-2';
  $('#deepseek-health').textContent = health.aiConfigured ? '연결됨' : '키 필요';
  $('#replicate-health').textContent = health.imageConfigured ? '연결됨' : '키 필요';
  $('#deepseek-health').className = health.aiConfigured ? 'ok' : 'no';
  $('#replicate-health').className = health.imageConfigured ? 'ok' : 'no';
  const ready = health.aiConfigured && health.imageConfigured;
  $('#ai-health').textContent = ready ? '정상 연결' : '설정 필요';
    $('#ai-health').className = `status-badge${ready ? ' success' : ''}`;
    const sessions = sessionData.sessions || {};
    const sessionText = (platform) => {
      const item = sessions[platform] || {};
      if (!item.serverBrowserOnline) return '서버 편집 브라우저 오프라인';
      if (item.loggedIn) return '로그인 확인됨 · 서버 자동 입력 준비';
      if (item.cookieStoreReady) return '저장된 세션 있음 · 로그인 상태 확인 필요';
      return '저장된 세션 없음 · 처음 한 번 로그인 필요';
    };
    $('#naver-session-state').textContent = sessionText('naver');
  $('#tistory-session-state').textContent = sessionText('tistory');
  const schedule = config.schedule || {};
  if ($('#schedule-target')) $('#schedule-target').value = Number(schedule.targetCount || 10);
  if ($('#schedule-min')) $('#schedule-min').value = Number(schedule.minIntervalMinutes || 60);
  if ($('#schedule-max')) $('#schedule-max').value = Number(schedule.maxIntervalMinutes || 120);
  if ($('#schedule-auto-publish')) $('#schedule-auto-publish').checked = Boolean(schedule.autoPublish);
  const editorial = config.editorial || {};
  const author = editorial.author || {};
  const reviewer = editorial.reviewer || {};
  if ($('#author-display-name')) $('#author-display-name').value = author.displayName || '';
  if ($('#author-about-url')) $('#author-about-url').value = author.aboutUrl || '';
  if ($('#author-bio')) $('#author-bio').value = author.bio || '';
  if ($('#reviewer-name')) $('#reviewer-name').value = reviewer.name || '';
  if ($('#reviewer-credentials')) $('#reviewer-credentials').value = reviewer.credentials || '';
  if ($('#reviewer-profile-url')) $('#reviewer-profile-url').value = reviewer.profileUrl || '';
  if ($('#ai-disclosure-text')) $('#ai-disclosure-text').value = config.seo?.disclosureText || config.contentProfile?.disclosure || '';
  if ($('#require-ymyl-review')) $('#require-ymyl-review').checked = editorial.requireHumanReviewForYMYL !== false;
  if ($('#require-quality-gate')) $('#require-quality-gate').checked = editorial.publishOnlyAfterQualityGate !== false;
  if ($('#search-console-url')) $('#search-console-url').value = config.seo?.searchConsoleSiteUrl || config.seo?.searchConsoleUrl || '';
  renderProductAssets(productAssets.assets || []);
}

async function openPlatformSession(platform) {
  const kind = platform === 'tistory' ? 'tistory' : 'naver';
  const nativeEditorAvailable = Boolean(window.pywebview?.api?.open_platform_editor);
  // Reserve the tab synchronously while this function still belongs to the
  // user's click. Opening it after config/transfer API awaits makes Chromium
  // treat the noVNC window as an unsolicited popup and silently block it.
  const reservedEditorWindow = nativeEditorAvailable ? null : window.open('about:blank', '_blank');
  renderReservedEditorStatus(reservedEditorWindow, kind, 'loading', '서버 편집 브라우저와 저장된 로그인 세션을 확인하고 있습니다.');
  try {
    if (!nativeEditorAvailable && !reservedEditorWindow) {
      throw new Error('새 창이 차단되었습니다. 이 사이트의 팝업을 허용한 뒤 다시 눌러 주세요.');
    }
    const config = state.config || await api('/api/config');
    if (kind === 'naver' && !String(config.account?.blogId || '').trim()) {
      setPage('settings');
      throw new Error('네이버 블로그 ID를 먼저 저장하세요.');
    }
    if (kind === 'tistory' && !String(config.tistory?.blogUrl || config.tistory?.blogName || '').trim()) {
      setPage('settings');
      throw new Error('티스토리 주소를 먼저 저장하세요.');
    }
    await api('/api/editor-transfer', {mode:'session', platform:kind});
    if (nativeEditorAvailable) {
      if (kind === 'naver') {
        const blogId = naverBlogSlug(config.account?.blogId || config.account?.blogUrl);
        await launchPlatformEditor('naver', `https://blog.naver.com/PostWriteForm.naver?blogId=${encodeURIComponent(blogId)}`);
      } else {
        const raw = String(config.tistory?.blogUrl || config.tistory?.blogName || '').trim().replace(/^https?:\/\//i, '').replace(/\/.*$/, '');
        const host = raw.endsWith('.tistory.com') ? raw : `${raw}.tistory.com`;
        await launchPlatformEditor('tistory', `https://${host}/manage/newpost`);
      }
    } else {
      const result = await api('/api/server-browser/open', {platform:kind, mode:'session'});
      const browserUrl = result.browserUrl || '/browser/vnc.html?autoconnect=1&resize=scale&path=browser/websockify';
      reservedEditorWindow.location.replace(browserUrl);
    }
    toast(`${kind === 'naver' ? '네이버' : '티스토리'} 세션 확인용 에디터를 열었습니다. 로그인 후 이 프로필에 저장됩니다.`);
  } catch (error) {
    renderReservedEditorStatus(reservedEditorWindow, kind, 'failed', error.message);
    toast(error.message, true);
  }
}

async function savePlatforms() {
  try {
    const result = await api('/api/config/save', {
      account:{blogId:naverBlogSlug($('#naver-blog-id').value), loginId:$('#naver-login-id')?.value.trim() || '', loginMode:'manual'},
      tistory:{blogUrl:$('#tistory-blog-url').value.trim(), loginMode:'manual'},
    });
    state.config = result.config;
    toast('플랫폼별 주소와 브라우저 세션 설정을 저장했습니다.');
    renderPlatforms();
  } catch (error) { toast(error.message, true); }
}

async function saveModels() {
  try {
    const imageModel = $('#image-model').value;
    const imageSource = imageModel === 'gpt-image-2' || imageModel.startsWith('gemini-') ? 'laozhang' : 'replicate';
    const result = await api('/api/config/save', {image:{source:imageSource, model:imageModel}, ai:{writingModel:$('#writing-model').value, modelRouting:$('#model-routing').value, professionalThinking:true, professionalReasoningEffort:'high', imageModel, providerLabel:`DeepSeek 공식 API · ${imageSource === 'laozhang' ? 'LaoZhang' : 'Replicate'}`}});
    state.config = result.config;
    toast('AI 모델 설정을 저장했습니다.');
  } catch (error) { toast(error.message, true); }
}

async function saveEditorialSettings() {
  try {
    const result = await api('/api/config/save', {
      editorial: {
        requireHumanReviewForYMYL: $('#require-ymyl-review').checked,
        publishOnlyAfterQualityGate: $('#require-quality-gate').checked,
        showAiDisclosure: true,
        author: {displayName:$('#author-display-name').value.trim(), bio:$('#author-bio').value.trim(), aboutUrl:$('#author-about-url').value.trim()},
        reviewer: {name:$('#reviewer-name').value.trim(), credentials:$('#reviewer-credentials').value.trim(), profileUrl:$('#reviewer-profile-url').value.trim()},
      },
      seo: {disclosureText:$('#ai-disclosure-text').value.trim(), searchConsoleUrl:$('#search-console-url').value.trim(), searchConsoleSiteUrl:$('#search-console-url').value.trim()},
      contentProfile: {disclosure:$('#ai-disclosure-text').value.trim()},
    });
    state.config = result.config;
    toast('작성자·검토자·품질 게이트 설정을 저장했습니다.');
  } catch (error) {
    toast(error.message, true);
    if (triggerButton) triggerButton.title = error.message;
  } finally {
    if (triggerButton) {
      triggerButton.disabled = false;
      triggerButton.textContent = originalLabel;
    }
  }
}

async function inspectSearchConsole() {
  const inspectionUrl = $('#search-console-inspection-url')?.value.trim() || '';
  const siteUrl = $('#search-console-url')?.value.trim() || '';
  const stateNode = $('#search-console-state');
  const resultNode = $('#search-console-result');
  if (!inspectionUrl || !siteUrl) return toast('Search Console 속성과 검사할 전체 URL을 입력하세요.', true);
  if (stateNode) stateNode.textContent = '검사 중';
  try {
    const result = await api('/api/search-console/inspect', {inspectionUrl, siteUrl});
    if (stateNode) {
      stateNode.textContent = result.verdict === 'PASS' ? '색인 확인' : '확인 필요';
      stateNode.classList.toggle('success', result.verdict === 'PASS');
    }
    if (resultNode) resultNode.textContent = `판정 ${result.verdict || '-'} · ${result.coverageState || '상태 없음'} · 마지막 크롤링 ${result.lastCrawlTime || '-'}`;
    toast('Search Console 공식 URL 검사를 완료했습니다.');
  } catch (error) {
    if (stateNode) stateNode.textContent = '연결 실패';
    if (resultNode) resultNode.textContent = error.message;
    toast(error.message, true);
  }
}

function bindEvents() {
  $$('.nav-item[data-page]').forEach((item) => item.addEventListener('click', () => setPage(item.dataset.page)));
  $$('[data-go]').forEach((button) => button.addEventListener('click', () => setPage(button.dataset.go)));
  $('#refresh-page').addEventListener('click', () => refreshPage());
  $$('[data-generator-mode]').forEach((button) => button.addEventListener('click', () => setGeneratorMode(button.dataset.generatorMode)));
  $('#inspect-source-url')?.addEventListener('click', inspectGeneratorUrl);
  $('#gen-source-url')?.addEventListener('input', () => { state.generatorUrlInspection = null; });
  $('#gen-review-images')?.addEventListener('change', uploadReviewPhotos);
  $('#analyze-keyword').addEventListener('click', analyzeKeyword);
  $('#gen-keyword').addEventListener('keydown', (event) => { if (event.key === 'Enter') analyzeKeyword(); });
  $('#gen-title').addEventListener('change', () => refreshOutlineForTitle().catch((error) => toast(error.message, true)));
  $('#start-generator').addEventListener('click', startGenerator);
  $('#add-outline-item')?.addEventListener('click', () => {
    state.generatorOutline.push('새 소제목');
    renderOutlineEditor();
    requestAnimationFrame(() => $('#outline-list .outline-item:last-child input')?.select());
  });
  $('#enqueue-bulk').addEventListener('click', enqueueBulk);
  $('#start-scheduled-publish')?.addEventListener('click', startScheduledPublish);
  $('#pause-scheduled-publish')?.addEventListener('click', pauseScheduledPublish);
  $('#resume-scheduled-publish')?.addEventListener('click', resumeScheduledPublish);
  $('#clear-job-history')?.addEventListener('click', clearJobHistory);
  $$('.insight-tab').forEach((button) => button.addEventListener('click', () => {
    loadKeywordInsightTab(button.dataset.insightTab).catch((error) => toast(error.message, true));
  }));
  $('#catalog-run').addEventListener('click', () => { state.keywordQuery = $('#catalog-search').value.trim(); state.keywordTier = $('#catalog-grade').value; loadKeywordCatalog(1); });
  $('#catalog-collect')?.addEventListener('click', collectKeywordSignals);
  $('#catalog-search').addEventListener('keydown', (event) => { if (event.key === 'Enter') { state.keywordQuery = event.currentTarget.value.trim(); loadKeywordCatalog(1); } });
  $('#single-search').addEventListener('click', searchSingleKeyword);
  $('#single-keyword').addEventListener('keydown', (event) => { if (event.key === 'Enter') searchSingleKeyword(); });
  $('#run-blog-check').addEventListener('click', runBlogCheck);
  $('#community-collect')?.addEventListener('click', collectCommunityTargets);
  $('#engage-start')?.addEventListener('click', startEngage);
  $('#engage-stop')?.addEventListener('click', stopEngage);
  $('#engage-open-browser')?.addEventListener('click', openEngagementBrowser);
  $('#engage-collect')?.addEventListener('click', collectNeighborPosts);
  $('#engage-auto-start')?.addEventListener('click', startAutoEngage);
  $('#engage-auto-stop')?.addEventListener('click', stopAutoEngage);
  $('#community-clear')?.addEventListener('click', clearCommunityTargets);
  $$('.community-platform-tabs [data-community-platform]').forEach((button) => button.addEventListener('click', () => {
    switchCommunityPlatform(button.dataset.communityPlatform).catch((error) => toast(error.message, true));
  }));
  $('#community-keyword')?.addEventListener('keydown', (event) => { if (event.key === 'Enter') collectCommunityTargets(); });
  $$('.community-filters [data-community-filter]').forEach((button) => button.addEventListener('click', () => {
    $$('.community-filters [data-community-filter]').forEach((item) => item.classList.toggle('active', item === button));
    state.communityFilter = button.dataset.communityFilter;
    renderCommunityTargets();
  }));
  $('#blog-check-input').addEventListener('keydown', (event) => { if (event.key === 'Enter') runBlogCheck(); });
  $('#blog-check-platform').addEventListener('change', () => {
    const platform = $('#blog-check-platform').value;
    const input = $('#blog-check-input');
    input.value = platform === 'tistory' ? (state.config?.tistory?.blogUrl || state.config?.tistory?.blogName || '') : (state.config?.account?.blogId || '');
    input.placeholder = platform === 'tistory' ? '예: trendhouse.tistory.com 또는 trendhouse' : '네이버 블로그 ID 또는 https://blog.naver.com/블로그ID';
    $('#blog-check-result').innerHTML = '<div class="empty-state">블로그 주소를 입력하고 점검을 시작하세요.</div>';
  });
  $('#draft-search').addEventListener('input', refreshDrafts);
  $$('.segmented [data-filter]').forEach((button) => button.addEventListener('click', () => {
    $$('.segmented [data-filter]').forEach((item) => item.classList.toggle('active', item === button));
    state.draftFilter = button.dataset.filter;
    refreshDrafts();
  }));
  $('#save-platforms').addEventListener('click', savePlatforms);
  $('#save-models').addEventListener('click', saveModels);
  $('#upload-product-asset')?.addEventListener('click', uploadProductAsset);
  $('#save-editorial')?.addEventListener('click', saveEditorialSettings);
  $('#save-seo-settings')?.addEventListener('click', saveEditorialSettings);
  $('#inspect-search-console')?.addEventListener('click', inspectSearchConsole);
  $$('[data-platform-session]').forEach((button) => button.addEventListener('click', () => openPlatformSession(button.dataset.platformSession)));
  document.addEventListener('keydown', (event) => { if (event.key === 'Escape') closeModal(); });
}

async function backgroundRefresh() {
  try {
    const active = await api('/api/jobs/active');
    const jobs = active.jobs || [];
    const signature = jobs.map((job) => `${job.id}:${job.status}:${job.progress}:${job.stage}:${job.updatedAt || ''}`).join('|');
    const changed = signature !== state.activeJobSignature;
    state.activeJobSignature = signature;
    state.jobs = jobs;
    if (changed && state.page === 'dashboard') renderActiveJobs(state.jobs);
    if (changed && state.page === 'bulk') refreshJobQueue();
    if (state.activeGeneratorJob && state.page === 'generator') pollGeneratorJob();
  } catch (_error) { /* 다음 주기에 다시 연결 */ }
}

async function boot() {
  $('#today-label').textContent = new Intl.DateTimeFormat('ko-KR', {year:'numeric', month:'long', day:'numeric', weekday:'short'}).format(new Date());
  renderPipeline();
  bindEvents();
  try {
    await loadCore();
    setPage('dashboard', {focus:false});
    setInterval(backgroundRefresh, 5000);
    setInterval(updateScheduleCountdowns, 1000);
  } catch (error) {
    toast(`로컬 서버 연결 실패: ${error.message}`, true);
    $('#active-jobs').innerHTML = `<div class="empty-state">${escapeHtml(error.message)}<br>start-desktop.bat로 다시 실행해 주세요.</div>`;
  }
}

window.addEventListener('DOMContentLoaded', boot);

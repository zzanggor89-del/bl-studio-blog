import {readFile} from 'node:fs/promises';

// Apply the same native SmartEditor styles that the original local workspace
// used after the plain document paste.  Clipboard HTML is intentionally not
// trusted here: Naver sanitizes it differently between editor versions.
const port = process.argv[2] || '9222';
const transfer = JSON.parse(await readFile(new URL('../data/editor-transfer.json', import.meta.url), 'utf8'));
const excludedMainHeadings = /^(참고\s*자료|태그)$/i;
const mainHeadings = (transfer.blocks || [])
  .filter((item) => item?.kind === 'heading' && Number(item.level || 2) <= 2)
  .map((item) => String(item.text || '').replace(/\s+/g, ' ').trim())
  .filter((text) => text && !excludedMainHeadings.test(text));
const secondaryHeadings = (transfer.blocks || [])
  .filter((item) => item?.kind === 'heading' && Number(item.level || 2) > 2)
  .map((item) => String(item.text || '').replace(/\s+/g, ' ').trim())
  .filter(Boolean);

const tabs = await (await fetch(`http://127.0.0.1:${port}/json`)).json();
const tab = tabs.find((item) => String(item.url || '').includes('blog.naver.com/PostWriteForm'));
if (!tab?.webSocketDebuggerUrl) throw new Error('Naver editor tab not found');

const socket = new WebSocket(tab.webSocketDebuggerUrl);
let sequence = 0;
const pending = new Map();
socket.onmessage = (event) => {
  const message = JSON.parse(event.data);
  if (message.id && pending.has(message.id)) {
    pending.get(message.id)(message);
    pending.delete(message.id);
  }
};
await new Promise((resolve, reject) => {
  socket.onopen = resolve;
  socket.onerror = reject;
});

const send = (method, params = {}) => new Promise((resolve) => {
  const id = ++sequence;
  pending.set(id, resolve);
  socket.send(JSON.stringify({id, method, params}));
});
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const evaluate = async (expression) => {
  const response = await send('Runtime.evaluate', {expression, returnByValue: true, awaitPromise: true});
  if (response.result?.exceptionDetails) throw new Error(response.result.exceptionDetails.text || 'Evaluation failed');
  return response.result?.result?.value ?? null;
};
const click = async (point) => {
  if (!point) return false;
  await send('Input.dispatchMouseEvent', {type:'mousePressed', x:point.x, y:point.y, button:'left', clickCount:1});
  await send('Input.dispatchMouseEvent', {type:'mouseReleased', x:point.x, y:point.y, button:'left', clickCount:1});
  return true;
};
const pressKey = async (key, code, virtualKeyCode, modifiers = 0) => {
  await send('Input.dispatchKeyEvent', {type:'rawKeyDown', key, code, windowsVirtualKeyCode:virtualKeyCode, nativeVirtualKeyCode:virtualKeyCode, modifiers});
  await send('Input.dispatchKeyEvent', {type:'keyUp', key, code, windowsVirtualKeyCode:virtualKeyCode, nativeVirtualKeyCode:virtualKeyCode, modifiers});
};
const pressBackspace = () => pressKey('Backspace', 'Backspace', 8);
const normalize = (value) => String(value || '').replace(/\s+/g, ' ').trim();

const metricsBefore = await evaluate(`(() => ({
  images: document.querySelectorAll('.se-component.se-image').length,
  quotations: document.querySelectorAll('.se-quotation.se-l-quotation_line').length
}))()`);
const mainResults = [];

for (const expected of mainHeadings) {
  const state = await evaluate(`(() => {
    const expected = ${JSON.stringify(expected)};
    const norm = (value) => String(value || '').replace(/\\s+/g, ' ').trim();
    const target = [...document.querySelectorAll('.se-text-paragraph')]
      .filter((item) => item.offsetParent && !item.closest('.se-quotation') && norm(item.innerText || item.textContent) === expected)
      .at(-1);
    if (!target) return null;
    const sectionTitle = target.closest('.se-component')?.querySelector('.se-sectionTitle');
    if (sectionTitle) return {alreadyStyled:true};
    target.scrollIntoView({block:'center', inline:'nearest'});
    const range = document.createRange();
    range.selectNodeContents(target);
    const rect = [...range.getClientRects()].find((item) => item.width > 1 && item.height > 1)
      || target.getBoundingClientRect();
    return {x:rect.left + Math.min(12, Math.max(2, rect.width / 2)), y:rect.top + rect.height / 2};
  })()`);
  if (state?.alreadyStyled) {
    mainResults.push({heading:expected, status:'already-styled'});
    continue;
  }
  if (!(await click(state))) {
    mainResults.push({heading:expected, status:'not-found'});
    continue;
  }
  await sleep(100);
  const formatMenu = await evaluate(`(() => {
    const button = [...document.querySelectorAll('button[data-name="text-format"]:not([data-value])')].find((item) => item.offsetParent);
    if (!button) return null;
    const box = button.getBoundingClientRect();
    return {x:box.left + box.width / 2, y:box.top + box.height / 2};
  })()`);
  if (!(await click(formatMenu))) {
    mainResults.push({heading:expected, status:'format-menu-missing'});
    continue;
  }
  await sleep(140);
  const sectionTitleOption = await evaluate(`(() => {
    const button = [...document.querySelectorAll('button[data-name="text-format"][data-value="sectionTitle"]')].find((item) => item.offsetParent);
    if (!button) return null;
    const box = button.getBoundingClientRect();
    return {x:box.left + box.width / 2, y:box.top + box.height / 2};
  })()`);
  if (!(await click(sectionTitleOption))) {
    mainResults.push({heading:expected, status:'section-title-option-missing'});
    continue;
  }
  await sleep(220);
  const verified = await evaluate(`(() => {
    const expected = ${JSON.stringify(expected)};
    const norm = (value) => String(value || '').replace(/\\s+/g, ' ').trim();
    const target = [...document.querySelectorAll('.se-text-paragraph')]
      .find((item) => item.offsetParent && norm(item.innerText || item.textContent) === expected);
    return Boolean(target?.closest('.se-component')?.querySelector('.se-sectionTitle'));
  })()`);
  mainResults.push({heading:expected, status:verified ? 'styled' : 'verification-failed'});
}

const secondaryResults = [];
for (const expected of secondaryHeadings) {
  const state = await evaluate(`(() => {
    const expected = ${JSON.stringify(expected)};
    const norm = (value) => String(value || '').replace(/\\s+/g, ' ').trim();
    const target = [...document.querySelectorAll('.se-text-paragraph')]
      .filter((item) => item.offsetParent && !item.closest('.se-quotation') && norm(item.innerText || item.textContent) === expected)
      .at(-1);
    if (!target) return null;
    const spans = [...target.querySelectorAll('span')];
    const bold = Boolean(target.querySelector('b, strong'));
    const large = spans.length > 0 && spans.every((item) => item.classList.contains('se-fs19'));
    if (bold && large) return {alreadyStyled:true};
    target.scrollIntoView({block:'center', inline:'nearest'});
    const range = document.createRange();
    range.selectNodeContents(target);
    const last = [...range.getClientRects()].filter((rect) => rect.width > 1 && rect.height > 1).at(-1) || target.getBoundingClientRect();
    return {x:Math.max(last.left + 1, last.right - 2), y:last.top + last.height / 2, needsBold:!bold, needsSize:!large};
  })()`);
  if (state?.alreadyStyled) {
    secondaryResults.push({heading:expected, status:'already-styled'});
    continue;
  }
  if (!(await click(state))) {
    secondaryResults.push({heading:expected, status:'not-found'});
    continue;
  }
  await sleep(120);
  await pressKey('Home', 'Home', 36, 8);
  await sleep(100);
  if (state.needsBold) {
    await pressKey('b', 'KeyB', 66, 2);
    await sleep(120);
  }
  if (state.needsSize) {
    const sizeMenu = await evaluate(`(() => {
      const button = [...document.querySelectorAll('button[data-name="font-size"]')].find((item) => item.offsetParent);
      if (!button) return null;
      const box = button.getBoundingClientRect();
      return {x:box.left + box.width / 2, y:box.top + box.height / 2};
    })()`);
    if (!(await click(sizeMenu))) {
      secondaryResults.push({heading:expected, status:'font-menu-missing'});
      continue;
    }
    await sleep(160);
    const sizeOption = await evaluate(`(() => {
      const button = [...document.querySelectorAll('button[data-name="font-size"][data-value="fs19"]')].find((item) => item.offsetParent);
      if (!button) return null;
      const box = button.getBoundingClientRect();
      return {x:box.left + box.width / 2, y:box.top + box.height / 2};
    })()`);
    if (!(await click(sizeOption))) {
      secondaryResults.push({heading:expected, status:'font-option-missing'});
      continue;
    }
    await sleep(220);
  }
  const verified = await evaluate(`(() => {
    const expected = ${JSON.stringify(expected)};
    const norm = (value) => String(value || '').replace(/\\s+/g, ' ').trim();
    const target = [...document.querySelectorAll('.se-text-paragraph')]
      .find((item) => item.offsetParent && norm(item.innerText || item.textContent) === expected);
    if (!target) return false;
    const spans = [...target.querySelectorAll('span')];
    return Boolean(target.querySelector('b, strong')) && spans.length > 0 && spans.every((item) => item.classList.contains('se-fs19'));
  })()`);
  secondaryResults.push({heading:expected, status:verified ? 'styled' : 'verification-failed'});
}

// Related sentences are already grouped into mobile-friendly paragraphs by
// the server. Do not split them again here: sentence-by-sentence Enter presses
// make the published article either too sparse or visually fragmented.
const sentenceSplitResults = [];

// Apply left alignment through SmartEditor's own toolbar so the style survives
// saving and publishing.
const bodyParagraphIds = await evaluate(`[
  ...document.querySelectorAll('.se-component.se-text .se-text-paragraph')
].filter((item) => item.offsetParent && String(item.innerText || item.textContent || '').trim())
 .map((item) => item.id).filter(Boolean)`);
const bodyParagraphResults = [];
for (const paragraphId of bodyParagraphIds || []) {
  const state = await evaluate(`(() => {
    const target = document.getElementById(${JSON.stringify(paragraphId)});
    if (!target || !target.offsetParent) return null;
    if (target.classList.contains('se-text-paragraph-align-left')) return {alreadyStyled:true};
    target.scrollIntoView({block:'center', inline:'nearest'});
    const range = document.createRange();
    range.selectNodeContents(target);
    const rect = [...range.getClientRects()].find((item) => item.width > 1 && item.height > 1)
      || target.getBoundingClientRect();
    return {x:rect.left + Math.min(12, Math.max(2, rect.width / 2)), y:rect.top + rect.height / 2};
  })()`);
  if (state?.alreadyStyled) {
    bodyParagraphResults.push({paragraphId, status:'already-styled'});
    continue;
  }
  if (!(await click(state))) {
    bodyParagraphResults.push({paragraphId, status:'not-found'});
    continue;
  }
  await sleep(90);
  const alignMenu = await evaluate(`(() => {
    const button = [...document.querySelectorAll('button[data-name="align-drop-down-with-justify"]:not([data-value])')]
      .find((item) => item.offsetParent);
    if (!button) return null;
    const box = button.getBoundingClientRect();
    return {x:box.left + box.width / 2, y:box.top + box.height / 2};
  })()`);
  if (!(await click(alignMenu))) {
    bodyParagraphResults.push({paragraphId, status:'align-menu-missing'});
    continue;
  }
  await sleep(90);
  const leftOption = await evaluate(`(() => {
    const button = [...document.querySelectorAll('button[data-name="align-drop-down-with-justify"][data-value="left"]')]
      .find((item) => item.offsetParent);
    if (!button) return null;
    const box = button.getBoundingClientRect();
    return {x:box.left + box.width / 2, y:box.top + box.height / 2};
  })()`);
  if (!(await click(leftOption))) {
    bodyParagraphResults.push({paragraphId, status:'left-option-missing'});
    continue;
  }
  await sleep(120);
  const leftAligned = await evaluate(`document.getElementById(${JSON.stringify(paragraphId)})
    ?.classList.contains('se-text-paragraph-align-left') || false`);
  bodyParagraphResults.push({paragraphId, status:leftAligned ? 'styled' : 'verification-failed'});
}

// Keep body photos from dominating the article on desktop while preserving a
// comfortable mobile width. The representative card can be slightly wider.
const imageIds = await evaluate(`[...document.querySelectorAll('.se-component.se-image')]
  .filter((item) => item.offsetParent).map((item) => item.id).filter(Boolean)`);
const imageResizeResults = [];
for (const imageId of imageIds || []) {
  const imageState = await evaluate(`(() => {
    const component = document.getElementById(${JSON.stringify(imageId)});
    const resource = component?.querySelector('.se-image-resource, img');
    if (!component || !resource) return null;
    component.scrollIntoView({block:'center', inline:'nearest'});
    const box = resource.getBoundingClientRect();
    const representative = Boolean(component.querySelector('.se-set-rep-image-button.se-is-selected'));
    const targetWidth = representative ? 720 : 640;
    if (box.width <= targetWidth + 4) return {alreadySized:true, width:Math.round(box.width), targetWidth};
    return {
      x:box.left + box.width / 2,
      y:box.top + Math.min(24, box.height / 2),
      width:Math.round(box.width),
      height:Math.round(box.height),
      targetWidth,
    };
  })()`);
  if (!imageState) {
    imageResizeResults.push({imageId, status:'not-found'});
    continue;
  }
  if (imageState.alreadySized) {
    imageResizeResults.push({imageId, status:'already-sized', width:imageState.width});
    continue;
  }
  if (!(await click(imageState))) {
    imageResizeResults.push({imageId, status:'select-failed'});
    continue;
  }
  await sleep(100);
  const resizeButton = await evaluate(`(() => {
    const button = [...document.querySelectorAll('button[data-name="image-resizing"]')].find((item) => item.offsetParent);
    if (!button) return null;
    const box = button.getBoundingClientRect();
    return {x:box.left + box.width / 2, y:box.top + box.height / 2};
  })()`);
  if (!(await click(resizeButton))) {
    imageResizeResults.push({imageId, status:'control-missing'});
    continue;
  }
  await sleep(100);
  const widthInput = await evaluate(`(() => {
    const input = document.getElementById('resizing-input-width');
    if (!input || !input.offsetParent) return null;
    const box = input.getBoundingClientRect();
    return {x:box.left + box.width / 2, y:box.top + box.height / 2};
  })()`);
  if (!(await click(widthInput))) {
    imageResizeResults.push({imageId, status:'width-input-missing'});
    continue;
  }
  await pressKey('a', 'KeyA', 65, 2);
  await send('Input.insertText', {text:String(imageState.targetWidth)});
  await sleep(80);
  const applyButton = await evaluate(`(() => {
    const button = [...document.querySelectorAll('.se-custom-layer-resizing-apply-button')].find((item) => item.offsetParent);
    if (!button) return null;
    const box = button.getBoundingClientRect();
    return {x:box.left + box.width / 2, y:box.top + box.height / 2};
  })()`);
  if (!(await click(applyButton))) {
    imageResizeResults.push({imageId, status:'apply-missing'});
    continue;
  }
  await sleep(180);
  const resizedWidth = await evaluate(`Math.round(document.getElementById(${JSON.stringify(imageId)})
    ?.querySelector('.se-image-resource, img')?.getBoundingClientRect().width || 0)`);
  imageResizeResults.push({
    imageId,
    status:Number(resizedWidth || 0) <= Number(imageState.targetWidth || 0) + 5 ? 'resized' : 'verification-failed',
    width:resizedWidth,
    targetWidth:imageState.targetWidth,
  });
}

const metricsAfter = await evaluate(`(() => ({
  images: document.querySelectorAll('.se-component.se-image').length,
  tables: document.querySelectorAll('.se-component.se-table').length,
  quotations: document.querySelectorAll('.se-quotation.se-l-quotation_line').length,
  leftAlignedParagraphs: document.querySelectorAll('.se-component.se-text .se-text-paragraph-align-left').length
}))()`);
socket.close();
const failedMain = mainResults.filter((item) => !['styled', 'already-styled'].includes(item.status));
const failedSecondary = secondaryResults.filter((item) => !['styled', 'already-styled'].includes(item.status));
const failedBodyParagraphs = bodyParagraphResults.filter((item) => !['styled', 'already-styled'].includes(item.status));
console.log(JSON.stringify({
  mainRequested:mainHeadings.length,
  mainStyled:mainResults.length - failedMain.length,
  secondaryRequested:secondaryHeadings.length,
  secondaryStyled:secondaryResults.length - failedSecondary.length,
  bodyParagraphsRequested:bodyParagraphResults.length,
  bodyParagraphsLeftAligned:bodyParagraphResults.length - failedBodyParagraphs.length,
  sentenceSplits:sentenceSplitResults.length,
  imageResizeResults,
  imagesPreserved:metricsBefore.images === metricsAfter.images,
  metricsBefore,
  metricsAfter,
  results:mainResults,
  secondaryResults,
  bodyParagraphResults,
}, null, 2));
if (failedMain.length || failedSecondary.length || failedBodyParagraphs.length || !((metricsBefore.images || 0) <= (metricsAfter.images || 0))) process.exitCode = 2;

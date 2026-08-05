import {readFile} from 'node:fs/promises';
import {findPage, connect} from './cdp_common.mjs';

const port = process.argv[2] || '9237';
const transfer = JSON.parse(await readFile(new URL('../data/editor-transfer.json', import.meta.url), 'utf8'));
const blocks = (transfer.blocks || []).filter((item) => item && item.html && item.kind !== 'separator');
if (!blocks.length) throw new Error('No editor blocks found');

const page = await findPage(port, 'blog.naver.com/PostWriteForm');
const cdp = connect(page.webSocketDebuggerUrl);
const evaluate = async (expression) => {
  const result = await cdp.command('Runtime.evaluate', {expression, returnByValue:true, awaitPromise:true});
  if (result.exceptionDetails) throw new Error(result.exceptionDetails.text || 'Runtime evaluation failed');
  return result.result?.value ?? null;
};
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const pressEnter = async () => {
  await cdp.command('Input.dispatchKeyEvent', {type:'rawKeyDown', key:'Enter', code:'Enter', windowsVirtualKeyCode:13, nativeVirtualKeyCode:13});
  await cdp.command('Input.dispatchKeyEvent', {type:'keyUp', key:'Enter', code:'Enter', windowsVirtualKeyCode:13, nativeVirtualKeyCode:13});
};
const pressSoftBreak = async () => {
  await cdp.command('Input.dispatchKeyEvent', {type:'rawKeyDown', key:'Shift', code:'ShiftLeft', windowsVirtualKeyCode:16, nativeVirtualKeyCode:16, modifiers:8});
  await cdp.command('Input.dispatchKeyEvent', {type:'rawKeyDown', key:'Enter', code:'Enter', windowsVirtualKeyCode:13, nativeVirtualKeyCode:13, modifiers:8});
  await cdp.command('Input.dispatchKeyEvent', {type:'keyUp', key:'Enter', code:'Enter', windowsVirtualKeyCode:13, nativeVirtualKeyCode:13, modifiers:8});
  await cdp.command('Input.dispatchKeyEvent', {type:'keyUp', key:'Shift', code:'ShiftLeft', windowsVirtualKeyCode:16, nativeVirtualKeyCode:16});
};
const click = async (point) => {
  if (!point) return false;
  await cdp.command('Input.dispatchMouseEvent', {type:'mouseMoved', x:point.x, y:point.y});
  await cdp.command('Input.dispatchMouseEvent', {type:'mousePressed', x:point.x, y:point.y, button:'left', buttons:1, clickCount:1});
  await cdp.command('Input.dispatchMouseEvent', {type:'mouseReleased', x:point.x, y:point.y, button:'left', buttons:0, clickCount:1});
  return true;
};
const insertNativeTable = async (block) => {
  const columns = (block.columns || []).map(plain);
  const rows = (block.rows || []).map((row) => (row || []).map(plain));
  const matrix = [columns, ...rows].filter((row) => row.length);
  if (!matrix.length) return false;
  const baseline = await evaluate(`[...document.querySelectorAll('.se-component.se-table')].map((item) => item.id)`);
  const toolbar = await evaluate(`(() => {
    const button = [...document.querySelectorAll('.se-table-toolbar-button[data-name="table"]')]
      .find((item) => item.offsetParent);
    if (!button) return null;
    const box = button.getBoundingClientRect();
    return {x:box.left + box.width / 2, y:box.top + box.height / 2};
  })()`);
  if (!(await click(toolbar))) return false;
  await sleep(260);
  const tableId = await evaluate(`(() => {
    const baseline = new Set(${JSON.stringify(baseline)});
    const table = [...document.querySelectorAll('.se-component.se-table')]
      .find((item) => !baseline.has(item.id));
    return table?.id || '';
  })()`);
  if (!tableId) return false;

  const selectTable = async () => {
    const point = await evaluate(`(() => {
      const table = document.getElementById(${JSON.stringify(tableId)});
      if (!table) return null;
      table.scrollIntoView({block:'center', inline:'nearest'});
      const box = table.querySelector('table')?.getBoundingClientRect() || table.getBoundingClientRect();
      return {x:box.left + box.width / 2, y:box.top + Math.min(18, box.height / 2)};
    })()`);
    return click(point);
  };
  await selectTable();
  await sleep(100);

  for (let rowIndex = 3; rowIndex < matrix.length; rowIndex += 1) {
    const point = await evaluate(`(() => {
      const table = document.getElementById(${JSON.stringify(tableId)});
      const button = [...(table?.querySelectorAll('.se-cell-controlbar-row .se-cell-add-button') || [])].at(-1);
      if (!button) return null;
      const box = button.getBoundingClientRect();
      return {x:box.left + box.width / 2, y:box.top + box.height / 2};
    })()`);
    if (!(await click(point))) break;
    await sleep(120);
  }
  const wantedColumns = Math.max(...matrix.map((row) => row.length));
  for (let columnIndex = 3; columnIndex < wantedColumns; columnIndex += 1) {
    const point = await evaluate(`(() => {
      const table = document.getElementById(${JSON.stringify(tableId)});
      const button = [...(table?.querySelectorAll('.se-cell-controlbar-column .se-cell-add-button') || [])].at(-1);
      if (!button) return null;
      const box = button.getBoundingClientRect();
      return {x:box.left + box.width / 2, y:box.top + box.height / 2};
    })()`);
    if (!(await click(point))) break;
    await sleep(120);
  }

  const values = matrix.flatMap((row) => {
    const padded = [...row];
    while (padded.length < wantedColumns) padded.push('');
    return padded;
  });
  for (let index = 0; index < values.length; index += 1) {
    const point = await evaluate(`(() => {
      const table = document.getElementById(${JSON.stringify(tableId)});
      const cell = table?.querySelectorAll('td')[${index}];
      const paragraph = cell?.querySelector('.se-text-paragraph');
      if (!paragraph) return null;
      paragraph.scrollIntoView({block:'center', inline:'nearest'});
      const box = paragraph.getBoundingClientRect();
      return {x:box.left + Math.min(12, box.width / 2), y:box.top + box.height / 2};
    })()`);
    if (!(await click(point))) continue;
    if (values[index]) {
      await cdp.command('Input.insertText', {text:values[index]});
      inserted += 1;
    }
    await sleep(45);
  }

  await selectTable();
  await sleep(100);
  const headerRow = await evaluate(`(() => {
    const table = document.getElementById(${JSON.stringify(tableId)});
    const button = table?.querySelector('.se-cell-controlbar-row .se-cell-select-button');
    if (!button) return null;
    const box = button.getBoundingClientRect();
    return {x:box.left + box.width / 2, y:box.top + box.height / 2};
  })()`);
  if (await click(headerRow)) {
    await sleep(90);
    const bold = await evaluate(`(() => {
      const button = [...document.querySelectorAll('button[data-name="bold"]')].find((item) => item.offsetParent);
      if (!button) return null;
      const box = button.getBoundingClientRect();
      return {x:box.left + box.width / 2, y:box.top + box.height / 2};
    })()`);
    await click(bold);
    await sleep(100);
  }

  let trailing = await evaluate(`(() => {
    const table = document.getElementById(${JSON.stringify(tableId)});
    const components = [...document.querySelectorAll('.se-section-text .se-component')];
    const index = components.indexOf(table);
    const following = components.slice(index + 1).find((item) => item.classList.contains('se-text'));
    const paragraph = following?.querySelector('.se-text-paragraph');
    if (!paragraph) return null;
    paragraph.scrollIntoView({block:'center', inline:'nearest'});
    const box = paragraph.getBoundingClientRect();
    return {id:paragraph.id, x:box.left + Math.min(12, box.width / 2), y:box.top + box.height / 2};
  })()`);
  if (!trailing) {
    const bottom = await evaluate(`(() => {
      const button = document.querySelector('.se-canvas-bottom-button');
      if (!button) return null;
      button.scrollIntoView({block:'center', inline:'nearest'});
      const box = button.getBoundingClientRect();
      return {x:box.left + box.width / 2, y:box.top + box.height / 2};
    })()`);
    if (await click(bottom)) {
      await sleep(140);
      trailing = await evaluate(`(() => {
        const table = document.getElementById(${JSON.stringify(tableId)});
        const components = [...document.querySelectorAll('.se-components-wrap > .se-component')];
        const index = components.indexOf(table);
        const following = components.slice(index + 1).find((item) => item.classList.contains('se-text'));
        const paragraph = following?.querySelector('.se-text-paragraph');
        if (!paragraph) return null;
        const box = paragraph.getBoundingClientRect();
        return {id:paragraph.id, x:box.left + Math.min(12, box.width / 2), y:box.top + box.height / 2};
      })()`);
    }
  }
  if (!(await click(trailing))) return false;
  await evaluate(`(() => {
    const paragraph = document.getElementById(${JSON.stringify(trailing?.id || '')});
    if (!paragraph) return false;
    const selection = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(paragraph);
    range.collapse(false);
    selection.removeAllRanges();
    selection.addRange(range);
    return true;
  })()`);
  await pressEnter();
  await sleep(100);
  return true;
};

const target = await evaluate(`(() => {
  const section = document.querySelector('.se-section-text');
  if (!section) return {ok:false, reason:'body'};
  const paragraphs = [...section.querySelectorAll('.se-text-paragraph')].filter((item) => item.offsetParent);
  const target = paragraphs.at(-1);
  if (!target) return {ok:false, reason:'paragraph'};
  const clone = section.cloneNode(true);
  clone.querySelectorAll('.se-placeholder, .__se_placeholder, [class*="placeholder"]').forEach((item) => item.remove());
  const existing = String(clone.innerText || '').replace(/\\s+/g, ' ').trim();
  target.click();
  target.focus?.();
  const selection = window.getSelection();
  const range = document.createRange();
  range.selectNodeContents(target);
  range.collapse(false);
  selection.removeAllRanges();
  selection.addRange(range);
  return {ok:true, existing};
})()`);
if (!target?.ok) throw new Error(target?.reason || 'Naver body target not found');
if (target.existing) throw new Error('Naver body already contains text');

const plain = (value) => String(value || '')
  .replace(/\[([^\]]+)\]\([^\s)]+\)/g, '$1')
  .replace(/[*_`]/g, '')
  .replace(/\s+/g, ' ')
  .trim();
const balancedLines = (value, maxChars = 48) => {
  const text = plain(value);
  if (!text || text.length <= maxChars) return [text].filter(Boolean);
  const words = text.split(/\s+/).filter(Boolean);
  const lines = [];
  let current = '';
  for (const word of words) {
    const next = current ? `${current} ${word}` : word;
    if (current && next.length > maxChars) {
      lines.push(current);
      current = word;
    } else {
      current = next;
    }
  }
  if (current) lines.push(current);
  if (lines.length > 1 && lines.at(-1).length < 16) {
    const tail = lines.pop();
    const previous = lines.pop();
    const combined = `${previous} ${tail}`;
    const pivot = Math.ceil(combined.length / 2);
    let splitAt = combined.lastIndexOf(' ', pivot);
    if (splitAt < 16) splitAt = combined.indexOf(' ', pivot);
    if (splitAt > 0) {
      lines.push(combined.slice(0, splitAt), combined.slice(splitAt + 1));
    } else {
      lines.push(previous, tail);
    }
  }
  return lines;
};
let inserted = 0;
for (const block of blocks) {
  if (block.kind === 'table') {
    if (!(await insertNativeTable(block))) throw new Error('Native Naver table insertion failed');
    continue;
  }
  const lines = block.kind === 'list'
    ? String(block.text || '').split(/\r?\n/).map(plain).filter(Boolean)
    : block.kind === 'paragraph' || block.kind === 'quote' || block.kind === 'editorial_note'
      ? balancedLines(block.text)
      : [plain(block.text)].filter(Boolean);
  for (let lineIndex = 0; lineIndex < lines.length; lineIndex += 1) {
    await cdp.command('Input.insertText', {text:lines[lineIndex]});
    inserted += 1;
    await sleep(45);
    if (lineIndex < lines.length - 1 && block.kind !== 'list') {
      await pressSoftBreak();
    } else {
      await pressEnter();
    }
    await sleep(55);
  }
  // One empty native paragraph separates semantic paragraph groups. Related
  // sentences stay together inside the same block and wrap naturally.
  await pressEnter();
  await sleep(55);
}
await sleep(1500);
const verification = await evaluate(`(() => {
  const normalize = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const nodes = [...document.querySelectorAll('.se-section-text .se-text-paragraph')].filter((item) => item.offsetParent);
  const actual = normalize(nodes.map((item) => item.innerText || item.textContent || '').join(' '));
  const expected = normalize(${JSON.stringify(blocks.map((item) => plain(item.text)).join(' '))});
  return {inserted:${JSON.stringify(inserted)}, actualLength:actual.length, expectedLength:expected.length, headFound:actual.includes(expected.slice(0, 70)), tailFound:actual.includes(expected.slice(-70)), paragraphs:nodes.length};
})()`);
cdp.close();
console.log(JSON.stringify({ok:Boolean(verification?.headFound && (verification?.tailFound || verification?.actualLength >= verification?.expectedLength * 0.72)), ...verification}, null, 2));
// The desktop verifier performs a second DOM check after the renderer settles.
// Do not turn a timing-sensitive DOM snapshot into a process failure: the
// text has already been sent to SmartEditor and the desktop side can inspect
// the settled editor before deciding whether a fallback is safe.

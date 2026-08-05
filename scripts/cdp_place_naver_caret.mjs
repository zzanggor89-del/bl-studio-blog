const port = process.argv[2] || '9237';
const expected = String(process.argv[3] || '').replace(/\s+/g, ' ').trim();
if (!expected) process.exit(2);

const tabs = await (await fetch(`http://127.0.0.1:${port}/json`)).json();
const tab = tabs.find((item) => String(item.url || '').includes('blog.naver.com/PostWriteForm'));
if (!tab?.webSocketDebuggerUrl) process.exit(3);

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

const located = await send('Runtime.evaluate', {
  expression: `(() => {
    const expected = ${JSON.stringify(expected)};
    const topPlacement = expected === '__BLOGFLOW_TOP__';
    const norm = (value) => String(value || '').replace(/\\s+/g, ' ').trim();
    const visible = [...document.querySelectorAll('.se-text-paragraph')]
      .filter((item) => item.offsetParent);
    const target = topPlacement
      ? visible[0]
      : visible.filter((item) => norm(item.innerText || item.textContent) === expected).at(-1);
    if (!target) return null;
    target.scrollIntoView({block: 'center', inline: 'nearest'});
    const range = document.createRange();
    range.selectNodeContents(target);
    const rects = [...range.getClientRects()].filter((rect) => rect.width > 1 && rect.height > 1);
    const rect = (topPlacement ? rects[0] : rects.at(-1)) || target.getBoundingClientRect();
    return topPlacement
      ? {x: rect.left + 2, y: rect.top + rect.height / 2, key: 'Home'}
      : {x: Math.max(rect.left + 1, rect.right - 2), y: rect.top + rect.height / 2, key: 'End'};
  })()`,
  returnByValue: true,
});
const point = located.result?.result?.value;
if (!point) {
  socket.close();
  process.exit(4);
}

// SmartEditor maintains a private caret model. A DOM Range alone is not
// enough; trusted CDP mouse/key events update the same model used by a user.
await send('Input.dispatchMouseEvent', {type: 'mousePressed', x: point.x, y: point.y, button: 'left', clickCount: 1});
await send('Input.dispatchMouseEvent', {type: 'mouseReleased', x: point.x, y: point.y, button: 'left', clickCount: 1});
await sleep(120);
const keyCode = point.key === 'Home' ? 36 : 35;
await send('Input.dispatchKeyEvent', {type: 'rawKeyDown', key: point.key, code: point.key, windowsVirtualKeyCode: keyCode, nativeVirtualKeyCode: keyCode});
await send('Input.dispatchKeyEvent', {type: 'keyUp', key: point.key, code: point.key, windowsVirtualKeyCode: keyCode, nativeVirtualKeyCode: keyCode});
await sleep(100);
socket.close();
console.log(JSON.stringify({positioned: true, target: expected}));

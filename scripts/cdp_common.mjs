const DEFAULT_HOST = '127.0.0.1';

export async function findPage(port, needle = '') {
  let lastError = '';
  for (let attempt = 0; attempt < 24; attempt += 1) {
    try {
      const response = await fetch(`http://${DEFAULT_HOST}:${port}/json/list`);
      if (!response.ok) throw new Error(`DevTools target list failed: ${response.status}`);
      const targets = await response.json();
      const pages = targets.filter((item) => item.type === 'page' && item.webSocketDebuggerUrl);
      const matched = pages.find((item) => !needle || String(item.url || '').includes(needle));
      const page = matched || (!needle ? pages.find((item) => /^https?:/i.test(String(item.url || ''))) : null);
      if (page) return page;
      lastError = `No browser page matched: ${needle}`;
    } catch (error) {
      lastError = String(error?.message || error || 'DevTools target lookup failed');
    }
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  throw new Error(lastError || `No browser page matched: ${needle}`);
}

export function connect(webSocketUrl) {
  const socket = new WebSocket(webSocketUrl);
  let nextId = 0;
  const pending = new Map();

  socket.onmessage = (event) => {
    let message;
    try { message = JSON.parse(String(event.data)); } catch (_) { return; }
    if (!message.id || !pending.has(message.id)) return;
    const callback = pending.get(message.id);
    pending.delete(message.id);
    if (message.error) callback.reject(new Error(message.error.message || 'CDP command failed'));
    else callback.resolve(message.result || {});
  };

  const ready = new Promise((resolve, reject) => {
    socket.onopen = resolve;
    socket.onerror = () => reject(new Error('DevTools WebSocket connection failed'));
  });

  const command = async (method, params = {}) => {
    await ready;
    const id = ++nextId;
    const result = new Promise((resolve, reject) => pending.set(id, {resolve, reject}));
    socket.send(JSON.stringify({id, method, params}));
    return result;
  };

  const close = () => {
    for (const {reject} of pending.values()) reject(new Error('CDP connection closed'));
    pending.clear();
    try { socket.close(); } catch (_) {}
  };

  return {command, close};
}

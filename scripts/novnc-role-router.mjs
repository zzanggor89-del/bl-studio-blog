import http from 'node:http';

const HOST = '127.0.0.1';
const LISTEN_PORT = Number(process.env.BLOGFLOW_NOVNC_ROUTER_PORT || 6080);
const DEFAULT_ROLE = 'naver-editor';

const ROLE_PORTS = {
  'naver-editor': 6081,
  'tistory-editor': 6082,
  'naver-engage': 6083,
  'tistory-engage': 6084,
};

function resolveTarget(requestUrl) {
  const rawPath = String(requestUrl || '/').split('?')[0];
  const match = rawPath.match(/^\/?(naver-editor|tistory-editor|naver-engage|tistory-engage)(?:\/|$)/);
  const role = match?.[1] || DEFAULT_ROLE;
  const prefix = match ? `/${role}` : '';
  const targetPath = rawPath.slice(prefix.length) || '/';
  const queryIndex = String(requestUrl || '').indexOf('?');
  const query = queryIndex >= 0 ? String(requestUrl).slice(queryIndex) : '';
  return { role, port: ROLE_PORTS[role], path: `${targetPath}${query}` };
}

function proxyHttp(request, response) {
  const target = resolveTarget(request.url);
  const upstream = http.request({
    hostname: HOST,
    port: target.port,
    method: request.method,
    path: target.path,
    headers: { ...request.headers, host: `${HOST}:${target.port}` },
  }, (upstreamResponse) => {
    response.writeHead(upstreamResponse.statusCode || 502, upstreamResponse.headers);
    upstreamResponse.pipe(response);
  });
  upstream.on('error', (error) => {
    if (!response.headersSent) response.writeHead(502, { 'content-type': 'text/plain; charset=utf-8' });
    response.end(`noVNC role proxy error: ${error.message}`);
  });
  request.pipe(upstream);
}

function proxyUpgrade(request, clientSocket, head) {
  const target = resolveTarget(request.url);
  const upstream = http.request({
    hostname: HOST,
    port: target.port,
    method: 'GET',
    path: target.path,
    headers: { ...request.headers, host: `${HOST}:${target.port}` },
  });
  upstream.on('upgrade', (upstreamResponse, upstreamSocket, upstreamHead) => {
    const lines = [`HTTP/1.1 ${upstreamResponse.statusCode} ${upstreamResponse.statusMessage || ''}`];
    for (const [name, value] of Object.entries(upstreamResponse.headers)) {
      const values = Array.isArray(value) ? value : [value];
      for (const item of values) lines.push(`${name}: ${item}`);
    }
    clientSocket.write(`${lines.join('\r\n')}\r\n\r\n`);
    if (upstreamHead.length) clientSocket.write(upstreamHead);
    if (head.length) upstreamSocket.write(head);
    clientSocket.pipe(upstreamSocket);
    upstreamSocket.pipe(clientSocket);
    upstreamSocket.on('error', () => clientSocket.destroy());
    clientSocket.on('error', () => upstreamSocket.destroy());
  });
  upstream.on('error', (error) => {
    clientSocket.end(`HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n${error.message}`);
  });
  upstream.end();
}

const server = http.createServer(proxyHttp);
server.on('upgrade', proxyUpgrade);
server.listen(LISTEN_PORT, HOST, () => {
  console.log(`[noVNC-role-router] listening ${HOST}:${LISTEN_PORT}`);
});

for (const signal of ['SIGINT', 'SIGTERM']) {
  process.on(signal, () => server.close(() => process.exit(0)));
}

#!/usr/bin/env node
'use strict';

// This bridge discovers only a port, never credentials. Authentication remains
// the gate's key check and the daemon's HTTP / WebSocket token checks.
const http = require('node:http');
const net = require('node:net');
const fs = require('node:fs');
const { createRequire } = require('node:module');
const { WebSocket, WebSocketServer } = createRequire('/usr/local/lib/node_modules/codex-relay/package.json')('ws');

const SAFE_HEADERS = {
  'cache-control': 'no-store',
  'referrer-policy': 'no-referrer',
  'x-content-type-options': 'nosniff',
};
const FRAME_SOURCE = 'f.src = "http://127.0.0.1:" + port +';
const STATIC_PATHS = new Set(['/', '/index.html', '/app.js', '/app.css']);

function origin(value) {
  if (typeof value !== 'string') throw new Error('Invalid bridge origin');
  let parsed;
  try { parsed = new URL(value); } catch { throw new Error('Invalid bridge origin'); }
  if (!['http:', 'https:'].includes(parsed.protocol) || parsed.origin !== value ||
      parsed.username || parsed.password || !parsed.hostname || /[<>"'\\\s]/.test(value)) {
    throw new Error('Invalid bridge origin');
  }
  return parsed;
}

function validPort(value) {
  return Number.isInteger(value) && value >= 1024 && value <= 65535;
}

function cleanHeaders(input) {
  const result = { ...input };
  const connection = String(result.connection || '').split(',').map(v => v.trim().toLowerCase());
  for (const key of [...connection, 'connection', 'keep-alive', 'proxy-authenticate',
    'proxy-authorization', 'te', 'trailer', 'transfer-encoding', 'upgrade']) delete result[key];
  return result;
}

function createBridge(config) {
  if (!config || typeof config !== 'object' || Array.isArray(config) ||
      !validPort(config.listenPort) || !validPort(config.gatePort) ||
      config.listenPort === config.gatePort ||
      typeof config.listenHost !== 'string' ||
      (!net.isIP(config.listenHost) && config.listenHost !== 'localhost')) {
    throw new Error('Invalid bridge configuration');
  }
  const publicUrl = origin(config.publicOrigin);
  const magpieUrl = origin(config.magpieOrigin);
  const { listenHost, listenPort, gatePort } = config;
  const publicOrigin = publicUrl.origin;
  const magpieOrigin = magpieUrl.origin;
  const gateOrigin = `http://127.0.0.1:${gatePort}`;
  const reserved = new Set([listenPort, gatePort, Number(magpieUrl.port || (magpieUrl.protocol === 'https:' ? 443 : 80))]);
  const hosts = new Set([publicUrl.host, `127.0.0.1:${listenPort}`, `localhost:${listenPort}`, `[::1]:${listenPort}`]);
  let daemonPort = null;
  const sockets = new Set();
  const pending = new Set();
  const webSockets = new Set();
  const wsServer = new WebSocketServer({ noServer: true, perMessageDeflate: false });
  wsServer.on('headers', headers => {
    for (const [key, value] of Object.entries(SAFE_HEADERS)) headers.push(`${key}: ${value}`);
  });

  function deny(res, status) {
    if (res.headersSent) { res.destroy(); return; }
    res.writeHead(status, { ...SAFE_HEADERS, 'content-type': 'text/plain; charset=utf-8' });
    res.end(status === 503 ? 'Agent Console unavailable' : http.STATUS_CODES[status]);
  }

  function requestPath(req) {
    // Only origin-form URLs; reject encoded separators/dot paths before URL
    // normalization so a client cannot expand the upstream route allowlist.
    const raw = req.url || '';
    if (!raw.startsWith('/') || raw.startsWith('//') || /[\\#\r\n]/.test(raw)) return null;
    const rawPath = raw.split('?')[0];
    if (/%(?:2e|2f|5c)/i.test(rawPath) || rawPath.split('/').some(v => v === '.' || v === '..')) return null;
    return new URL(raw, publicOrigin);
  }

  function allowedOrigin(value) {
    return value === undefined || value === 'null' || value === publicOrigin || value === magpieOrigin;
  }

  function upstreamHeaders(req, port, gate = false) {
    const headers = cleanHeaders(req.headers);
    headers.host = `127.0.0.1:${port}`;
    // These are never credentials and must not let clients impersonate a proxy.
    for (const key of Object.keys(headers)) {
      if (key === 'forwarded' || key.startsWith('x-forwarded-')) delete headers[key];
    }
    if (gate) {
      delete headers.origin;
      headers['accept-encoding'] = 'identity';
      delete headers['if-none-match'];
      delete headers['if-modified-since'];
    } else if (headers.origin !== undefined && headers.origin !== 'null') {
      headers.origin = `http://127.0.0.1:${port}`;
    }
    return headers;
  }

  function responseHeaders(upstream, req, port) {
    const headers = { ...cleanHeaders(upstream.headers), ...SAFE_HEADERS };
    if (req.headers.origin && req.headers.origin !== 'null' &&
        headers['access-control-allow-origin'] === `http://127.0.0.1:${port}`) {
      headers['access-control-allow-origin'] = req.headers.origin;
    }
    return headers;
  }

  function rewriteWrapper(body, csp) {
    if (body.split(FRAME_SOURCE).length !== 2 || typeof csp !== 'string') throw new Error('Wrapper changed');
    const directives = csp.split(';').map(part => part.trim()).filter(Boolean);
    for (const name of ['frame-src', 'frame-ancestors']) {
      if (directives.filter(part => part.split(/\s+/)[0] === name).length !== 1) throw new Error('Wrapper changed');
    }
    return {
      body: body.replace(FRAME_SOURCE, `f.src = ${JSON.stringify(publicOrigin)} +`),
      csp: directives.map(part => {
        if (part.startsWith('frame-src ')) return `frame-src ${publicOrigin}`;
        if (part.startsWith('frame-ancestors ')) return `frame-ancestors 'self' ${magpieOrigin}`;
        return part;
      }).join('; '),
    };
  }

  function handleGateResponse(req, res, upstream, pathname) {
    const headers = responseHeaders(upstream, req, gatePort);
    if (pathname === '/open' && upstream.statusCode === 302) {
      upstream.resume();
      try {
        const target = new URL(upstream.headers.location);
        const fragment = new URLSearchParams(target.hash.slice(1));
        const rawPort = fragment.get('p');
        const port = Number(rawPort);
        if (target.origin !== gateOrigin || target.username || target.password || target.pathname !== '/app' ||
            fragment.getAll('p').length !== 1 || !/^[1-9][0-9]{3,4}$/.test(rawPort || '') ||
            !validPort(port) || reserved.has(port) || !/^[0-9a-f]{32,128}$/i.test(fragment.get('t') || '')) {
          throw new Error('Invalid gate redirect');
        }
        daemonPort = port;
        headers.location = publicOrigin + target.pathname + target.search + target.hash;
        delete headers['content-length'];
        res.writeHead(302, headers);
        res.end();
      } catch { deny(res, 503); }
      return;
    }
    if (pathname !== '/app' || upstream.statusCode !== 200) {
      upstream.resume();
      // Gate errors can contain internal paths; expose only their status.
      deny(res, [400, 403, 404].includes(upstream.statusCode) ? upstream.statusCode : 503);
      return;
    }
    let size = 0;
    const chunks = [];
    upstream.on('data', chunk => {
      size += chunk.length;
      if (size > 2 * 1024 * 1024) { upstream.destroy(); deny(res, 503); return; }
      chunks.push(chunk);
    });
    upstream.on('error', () => deny(res, 503));
    upstream.on('end', () => {
      if (res.writableEnded || res.destroyed) return;
      try {
        if (upstream.headers['content-encoding'] && upstream.headers['content-encoding'] !== 'identity') throw new Error('Encoded wrapper');
        const rewritten = rewriteWrapper(Buffer.concat(chunks).toString('utf8'), headers['content-security-policy']);
        headers['content-security-policy'] = rewritten.csp;
        headers['content-length'] = Buffer.byteLength(rewritten.body);
        delete headers.etag;
        delete headers['last-modified'];
        res.writeHead(200, headers);
        res.end(rewritten.body);
      } catch { deny(res, 503); }
    });
  }

  const server = http.createServer((req, res) => {
    if (!hosts.has(req.headers.host)) return deny(res, 421);
    const url = requestPath(req);
    if (!url) return deny(res, 404);
    const gate = url.pathname === '/open' || url.pathname === '/app';
    if ((gate && req.headers.origin !== undefined) || (!gate && !allowedOrigin(req.headers.origin))) return deny(res, 403);
    if (gate ? req.method !== 'GET' : !(STATIC_PATHS.has(url.pathname) || url.pathname.startsWith('/api/') || url.pathname.startsWith('/attachments/'))) return deny(res, 404);
    if (!gate && STATIC_PATHS.has(url.pathname) && !['GET', 'HEAD'].includes(req.method)) return deny(res, 404);
    const port = gate ? gatePort : daemonPort;
    if (!port) return deny(res, 503);
    if (gate) url.searchParams.delete('back');
    const upstream = http.request({
      hostname: '127.0.0.1', port, method: req.method,
      path: url.pathname + url.search, headers: upstreamHeaders(req, port, gate),
    }, response => {
      if (gate) return handleGateResponse(req, res, response, url.pathname);
      res.writeHead(response.statusCode, responseHeaders(response, req, port));
      response.on('error', () => res.destroy());
      response.pipe(res);
    });
    pending.add(upstream);
    upstream.on('close', () => pending.delete(upstream));
    upstream.setTimeout(30000, () => upstream.destroy());
    upstream.on('error', () => deny(res, 503));
    req.on('aborted', () => upstream.destroy());
    res.on('close', () => { if (!res.writableEnded) upstream.destroy(); });
    req.pipe(upstream);
  });

  server.on('connection', socket => {
    sockets.add(socket);
    socket.on('close', () => sockets.delete(socket));
  });
  server.on('upgrade', (req, socket, head) => {
    const reject = status => socket.end(`HTTP/1.1 ${status} ${http.STATUS_CODES[status]}\r\nConnection: close\r\nCache-Control: no-store\r\nReferrer-Policy: no-referrer\r\nContent-Length: 0\r\n\r\n`);
    socket.on('error', () => socket.destroy());
    if (!hosts.has(req.headers.host)) return reject(421);
    if (!allowedOrigin(req.headers.origin)) return reject(403);
    const url = requestPath(req);
    if (!url || url.pathname !== '/ws' || req.method !== 'GET') return reject(404);
    const port = daemonPort;
    if (!port) return reject(503);
    const headers = upstreamHeaders(req, port);
    // ws generates its own handshake; application headers remain unchanged.
    for (const key of Object.keys(headers)) if (key.startsWith('sec-websocket-')) delete headers[key];
    const protocols = req.headers['sec-websocket-protocol']?.split(',').map(v => v.trim());
    let upstream;
    try {
      upstream = new WebSocket(`ws://127.0.0.1:${port}${url.pathname}${url.search}`, protocols, {
        headers, perMessageDeflate: false, handshakeTimeout: 10000, followRedirects: false,
      });
    } catch { return reject(503); }
    webSockets.add(upstream);
    let downstream;
    socket.once('close', () => upstream.terminate());
    upstream.on('error', () => { if (downstream) downstream.terminate(); else reject(503); });
    upstream.on('close', (code, reason) => {
      webSockets.delete(upstream);
      if (downstream?.readyState === WebSocket.OPEN) {
        if (code === 1006 || code === 1005) downstream.terminate(); else downstream.close(code, reason);
      }
    });
    upstream.on('open', () => {
      if (socket.destroyed) return upstream.terminate();
      wsServer.handleUpgrade(req, socket, head, client => {
        downstream = client;
        webSockets.add(client);
        client.on('error', () => upstream.terminate());
        client.on('message', (data, binary) => {
          if (upstream.readyState === WebSocket.OPEN) upstream.send(data, { binary });
        });
        upstream.on('message', (data, binary) => {
          if (client.readyState === WebSocket.OPEN) client.send(data, { binary });
        });
        client.on('close', (code, reason) => {
          webSockets.delete(client);
          if (code === 1006 || code === 1005) upstream.terminate(); else upstream.close(code, reason);
        });
      });
    });
  });

  return {
    server,
    listen: () => new Promise((resolve, reject) => {
      server.once('error', reject);
      server.listen(listenPort, listenHost, () => { server.off('error', reject); resolve(server); });
    }),
    close: () => new Promise(resolve => {
      for (const request of pending) request.destroy();
      for (const ws of webSockets) ws.terminate();
      for (const socket of sockets) socket.destroy();
      server.close(() => resolve());
      wsServer.close();
    }),
  };
}

module.exports = { createBridge };

if (require.main === module) {
  let bridge;
  try { bridge = createBridge(JSON.parse(fs.readFileSync(process.argv[2], 'utf8'))); }
  catch { process.stderr.write('Agent Console bridge: invalid configuration\n'); process.exit(1); }
  bridge.listen().catch(() => { process.stderr.write('Agent Console bridge: listen failed\n'); process.exit(1); });
  const stop = () => bridge.close().then(() => process.exit(0));
  process.on('SIGTERM', stop);
  process.on('SIGINT', stop);
  const parentPid = process.ppid;
  const parentCheck = setInterval(() => { if (process.ppid !== parentPid) stop(); }, 2000);
  parentCheck.unref();
}

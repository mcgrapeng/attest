'use strict';
/**
 * Node 故障注入补丁 —— 用 `NODE_OPTIONS=--require <本文件>` 挂进目标仓库的测试进程。
 *
 * 两个环境变量（形状由 `fault_inject.py` 钉死，两边不一致的后果是补丁读不到
 * 规格、全部注入静默失效）：
 *
 * - `ATTEST_FAULT_SPEC`：`{"faults":[{"id","kind","mode","target","after"}, …]}`
 * - `ATTEST_FAULT_LOG`：观测日志（JSONL）路径，事件键名 `event` / `fault_id` /
 *   `reason` / `message`，事件类型 `injected` / `asserted` / `unsupported` / `error`
 *
 * 三条硬约束：
 *
 * 1. **target 一律精确匹配**（http 主机名全等、db 端口字符串全等、file 路径前缀）。
 *    补丁会被 npm、vitest 这些宿主进程加载，它们也是 node 进程 —— 子串或后缀
 *    匹配会把故障打到宿主自己的网络请求上。
 * 2. **fail-safe**：整个补丁体包在 try/catch 里，任何异常写一条 `error` 事件后
 *    return，绝不把异常冒给宿主；规格解析失败时写 `error` 并立即 return（不拦
 *    任何东西）。拦截器内部出错时写 `error` 后退回原始函数。
 * 3. **拦不到就如实记 `unsupported`**，绝不静默不注入 —— 静默不注入会被下游判成
 *    「没故障所以绿」。
 *
 * 零第三方依赖：只用 Node 标准库。
 *
 * `after` 的语义：第 `after + 1` 次匹配**起**注入（after=0 ⇒ 第一次就注入）。
 * 注入是持续性的：故障一旦生效，后续每次匹配都继续注入 —— 只注入一次的话，
 * 调用方重试一次就把故障躲过去了，判据会看到「有故障点却没影响」。
 */

const fs = require('fs');
const http = require('http');
const https = require('https');
const net = require('net');
const path = require('path');
const { EventEmitter } = require('events');
const { Readable, Writable } = require('stream');
const { createRequire } = require('module');
const { fileURLToPath } = require('url');

const PATCH_PATH = __filename;
const ENV_SPEC = 'ATTEST_FAULT_SPEC';
const ENV_LOG = 'ATTEST_FAULT_LOG';

/** impl 返回它 ⇒ 没命中，交给原始函数。 */
const PASS = Symbol('attest.pass');
/** 打在注入出来的 Error 上：catch 到它要原样再抛，不能当补丁 bug 处理。 */
const INJECTED = '__attest_injected';

// 补丁自己的日志写与「退回原始行为」都必须走原始函数 —— 否则 file 类故障会
// 拦到补丁自己写日志，写不出事件就等于静默失效。
const ORIG = {
  appendFileSync: fs.appendFileSync,
  writeFileSync: fs.writeFileSync,
  writeFile: fs.writeFile,
  appendFile: fs.appendFile,
  createWriteStream: fs.createWriteStream,
  socketConnect: net.Socket.prototype.connect,
  fetch: typeof globalThis.fetch === 'function' ? globalThis.fetch : null,
};

const HTTP_MODES = ['timeout', 'status_500', 'reset'];
const INSTALLED = new Set();
const LOGGED_UNSUPPORTED = new Set();

let LOG_PATH = '';
/** 补丁正在写观测日志 —— 这期间 file 类故障一律放行。 */
let LOGGING = false;
/** [{spec: {id, kind, mode, target, after}, count: 0}] */
let FAULTS = [];

function msg(e) {
  return e && e.message ? String(e.message) : String(e);
}

/** 观测日志：**单次 write 一整行** —— 分两次写会被 parse_log 静默跳过。 */
function logEvent(ev) {
  if (!LOG_PATH) return;
  // 重入保护：Node 的 fs.appendFileSync 内部会调**导出的** fs.writeFileSync
  //（实测 v22），只把原始函数存下来挡不住 —— 日志路径落在故障 target 前缀下时
  // 会无限递归，一条事件都写不出来。
  LOGGING = true;
  try {
    ORIG.appendFileSync(LOG_PATH, JSON.stringify(ev) + '\n');
  } catch (_) {
    // 日志写不进去也不能把异常冒给宿主。
  } finally {
    LOGGING = false;
  }
}

function faultError(code, text) {
  const e = new Error(text);
  e.code = code;
  e[INJECTED] = true;
  return e;
}

/** 第 after + 1 次匹配起注入。 */
function shouldInject(f) {
  f.count += 1;
  return f.count > f.spec.after;
}

/** 第一个「匹配且该注入」的故障点；没匹配的不计数。 */
function pick(kind, modes, matches) {
  for (const f of FAULTS) {
    if (f.spec.kind !== kind || modes.indexOf(f.spec.mode) === -1) continue;
    if (!matches(f.spec)) continue;
    if (shouldInject(f)) return f;
  }
  return null;
}

function logInjected(f) {
  logEvent({
    event: 'injected',
    fault_id: f.spec.id,
    kind: f.spec.kind,
    mode: f.spec.mode,
    target: f.spec.target,
  });
}

/** 包一层拦截器：补丁自己出错 ⇒ 记 error 并退回原始函数；注入的故障 ⇒ 原样抛出。 */
function wrap(orig, impl) {
  return function (...args) {
    try {
      const out = impl.call(this, args, orig);
      if (out !== PASS) return out;
    } catch (e) {
      if (e && e[INJECTED]) throw e;
      logEvent({ event: 'error', fault_id: '', message: '拦截器异常：' + msg(e) });
    }
    return orig.apply(this, args);
  };
}

/** 栈里第一个非补丁文件的路径 —— `asserted` 事件的 `by`。 */
function callerOf() {
  const stack = new Error().stack || '';
  for (const line of stack.split('\n').slice(1)) {
    const m = line.match(/(?:^|[\s(])((?:\/|[A-Za-z]:[\\/]|file:\/\/\/)[^()\s]*):\d+:\d+\)?\s*$/);
    if (!m) continue;
    if (m[1] !== PATCH_PATH) return m[1];
  }
  return '';
}

// ------------------------------------------------------------------ 规格

function loadSpec(raw) {
  let data;
  try {
    data = JSON.parse(raw);
  } catch (e) {
    logEvent({ event: 'error', fault_id: '', message: '规格不是合法 JSON：' + msg(e) });
    return null;
  }
  const rows = data && Array.isArray(data.faults) ? data.faults : null;
  if (!rows) {
    logEvent({ event: 'error', fault_id: '', message: '规格缺 faults 数组' });
    return null;
  }
  const out = [];
  for (let i = 0; i < rows.length; i++) {
    const r = rows[i];
    const after = r && r.after === undefined ? 0 : r && r.after;
    const ok = r && typeof r === 'object'
      && typeof r.id === 'string' && r.id
      && typeof r.kind === 'string' && r.kind
      && typeof r.mode === 'string' && r.mode
      && typeof r.target === 'string' && r.target
      && Number.isInteger(after) && after >= 0;
    if (!ok) {
      // fail-safe：一条不合法就整份作废，不拦任何东西（下游看到 error 会阻塞）。
      logEvent({
        event: 'error',
        fault_id: r && typeof r.id === 'string' ? r.id : '',
        message: '规格第 ' + (i + 1) + ' 条不合法（缺 id/kind/mode/target，或 after 不是非负整数）',
      });
      return null;
    }
    out.push({
      spec: { id: r.id, kind: r.kind, mode: r.mode, target: r.target, after: after },
      count: 0,
    });
  }
  return out;
}

// ------------------------------------------------------------------ http

function hostOfOptions(o) {
  const h = o.hostname || o.host;
  if (typeof h !== 'string') return '';
  if (h.charAt(0) === '[') return h.toLowerCase();
  const i = h.indexOf(':');
  return (i === -1 ? h : h.slice(0, i)).toLowerCase();
}

function hostOf(args) {
  const a = args[0];
  if (typeof a === 'string' || a instanceof URL) {
    try {
      return new URL(String(a)).hostname.toLowerCase();
    } catch (_) {
      return '';
    }
  }
  if (a && typeof a === 'object') {
    if (typeof a.href === 'string') {
      try {
        return new URL(a.href).hostname.toLowerCase();
      } catch (_) {
        // 落到下面的 hostname/host。
      }
    }
    return hostOfOptions(a);
  }
  return '';
}

function hostOfFetch(input) {
  try {
    if (typeof input === 'string' || input instanceof URL) {
      return new URL(String(input)).hostname.toLowerCase();
    }
    if (input && typeof input.url === 'string') {
      return new URL(input.url).hostname.toLowerCase();
    }
  } catch (_) {
    return '';
  }
  return '';
}

function fakeResponse(statusCode) {
  const res = Readable.from([]);
  res.statusCode = statusCode;
  res.statusMessage = statusCode === 500 ? 'Internal Server Error' : 'OK';
  res.headers = {};
  res.rawHeaders = [];
  return res;
}

/**
 * 假的 ClientRequest。三种 mode：
 * - timeout：永不触发 response，也不结束 —— 调用方自己的超时才是唯一的出口；
 * - status_500：end() 之后给一个 500 的响应；
 * - reset：下一个 tick 触发 error。
 */
function fakeRequest(mode, onResponse) {
  const req = new EventEmitter();
  // 真的挂着 socket 会占住事件循环；假的请求对象没有 socket，不占的话宿主会在
  // 拿到响应之前就悄悄退出（看起来像「没注入」）。destroy / abort / timeout
  // 触发时放手 —— 那三种都是宿主自己决定不等了。
  const keep = mode === 'timeout' ? setInterval(() => {}, 1 << 30) : null;
  const release = () => {
    if (keep) clearInterval(keep);
  };
  const noop = () => req;
  req.setHeader = noop;
  req.removeHeader = noop;
  req.flushHeaders = noop;
  req.setNoDelay = noop;
  req.setSocketKeepAlive = noop;
  req.getHeader = () => undefined;
  req.hasHeader = () => false;
  req.write = () => true;
  req.destroy = () => { release(); return req; };
  req.abort = () => { release(); return req; };
  req.setTimeout = (ms, fn) => {
    if (typeof fn === 'function') req.once('timeout', fn);
    setTimeout(() => { release(); req.emit('timeout'); }, ms);
    return req;
  };
  let ended = false;
  req.end = (...rest) => {
    if (ended) return req;
    ended = true;
    const cb = rest.length && typeof rest[rest.length - 1] === 'function'
      ? rest[rest.length - 1] : null;
    if (cb) process.nextTick(cb);
    if (mode === 'status_500') {
      process.nextTick(() => req.emit('response', fakeResponse(500)));
    }
    return req;
  };
  if (typeof onResponse === 'function') req.once('response', onResponse);
  if (mode === 'reset') {
    process.nextTick(() => req.emit('error', faultError('ECONNRESET', 'attest 注入：http reset')));
  }
  return req;
}

function installHttp() {
  if (!FAULTS.some((f) => f.spec.kind === 'http')) return;
  INSTALLED.add('http:timeout');
  INSTALLED.add('http:status_500');
  INSTALLED.add('http:reset');

  for (const mod of [http, https]) {
    for (const name of ['request', 'get']) {
      const orig = mod[name];
      if (typeof orig !== 'function') continue;
      mod[name] = wrap(orig, function (args) {
        const host = hostOf(args);
        if (!host) return PASS;
        const f = pick('http', HTTP_MODES, (s) => s.target === host);
        if (!f) return PASS;
        logInjected(f);
        const last = args[args.length - 1];
        const req = fakeRequest(f.spec.mode, typeof last === 'function' ? last : null);
        if (name === 'get') req.end();
        return req;
      });
    }
  }

  if (!ORIG.fetch) return;
  globalThis.fetch = wrap(ORIG.fetch, function (args) {
    const host = hostOfFetch(args[0]);
    if (!host) return PASS;
    const f = pick('http', HTTP_MODES, (s) => s.target === host);
    if (!f) return PASS;
    logInjected(f);
    if (f.spec.mode === 'status_500') {
      return Promise.resolve(new Response('attest injected fault', { status: 500 }));
    }
    if (f.spec.mode === 'reset') {
      const e = new TypeError('fetch failed');
      e.cause = faultError('ECONNRESET', 'attest 注入：http reset');
      return Promise.reject(e);
    }
    // timeout：不响应也不结束。占住事件循环（像真的挂着 socket），只有调用方
    // 自己给了 signal 才按 signal 拒绝 —— 否则连超时都观察不到，进程会悄悄退出。
    return new Promise((_, reject) => {
      const keep = setInterval(() => {}, 1 << 30);
      const sig = args[1] && args[1].signal;
      if (!sig) return;
      const fail = () => {
        clearInterval(keep);
        reject(sig.reason || new Error('The operation was aborted'));
      };
      if (sig.aborted) fail();
      else sig.addEventListener('abort', fail, { once: true });
    });
  });
}

// ------------------------------------------------------------------ db

function portOfConnect(a) {
  // net.connect(port, host) 走的是 socket.connect([options, cb]) —— 第一个参数是数组。
  if (Array.isArray(a)) return portOfConnect(a[0]);
  if (typeof a === 'number') return String(a);
  if (a && typeof a === 'object' && a.port !== undefined && a.port !== null) {
    return String(a.port);
  }
  return '';
}

function installQueryFailed(f) {
  let pg;
  try {
    // 从目标仓库解析驱动 —— 补丁自己在 skill 目录里，require('pg') 永远找不到。
    pg = createRequire(path.join(process.cwd(), '__attest_probe__.js'))('pg');
  } catch (e) {
    LOGGED_UNSUPPORTED.add(f.spec.id);
    logEvent({
      event: 'unsupported',
      fault_id: f.spec.id,
      reason: '目标仓库找不到驱动 pg（' + (e && e.code ? e.code : msg(e)) + '），db query_failed 拦不到',
    });
    return;
  }
  let patched = 0;
  for (const name of ['Client', 'Pool']) {
    const proto = pg && pg[name] && pg[name].prototype;
    if (!proto || typeof proto.query !== 'function') continue;
    const orig = proto.query;
    proto.query = wrap(orig, function (args) {
      const cp = this.connectionParameters || this.options || {};
      if (cp.port === undefined || String(cp.port) !== f.spec.target) return PASS;
      if (!shouldInject(f)) return PASS;
      logInjected(f);
      const err = faultError('EATTEST', 'attest 注入：query_failed');
      const cb = typeof args[args.length - 1] === 'function' ? args[args.length - 1] : null;
      if (cb) {
        process.nextTick(cb, err);
        return undefined;
      }
      return Promise.reject(err);
    });
    patched += 1;
  }
  if (patched === 0) {
    LOGGED_UNSUPPORTED.add(f.spec.id);
    logEvent({
      event: 'unsupported',
      fault_id: f.spec.id,
      reason: 'pg 里没有可拦的 Client/Pool query，db query_failed 拦不到',
    });
    return;
  }
  INSTALLED.add('db:query_failed');
}

function installDb() {
  if (FAULTS.some((f) => f.spec.kind === 'db' && f.spec.mode === 'connect_refused')) {
    INSTALLED.add('db:connect_refused');
    net.Socket.prototype.connect = wrap(ORIG.socketConnect, function (args) {
      const port = portOfConnect(args[0]);
      if (!port) return PASS;
      const f = pick('db', ['connect_refused'], (s) => s.target === port);
      if (!f) return PASS;
      logInjected(f);
      const err = faultError('ECONNREFUSED', 'attest 注入：connect ECONNREFUSED ' + port);
      // 不真连。像真的连接被拒一样在下一个 tick 触发 error：宿主没挂 error
      // 监听就会崩 —— 那正是这个故障该有的样子，吞掉它等于静默失效。
      process.nextTick(() => this.emit('error', err));
      return this;
    });
  }
  for (const f of FAULTS) {
    if (f.spec.kind === 'db' && f.spec.mode === 'query_failed') installQueryFailed(f);
  }
}

// ------------------------------------------------------------------ file

function pathOf(p) {
  if (typeof p === 'string') return p;
  if (Buffer.isBuffer(p)) return p.toString('utf8');
  if (p instanceof URL) {
    try {
      return fileURLToPath(p);
    } catch (_) {
      return '';
    }
  }
  return '';
}

function pathHit(p, target) {
  if (LOGGING) return false;
  const s = pathOf(p);
  return s !== '' && s.startsWith(target);
}

function installFile() {
  if (!FAULTS.some((f) => f.spec.kind === 'file')) return;
  INSTALLED.add('file:write_failed');
  const modes = ['write_failed'];

  for (const name of ['writeFileSync', 'appendFileSync']) {
    const orig = ORIG[name];
    fs[name] = wrap(orig, function (args) {
      const f = pick('file', modes, (s) => pathHit(args[0], s.target));
      if (!f) return PASS;
      logInjected(f);
      throw faultError('EIO', 'attest 注入：write_failed ' + pathOf(args[0]));
    });
  }

  for (const name of ['writeFile', 'appendFile']) {
    const orig = ORIG[name];
    fs[name] = wrap(orig, function (args) {
      const f = pick('file', modes, (s) => pathHit(args[0], s.target));
      if (!f) return PASS;
      logInjected(f);
      const err = faultError('EIO', 'attest 注入：write_failed ' + pathOf(args[0]));
      const cb = typeof args[args.length - 1] === 'function' ? args[args.length - 1] : null;
      if (cb) process.nextTick(cb, err);
      return undefined;
    });
  }

  const prom = fs.promises;
  if (prom) {
    for (const name of ['writeFile', 'appendFile']) {
      const orig = prom[name];
      if (typeof orig !== 'function') continue;
      prom[name] = wrap(orig, function (args) {
        const f = pick('file', modes, (s) => pathHit(args[0], s.target));
        if (!f) return PASS;
        logInjected(f);
        return Promise.reject(faultError('EIO', 'attest 注入：write_failed ' + pathOf(args[0])));
      });
    }
  }

  fs.createWriteStream = wrap(ORIG.createWriteStream, function (args) {
    const f = pick('file', modes, (s) => pathHit(args[0], s.target));
    if (!f) return PASS;
    logInjected(f);
    const err = faultError('EIO', 'attest 注入：write_failed ' + pathOf(args[0]));
    const ws = new Writable({ write(chunk, enc, cb) { cb(err); } });
    process.nextTick(() => ws.destroy(err));
    return ws;
  });
}

// ------------------------------------------------------------------ 入口

(function main() {
  try {
    // 断言入口先挂上：规格解析失败时宿主仍要能调用它，不能因为补丁早退就
    // 把 TypeError 冒给宿主。它不拦任何东西。
    globalThis.__attest_assert_fault = function (id) {
      try {
        logEvent({
          event: 'asserted',
          fault_id: String(id === undefined || id === null ? '' : id),
          by: callerOf(),
        });
      } catch (_) {
        // 断言入口也不能把异常冒给宿主。
      }
    };

    LOG_PATH = process.env[ENV_LOG] || '';
    const raw = process.env[ENV_SPEC];
    if (!raw) return; // 基线跑：没有规格 ⇒ 什么都不拦，也不用记日志
    if (!LOG_PATH) {
      // 没有日志路径就无从记录观测，注入了也只会被判成「没故障」—— 不拦。
      process.stderr.write('attest: ATTEST_FAULT_LOG 未设置，故障补丁不注入\n');
      return;
    }

    const faults = loadSpec(raw);
    if (!faults) return;
    FAULTS = faults;

    installHttp();
    installDb();
    installFile();

    for (const f of FAULTS) {
      const key = f.spec.kind + ':' + f.spec.mode;
      if (INSTALLED.has(key) || LOGGED_UNSUPPORTED.has(f.spec.id)) continue;
      logEvent({
        event: 'unsupported',
        fault_id: f.spec.id,
        reason: '补丁不认识 ' + key,
      });
    }
  } catch (e) {
    logEvent({ event: 'error', fault_id: '', message: '补丁加载异常：' + msg(e) });
  }
})();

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

/** 唯一的对外通道：观测中断必须看得见（写 stderr 失败也不能冒给宿主）。 */
function warn(text) {
  try {
    process.stderr.write('attest: ' + text + '\n');
  } catch (_) {
    // stderr 也写不了 —— 到这一步已经没什么能做的了。
  }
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
  } catch (e) {
    // 日志写不进去 ⇒ 故障照常注入却什么都没被观测到（包括本该解释原因的那条
    // error 事件）。静默吞掉等于把观测中断藏起来，必须留痕。
    warn('观测日志写不进去（' + LOG_PATH + '）：' + msg(e));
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
      spec: { id: r.id, kind: r.kind, mode: r.mode, target: r.target, after: after,
              // file 故障的第二道比对用（见 pathHit）；解析不了就退回 target 本身，
              // 与 Python 补丁 `_realpath` 的回退同一条规则。
              real: realOf(r.target) || r.target },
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
 * 宿主自己给的 abort signal：`http.request(url, options)` 的 options、
 * `http.request(options)` 的 options、`fetch(url, init)` 的 init、
 * `fetch(request)` 的 Request（init 优先 —— 与 fetch 规范一致）。
 */
function signalOf(args) {
  const init = args[1];
  if (init && typeof init === 'object' && init.signal) return init.signal;
  const first = args[0];
  if (first && typeof first === 'object' && first.signal) return first.signal;
  return null;
}

/** 宿主 abort 时的 error —— 与真实 Node 的 http 客户端一致（ABORT_ERR / AbortError）。 */
function abortError(sig) {
  const e = new Error('The operation was aborted');
  e.name = 'AbortError';
  e.code = 'ABORT_ERR';
  if (sig && sig.reason !== undefined) e.cause = sig.reason;
  return e;
}

/**
 * 假的 ClientRequest。三种 mode：
 * - timeout：永不触发 response，也不结束 —— 调用方自己的超时/abort 是唯一的出口；
 * - status_500：end() 之后给一个 500 的响应；
 * - reset：下一个 tick 触发 error。
 *
 * 宿主的 `options.signal` 一律尊重（已 abort 或触发 'abort' 事件）：忽略它等于
 * 让 timeout 故障把宿主永久挂住，车道就测不到宿主的超时处理了。
 *
 * **结论只给一次**：响应 / error / 宿主 destroy() / abort() / timeout 触发都算
 * 「已结论」，此后 `fail` 是 no-op 且 abort 监听被摘掉。真实 Node 在请求完成或
 * 销毁时会移除 abort 监听 —— 不摘的话，`status_500` 交付响应之后 N 毫秒 signal
 * 才 abort 就会在一个**已经完成的请求**上补发一个 AbortError：宿主没有 error
 * 监听时 EventEmitter 直接抛 ⇒ 未捕获异常 ⇒ 宿主崩；有监听时也会看到一次假错误。
 * 那会把「宿主正确处理了 500」误报成「宿主出错」。
 */
function fakeRequest(mode, args, onResponse) {
  const req = new EventEmitter();
  const sig = signalOf(args);
  // 真的挂着 socket 会占住事件循环；假的请求对象没有 socket，不占的话宿主会在
  // 拿到响应之前就悄悄退出（看起来像「没注入」）。
  const keep = mode === 'timeout' ? setInterval(() => {}, 1 << 30) : null;
  let timer = null;
  let settled = false;
  let onAbort = null;
  const release = () => {
    if (keep) clearInterval(keep);
    if (timer) {
      clearTimeout(timer);
      timer = null;
    }
  };
  /** 标记「已结论」并摘掉 abort 监听；已经结论过则返回 false。 */
  const settle = () => {
    if (settled) return false;
    settled = true;
    release();
    if (sig && onAbort) {
      sig.removeEventListener('abort', onAbort);
      onAbort = null;
    }
    return true;
  };
  const fail = (err) => {
    if (!settle()) return;
    req.emit('error', err);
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
  req.destroy = () => { settle(); return req; };
  req.abort = () => { settle(); return req; };
  req.setTimeout = (ms, fn) => {
    if (typeof fn === 'function') req.once('timeout', fn);
    if (timer) clearTimeout(timer);
    // 真实 Node 在响应完成后会清掉 socket 超时 —— 存下句柄，给出结论时清掉，
    // 否则请求早就完了还会在 ms 之后冒一个 timeout 事件、并且把进程吊住。
    timer = setTimeout(() => {
      timer = null;
      if (!settle()) return;
      req.emit('timeout');
    }, ms);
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
      process.nextTick(() => {
        if (!settle()) return;
        req.emit('response', fakeResponse(500));
      });
    }
    return req;
  };
  if (typeof onResponse === 'function') req.once('response', onResponse);
  if (mode === 'reset') {
    process.nextTick(() => fail(faultError('ECONNRESET', 'attest 注入：http reset')));
  }
  if (sig) {
    onAbort = () => fail(abortError(sig));
    if (sig.aborted) process.nextTick(onAbort);
    else sig.addEventListener('abort', onAbort, { once: true });
  }
  return req;
}

function installHttp() {
  const httpFaults = FAULTS.filter((f) => f.spec.kind === 'http');
  if (httpFaults.length === 0) return;

  let patched = 0;
  for (const mod of [http, https]) {
    for (const name of ['request', 'get']) {
      const orig = mod[name];
      if (typeof orig !== 'function') continue;
      mod[name] = wrap(orig, function (args) {
        const host = hostOf(args);
        if (!host) return PASS;
        const f = pick('http', HTTP_MODES, (s) => s.target === host);
        if (!f) return PASS;
        const last = args[args.length - 1];
        const req = fakeRequest(f.spec.mode, args, typeof last === 'function' ? last : null);
        // 构造成功之后才记 injected —— 构造抛错时宿主根本遇不到故障，不能声称注入过。
        logInjected(f);
        if (name === 'get') req.end();
        return req;
      });
      patched += 1;
    }
  }
  if (patched === 0) {
    for (const f of httpFaults) {
      LOGGED_UNSUPPORTED.add(f.spec.id);
      logEvent({
        event: 'unsupported',
        fault_id: f.spec.id,
        reason: 'http.request / https.request 都不可用，http 故障拦不到',
      });
    }
    return;
  }
  // 键在拦截器真正装上之后才加 —— 否则收尾循环会把「没装上」当成「装上了」。
  for (const mode of HTTP_MODES) INSTALLED.add('http:' + mode);

  if (!ORIG.fetch) {
    // http.request / https.request 已经装上 ⇒ 这个故障**有**可用注入路径，不记
    // unsupported：同一个 id 同时进 injected 与 unsupported，会让将来任何把
    // unsupported 当「故障没生效」的判据误判一次真注入。fetch 那条路拦不到时，
    // 故障以「有规格但没注入」的阻塞项浮现，不会假绿。
    return;
  }
  globalThis.fetch = wrap(ORIG.fetch, function (args) {
    const host = hostOfFetch(args[0]);
    if (!host) return PASS;
    const f = pick('http', HTTP_MODES, (s) => s.target === host);
    if (!f) return PASS;
    const sig = signalOf(args);
    let out;
    if (f.spec.mode === 'status_500') {
      out = Promise.resolve(new Response('attest injected fault', { status: 500 }));
    } else if (f.spec.mode === 'reset') {
      const e = new TypeError('fetch failed');
      e.cause = faultError('ECONNRESET', 'attest 注入：http reset');
      out = Promise.reject(e);
    } else {
      // timeout：不响应也不结束。占住事件循环（像真的挂着 socket），宿主自己给的
      // signal 是唯一出口 —— 忽略它等于把宿主永久挂住，车道测不到超时处理。
      out = new Promise((_, reject) => {
        const keep = setInterval(() => {}, 1 << 30);
        if (!sig) return;
        const fail = () => {
          clearInterval(keep);
          reject(sig.reason || new Error('The operation was aborted'));
        };
        if (sig.aborted) fail();
        else sig.addEventListener('abort', fail, { once: true });
      });
    }
    logInjected(f);
    return out;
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
      const err = faultError('EATTEST', 'attest 注入：query_failed');
      logInjected(f);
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
      const err = faultError('ECONNREFUSED', 'attest 注入：connect ECONNREFUSED ' + port);
      logInjected(f);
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

function realOf(p) {
  // `realpathSync` 对不存在的路径抛 ENOENT —— 而要写的文件**本来就还不存在**。
  // 逐级回退到存在的最长前缀，再把剩下的拼回去（`os.path.realpath` 天然就是这个
  // 行为，Node 这边得自己走一遍）。
  let head = p;
  const rest = [];
  for (let i = 0; i < 32; i++) {
    try {
      const real = fs.realpathSync(head);
      return rest.length ? path.join(real, ...rest.slice().reverse()) : real;
    } catch (_) {
      const parent = path.dirname(head);
      if (!parent || parent === head) return '';
      rest.push(path.basename(head));
      head = parent;
    }
  }
  return '';
}

function pathHit(p, spec) {
  if (LOGGING) return false;
  const s = pathOf(p);
  if (s === '') return false;
  if (underRoot(s, spec.target)) return true;
  // 第二道比对走 realpath（与 Python 补丁同规则）：macOS 上 `/var` → `/private/var`，
  // 宿主给的路径与 target 可能差一层；不补这一道的话这条 file 故障会**静默不注入**。
  // 仍是路径边界比对，不误伤别处的写。
  if (!spec.real) return false;
  const rs = realOf(s);
  return rs !== '' && underRoot(rs, spec.real);
}

/**
 * `s` 在 `root` 之下吗（**含 root 本身**）—— 按**路径边界**判，不是裸前缀。
 *
 * 为什么不用 `s.startsWith(root)`：裸前缀会把 `/var/lib/application/x`
 * 判成在 `/var/lib/app` 之下（`'/var/lib/application/x'.startsWith('/var/lib/app')`
 * 为真）⇒ 故障打在了**别的目录**上。路径边界的口径是：要么完全相等，
 * 要么落在 `root + '/'` 之下。
 *
 * `root` 带不带尾斜杠都认（计划里两种写法都有：`/var/lib/app/state` 与
 * `/var/lib/app/state/`）—— 尾斜杠只影响「等于」那一种情况。
 */
function underRoot(s, root) {
  if (!s || !root) return false;
  if (s === root) return true;
  const r = root.endsWith('/') ? root : root + '/';
  return s.startsWith(r);
}

function installFile() {
  if (!FAULTS.some((f) => f.spec.kind === 'file')) return;
  INSTALLED.add('file:write_failed');
  const modes = ['write_failed'];

  for (const name of ['writeFileSync', 'appendFileSync']) {
    const orig = ORIG[name];
    fs[name] = wrap(orig, function (args) {
      const f = pick('file', modes, (s) => pathHit(args[0], s));
      if (!f) return PASS;
      const err = faultError('EIO', 'attest 注入：write_failed ' + pathOf(args[0]));
      logInjected(f);
      throw err;
    });
  }

  for (const name of ['writeFile', 'appendFile']) {
    const orig = ORIG[name];
    fs[name] = wrap(orig, function (args) {
      const f = pick('file', modes, (s) => pathHit(args[0], s));
      if (!f) return PASS;
      const err = faultError('EIO', 'attest 注入：write_failed ' + pathOf(args[0]));
      logInjected(f);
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
        const f = pick('file', modes, (s) => pathHit(args[0], s));
        if (!f) return PASS;
        const err = faultError('EIO', 'attest 注入：write_failed ' + pathOf(args[0]));
        logInjected(f);
        return Promise.reject(err);
      });
    }
  }

  fs.createWriteStream = wrap(ORIG.createWriteStream, function (args) {
    const f = pick('file', modes, (s) => pathHit(args[0], s));
    if (!f) return PASS;
    const err = faultError('EIO', 'attest 注入：write_failed ' + pathOf(args[0]));
    const ws = new Writable({ write(chunk, enc, cb) { cb(err); } });
    logInjected(f);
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
      warn('ATTEST_FAULT_LOG 未设置，故障补丁不注入');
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

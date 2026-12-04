// 黄金样例：带**可注入故障点**的最小下单模块。
//
// 两个依赖都是真实调用 —— 故障车道靠进程内拦截注入故障（不改这里的代码）：
//   · 记账服务：HTTP（`http.request` 打 127.0.0.1）⇒ 故障点 F1
//   · 订单库  ：TCP 连接（`net.connect` 打 15432）  ⇒ 故障点 F2
//
// 两个错误处理块都带可观测性调用（logger.warn / logger.error），
// 且都被测试触达 —— 这样两条静态判据在这个样例上都是「无发现」，
// 自检的 strip-observability 才能演示「从无发现翻成有发现」。
import http from 'node:http';
import net from 'node:net';

/** 记账服务不可达时的默认额度。 */
export const DEFAULT_QUOTA = 0;

const logger = {
  warn(msg: string): void {
    process.stderr.write(`warn ${msg}\n`);
  },
  error(msg: string): void {
    process.stderr.write(`error ${msg}\n`);
  },
};

type Deps = { billingPort: number; dbPort: number; dbHost?: string; timeoutMs?: number };
type Result = { ok: boolean; quota: number; saved: boolean; degraded: string[] };

function getStatus(host: string, port: number, path: string,
                   timeoutMs: number): Promise<number> {
  return new Promise((resolve, reject) => {
    const req = http.request({ host, port, path, method: 'GET' }, (res) => {
      res.resume();
      res.on('end', () => resolve(res.statusCode ?? 0));
    });
    req.setTimeout(timeoutMs, () => req.destroy(new Error('billing timeout')));
    req.on('error', reject);
    req.end();
  });
}

async function reserveQuota(orderId: string, deps: Deps): Promise<number> {
  try {
    const status = await getStatus('127.0.0.1', deps.billingPort,
                                   `/quota/${orderId}`, deps.timeoutMs ?? 300);
    return status === 200 ? 50 : DEFAULT_QUOTA;
  } catch (err) {
    logger.warn(`reserveQuota 降级为默认额度：${(err as Error).message}`);
    return DEFAULT_QUOTA;
  }
}

function connectDb(port: number, host: string, timeoutMs: number): Promise<void> {
  return new Promise((resolve, reject) => {
    const sock = net.connect({ port, host });
    sock.setTimeout(timeoutMs, () => sock.destroy(new Error('db timeout')));
    sock.on('connect', () => {
      sock.end();
      resolve();
    });
    sock.on('error', reject);
  });
}

async function saveOrder(orderId: string, deps: Deps): Promise<boolean> {
  try {
    await connectDb(deps.dbPort, deps.dbHost ?? '127.0.0.1',
                    deps.timeoutMs ?? 300);
    return true;
  } catch (err) {
    logger.error(`saveOrder 未落库（${orderId}）：${(err as Error).message}`);
    return false;
  }
}

/** 下单：两个依赖任一挂掉都降级，绝不抛错、绝不留半成品。 */
export async function placeOrder(orderId: string, deps: Deps): Promise<Result> {
  const quota = await reserveQuota(orderId, deps);
  const saved = await saveOrder(orderId, deps);
  const degraded: string[] = [];
  if (quota === DEFAULT_QUOTA) degraded.push('billing');
  if (!saved) degraded.push('db');
  return { ok: true, quota, saved, degraded };
}

// 黄金样例的测试：两种状态（依赖正常 / 依赖故障）下都绿。
//
// 故障车道一次只注入一个故障点，所以断言必须按「哪个依赖降级了」分开写 ——
// 注入后仍绿才算「依赖故障可容忍」，而把降级行为验证过的那一步要调断言入口
// （globalThis.__attest_assert_fault），观测日志里才会留下 asserted 事件。
import assert from 'node:assert';
import http from 'node:http';
import test from 'node:test';

import { DEFAULT_QUOTA, placeOrder } from './orders.ts';

/** 订单库端口：故障点 F2 的 target（必须与 plan.md 里写的一致）。
 *
 * 这个端口上**有没有服务在听都无所谓** —— 断言只钉「降级了就必须不落库」，
 * 不钉「没人听」。要一条确定会失败的数据库连接时用 `dbHost: 'db.invalid'`
 * （RFC 2606 保留域名，永远解析不出来），这样基线与覆盖率都不依赖本机端口状态。
 */
const DB_PORT = 15432;

type Billing = { port: number; close: () => void };

function startBilling(): Promise<Billing> {
  return new Promise((resolve) => {
    const server = http.createServer((_req, res) => {
      res.writeHead(200);
      res.end('ok');
    });
    server.listen(0, '127.0.0.1', () => resolve({
      port: (server.address() as { port: number }).port,
      close: () => server.close(),
    }));
  });
}

/** 断言入口：把「这条故障行为被验证过」记进观测日志（基线跑时是 no-op）。 */
function assertFaults(degraded: string[]): void {
  for (const dep of degraded) {
    const hook = (globalThis as { __attest_assert_fault?: (id: string) => void })
      .__attest_assert_fault;
    if (typeof hook === 'function') hook(dep === 'billing' ? 'F1' : 'F2');
  }
}

test('下单：依赖正常时落库，依赖故障时降级且不留半成品', async () => {
  const billing = await startBilling();
  try {
    const res = await placeOrder('A1', { billingPort: billing.port, dbPort: DB_PORT });
    assert.ok(res.ok, '任何依赖状态下都不许抛错');
    assertFaults(res.degraded);
    if (res.degraded.includes('billing')) {
      assert.strictEqual(res.quota, DEFAULT_QUOTA, '记账服务挂掉 ⇒ 走默认额度');
    } else {
      assert.strictEqual(res.quota, 50, '记账服务正常 ⇒ 拿到额度');
    }
    if (res.degraded.includes('db')) {
      assert.strictEqual(res.saved, false, '订单库连不上 ⇒ 不落库');
    } else {
      assert.strictEqual(res.saved, true, '订单库正常 ⇒ 落库');
    }
  } finally {
    billing.close();
  }
});

test('下单：记账服务不可达时降级为默认额度', async () => {
  const res = await placeOrder('A2', { billingPort: 1, dbPort: DB_PORT });
  assert.ok(res.degraded.includes('billing'), '记账服务不可达必须被认出来');
  assert.strictEqual(res.quota, DEFAULT_QUOTA);
  assertFaults(res.degraded);
});

test('下单：订单库连不上时降级且不落库', async () => {
  // db.invalid 永远解析不出来 ⇒ 这条用例**确定**会走 saveOrder 的错误处理块，
  // 不管本机 15432 上有没有服务在听。
  const res = await placeOrder('A3', { billingPort: 1, dbPort: DB_PORT,
                                       dbHost: 'db.invalid' });
  assert.ok(res.degraded.includes('db'), '订单库连不上必须被认出来');
  assert.strictEqual(res.saved, false, '连不上 ⇒ 不落库');
  assertFaults(res.degraded);
});

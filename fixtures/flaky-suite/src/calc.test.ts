import { test } from "node:test";
import assert from "node:assert";
import { add } from "./calc.ts";

// 故意 flaky：第一次运行绿，之后每次红。
//
// 状态存在**测试文件旁边**的标记文件里（不是 /tmp 的绝对路径）——
// fixture 会被复制到临时目录再跑，标记文件要跟着复制走，flaky 才是真的。
import { readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const marker = join(dirname(fileURLToPath(import.meta.url)), ".flaky-marker");
let ran = 0;
try { ran = Number(readFileSync(marker, "utf8")) || 0; } catch { ran = 0; }
writeFileSync(marker, String(ran + 1));

test("add works", () => {
  assert.equal(add(1, 2), ran === 0 ? 3 : 99);
});

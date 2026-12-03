// 线路打分：验证「每次成功成本」确实能把贵的排在后面。

import { test } from "node:test";
import assert from "node:assert/strict";

import { DEFAULT_ASSUMED_RATE, expectedCost, explainRanking, rankRoutes } from "../src/route-score.mjs";

// 真实数据（1024SMS apple/usa，2026-12 抓的）
const APPLE_USA = [
  { id: "virtual28", stock: 90311, rate: 0, price: 0.38 },
  { id: "virtual51", stock: 46832, rate: 47.47, price: 0.2 },
  { id: "virtual58", stock: 0, rate: null, price: 0.4 },
  { id: "virtual63", stock: 360, rate: 48.56, price: 0.22 },
  { id: "virtual8", stock: 34948, rate: 47.6, price: 0.2 },
  { id: "route-h", stock: 948363, rate: 32.12, price: 0.2 },
];

test("每次成功成本 = 单价 / 成功率", () => {
  const { cost } = expectedCost({ price: 0.2, rate: 50 });
  assert.equal(cost, 0.4);
});

test("成功率越高成本越低", () => {
  const low = expectedCost({ price: 0.2, rate: 20 }).cost;
  const high = expectedCost({ price: 0.2, rate: 80 }).cost;
  assert.ok(high < low);
});

test("成功率缺失时用假设值并标记", () => {
  const result = expectedCost({ price: 0.3, rate: null });
  assert.equal(result.estimated, true);
  assert.equal(result.cost, Number((0.3 / DEFAULT_ASSUMED_RATE).toFixed(4)));
});

test("成功率 0 也当缺失（不是真的 0%）", () => {
  const result = expectedCost({ price: 0.2, rate: 0 });
  assert.equal(result.estimated, true, "rate=0 更像样本不足，不该直接排除");
  assert.ok(Number.isFinite(result.cost));
});

test("价格缺失返回 Infinity", () => {
  assert.equal(expectedCost({ price: 0, rate: 50 }).cost, Infinity);
});

test("库存大的不一定最优 —— 真实数据验证", () => {
  const ranked = rankRoutes(APPLE_USA);
  const routeH = ranked.find((row) => row.id === "route-h");
  const virtual8 = ranked.find((row) => row.id === "virtual8");

  assert.ok(routeH.stock > virtual8.stock, "route-h 库存确实更大");
  assert.ok(routeH.expectedCost > virtual8.expectedCost, "但每次成功更贵");
  assert.ok(ranked.indexOf(virtual8) < ranked.indexOf(routeH), "排序应该让 virtual8 在前");
});

test("推荐第一名是最便宜的那条", () => {
  const ranked = rankRoutes(APPLE_USA);
  assert.equal(ranked[0].id, "virtual8"); // 0.20/0.476 = 0.4202，比 virtual51 的 0.4213 略低
  assert.equal(ranked[0].inStock, true);
});

test("无库存的排最后", () => {
  const ranked = rankRoutes(APPLE_USA);
  assert.equal(ranked[ranked.length - 1].id, "virtual58");
  assert.equal(ranked[ranked.length - 1].inStock, false);
});

test("无库存的仍然保留（不删）", () => {
  const ranked = rankRoutes(APPLE_USA);
  assert.equal(ranked.length, APPLE_USA.length);
});

test("minStock 可调", () => {
  const ranked = rankRoutes(APPLE_USA, { minStock: 50000 });
  const inStock = ranked.filter((row) => row.inStock).map((row) => row.id);
  assert.deepEqual(inStock.sort(), ["route-h", "virtual28"]);
});

test("rank 从 1 开始且连续", () => {
  const ranked = rankRoutes(APPLE_USA);
  assert.deepEqual(ranked.map((row) => row.rank), [1, 2, 3, 4, 5, 6]);
});

test("空输入不炸", () => {
  assert.deepEqual(rankRoutes([]), []);
  assert.deepEqual(rankRoutes(null), []);
});

test("explainRanking 给出一句话", () => {
  const text = explainRanking(rankRoutes(APPLE_USA));
  assert.ok(text.includes("推荐"));
  assert.ok(text.includes("每次成功约"));
});

test("explainRanking 全都没货时说清楚", () => {
  const text = explainRanking([{ id: "a", inStock: false, price: 1, effectiveRatePct: 10, expectedCost: 10 }]);
  assert.ok(text.includes("没货"));
});

test("explainRanking 空列表", () => {
  assert.equal(explainRanking([]), "没有可用线路。");
});

test("估算的成功率会在文案里标出来", () => {
  const rows = rankRoutes([{ id: "x", stock: 10, rate: null, price: 0.1 }]);
  assert.ok(explainRanking(rows).includes("估算"));
});

test("telegram 真实数据：便宜的胜过低成功率", () => {
  const rows = rankRoutes([
    { id: "virtual28", stock: 59570, rate: 13.51, price: 1.78 },
    { id: "virtual51", stock: 16857, rate: 27.45, price: 1.8 },
    { id: "route-h", stock: 115853, rate: 21.48, price: 1.0 },
  ]);
  assert.equal(rows[0].id, "route-h", "1.0/0.2148=4.66 比 1.78/0.1351=13.17 便宜得多");
});

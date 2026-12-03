// 线路打分：按「每次成功成本」排序，而不是按库存。
//
// 为什么不能只看库存：
//   apple/usa 的 route-h 库存 94 万、成功率 32%、单价 $0.20 → 每次成功 $0.62
//   apple/usa 的 virtual8 库存 3.5 万、成功率 47.6%、单价 $0.20 → 每次成功 $0.42
// 库存大的反而贵 47%。接码平台按次扣钱，失败也扣（多数平台不退），
// 所以真正该看的是「拿到一个能用的验证码要花多少钱」。
//
//   expectedCost = price / successRate
//
// 成功率缺失（null / 0）时不能当成 0% 直接排除 —— 那可能只是样本不足。
// 用一个保守的假设值（默认 30%）估算，并在结果里标 estimated，面板上能区分。

export const DEFAULT_ASSUMED_RATE = 0.3;

/**
 * 单条线路的「每次成功成本」。
 *
 * @param {{price?:number, rate?:number|null, stock?:number}} route
 * @param {{assumedRate?:number}} options
 */
export function expectedCost(route, { assumedRate = DEFAULT_ASSUMED_RATE } = {}) {
  const price = Number(route?.price ?? 0);
  if (!Number.isFinite(price) || price <= 0) return { cost: Infinity, rate: 0, estimated: false };

  const rawRate = route?.rate;
  const ratePct = rawRate === null || rawRate === undefined ? null : Number(rawRate);
  const hasRate = Number.isFinite(ratePct) && ratePct > 0;

  const rate = hasRate ? Math.min(1, ratePct / 100) : Math.max(0.01, Math.min(1, assumedRate));
  return { cost: Number((price / rate).toFixed(4)), rate, estimated: !hasRate };
}

/**
 * 排序：可用（有库存）→ 每次成功成本从低到高。
 *
 * 无库存的排在最后，但仍然保留 —— 面板要能看到「现在没货」而不是整条消失。
 */
export function rankRoutes(routes, { assumedRate = DEFAULT_ASSUMED_RATE, minStock = 1 } = {}) {
  const rows = (Array.isArray(routes) ? routes : []).map((route) => {
    const scored = expectedCost(route, { assumedRate });
    const stock = Number(route?.stock ?? 0) || 0;
    return {
      id: String(route?.id ?? route?.route ?? ""),
      stock,
      price: Number(route?.price ?? 0) || 0,
      ratePct: route?.rate === null || route?.rate === undefined ? null : Number(route.rate),
      effectiveRatePct: Number((scored.rate * 100).toFixed(2)),
      estimatedRate: scored.estimated,
      expectedCost: Number.isFinite(scored.cost) ? scored.cost : null,
      inStock: stock >= minStock,
      raw: route,
    };
  });

  rows.sort((a, b) => {
    if (a.inStock !== b.inStock) return a.inStock ? -1 : 1;
    const ca = a.expectedCost ?? Number.POSITIVE_INFINITY;
    const cb = b.expectedCost ?? Number.POSITIVE_INFINITY;
    if (ca !== cb) return ca - cb;
    return b.stock - a.stock;
  });

  return rows.map((row, index) => ({ ...row, rank: index + 1 }));
}

/** 给面板的一句话结论。 */
export function explainRanking(rows) {
  if (!rows?.length) return "没有可用线路。";
  const best = rows.find((row) => row.inStock);
  if (!best) return `全部 ${rows.length} 条线路都没货。`;
  const estimated = best.estimatedRate ? "（成功率是估算的）" : "";
  return `推荐 ${best.id}：单价 $${best.price}，成功率 ${best.effectiveRatePct}%${estimated}，每次成功约 $${best.expectedCost}。`;
}

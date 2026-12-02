// 延迟直方图 + Prometheus 文本渲染。
//
// 抽出来的原因和 concurrency.mjs 一样：之前测试复制了一份逻辑，
// 测的是副本，真代码改坏了测试还是绿的。

/** bucket 覆盖 5ms ~ 60s；网关真实分布主要在 200ms ~ 30s。 */
export const LATENCY_BUCKETS_MS = [5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10_000, 30_000, 60_000];

export function makeHistogram() {
  return { counts: new Array(LATENCY_BUCKETS_MS.length).fill(0), sum: 0, count: 0, overflow: 0 };
}

export function observe(histogram, ms) {
  histogram.sum += ms;
  histogram.count += 1;
  for (let index = 0; index < LATENCY_BUCKETS_MS.length; index++) {
    if (ms <= LATENCY_BUCKETS_MS[index]) {
      histogram.counts[index] += 1;
      return;
    }
  }
  histogram.overflow += 1;
}

/** Prometheus label 转义：反斜杠和双引号。 */
export function escapeLabel(value) {
  return String(value).replace(/\\/g, "\\\\").replace(/"/g, '\\"');
}

/**
 * 渲染成 Prometheus 文本格式。
 *
 * bucket 必须累积 —— le="10" 的含义是「所有 ≤10ms 的计数」，
 * 不是 10ms 那一档。写错不会报错，只是 histogram_quantile() 全错。
 */
export function renderHistogram(name, help, histogram, labels = "") {
  const rows = [`# HELP ${name} ${help}`, `# TYPE ${name} histogram`];
  const labelSuffix = labels ? `${labels},` : "";
  let cumulative = 0;
  for (let index = 0; index < LATENCY_BUCKETS_MS.length; index++) {
    cumulative += histogram.counts[index];
    rows.push(`${name}_bucket{${labelSuffix}le="${LATENCY_BUCKETS_MS[index]}"} ${cumulative}`);
  }
  rows.push(`${name}_bucket{${labelSuffix}le="+Inf"} ${histogram.count}`);
  rows.push(`${name}_sum{${labels}} ${(histogram.sum / 1000).toFixed(3)}`);
  rows.push(`${name}_count{${labels}} ${histogram.count}`);
  return rows;
}
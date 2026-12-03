// 每条线的熔断器。
//
// 借鉴 one-api / gpt-load 的「失败自动摘除」：
//   连续失败到阈值 → 打开（一段时间内直接快速失败，不再打上游）
//   冷却期满 → 半开（放一个探针过去）
//   探针成功 → 关闭；失败 → 继续打开
//
// 为什么需要：号池里的账号会同时失效（比如整条线的 upstream 改了协议）。
// 没有熔断时，每个请求都要等超时，网关并发被占满，最后全线 429 ——
// 一个线的故障会传染成全局故障。

export const STATE = { CLOSED: "closed", OPEN: "open", HALF_OPEN: "half-open" };

/**
 * @param {{ failureThreshold?: number, openMs?: number, now?: () => number }} options
 */
export function createBreaker({ failureThreshold = 5, openMs = 60_000, now = () => Date.now() } = {}) {
  const lines = new Map();

  const rowFor = (lineId) => {
    if (!lines.has(lineId)) {
      lines.set(lineId, {
        line: lineId,
        state: STATE.CLOSED,
        failures: 0,
        openedAt: 0,
        openedCount: 0,
        lastError: "",
        probeInFlight: false,
      });
    }
    return lines.get(lineId);
  };

  /** 能不能放这个请求过去。 */
  const allow = (lineId) => {
    const row = rowFor(lineId);
    if (row.state === STATE.CLOSED) return { allowed: true };
    if (row.state === STATE.OPEN) {
      if (now() - row.openedAt < openMs) {
        return { allowed: false, reason: "open", retryAfterMs: openMs - (now() - row.openedAt) };
      }
      // 冷却期满 → 半开，只放一个探针
      if (row.probeInFlight) return { allowed: false, reason: "probing", retryAfterMs: 1000 };
      row.state = STATE.HALF_OPEN;
      row.probeInFlight = true;
      return { allowed: true, probe: true };
    }
    // HALF_OPEN：正在探，别的请求先别来
    if (row.probeInFlight) return { allowed: false, reason: "probing", retryAfterMs: 1000 };
    row.probeInFlight = true;
    return { allowed: true, probe: true };
  };

  const success = (lineId) => {
    const row = rowFor(lineId);
    row.failures = 0;
    row.probeInFlight = false;
    row.state = STATE.CLOSED;
    row.lastError = "";
  };

  const failure = (lineId, error = "") => {
    const row = rowFor(lineId);
    row.failures += 1;
    row.lastError = String(error).slice(0, 200);
    row.probeInFlight = false;
    if (row.state === STATE.HALF_OPEN || row.failures >= failureThreshold) {
      row.state = STATE.OPEN;
      row.openedAt = now();
      row.openedCount += 1;
    }
  };

  const snapshot = () =>
    [...lines.values()].map((row) => ({
      line: row.line,
      state: row.state,
      failures: row.failures,
      lastError: row.lastError,
      openedCount: row.openedCount,
      retryAfterMs: row.state === STATE.OPEN ? Math.max(0, openMs - (now() - row.openedAt)) : 0,
    }));

  const reset = (lineId) => {
    if (lineId) lines.delete(lineId);
    else lines.clear();
  };

  return { allow, success, failure, snapshot, reset, rowFor };
}

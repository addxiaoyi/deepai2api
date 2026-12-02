// 并发限流（背压）。
//
// 抽出来有两个原因：
//   1. server.mjs 已经 4700 行，这类基础设施不该混在路由里
//   2. 之前测试是**复制**了一份限流逻辑来测 —— 那测的是副本，不是真代码

/**
 * 造一个限流器。
 *
 * 单条线有独立上限：一条线卡住不该拖死别的线。
 * 释放函数是幂等的：Node 的 res 会同时触发 close 和 finish，不能重复减。
 *
 * @param {{ maxConcurrent?: number, maxConcurrentPerLine?: number }} options
 */
export function createLimiter({ maxConcurrent = 64, maxConcurrentPerLine = 16 } = {}) {
  const state = { total: 0, byLine: new Map(), rejections: 0, peak: 0 };

  const inflightOf = (lineId) => state.byLine.get(lineId) ?? 0;

  /** 尝试占一个并发位。拿不到返回 null。 */
  const acquire = (lineId) => {
    if (state.total >= maxConcurrent) return null;
    if (lineId && inflightOf(lineId) >= maxConcurrentPerLine) return null;

    state.total += 1;
    state.peak = Math.max(state.peak, state.total);
    if (lineId) state.byLine.set(lineId, inflightOf(lineId) + 1);

    let released = false;
    return () => {
      if (released) return;
      released = true;
      state.total = Math.max(0, state.total - 1);
      if (lineId) state.byLine.set(lineId, Math.max(0, inflightOf(lineId) - 1));
    };
  };

  const reject = () => {
    state.rejections += 1;
  };

  return { state, acquire, reject, inflightOf };
}
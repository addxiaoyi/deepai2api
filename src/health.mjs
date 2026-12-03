// 失败分类 + 降级阶梯。
//
// 问题：原来 `recordAccount` 只要 `ok === false` 就把 `healthy` 设成 false。
// 一次 429、一次超时、一次上游 502，账号就被判死 —— 但它其实好好的。
//
// 这里把失败分成四类，按「证据强度」加权，连续累计到阈值才降级：
//
//   transient  429 / 超时 / 5xx / 网络抖动   weight 1
//   auth       401 / 403                     weight 3   ← 强信号，两次就能降级
//   client     400 / 422                     weight 0   ← 调用方写错了，不赖账号
//   config     404 / 405                     weight 0   ← 端点配错，不赖账号
//
// 阶梯（连续权重和）：
//   0-4    healthy      正常用
//   5-9    degraded     还能用，但排后面、冷却短
//   10-19  quarantined  从池里摘掉，等人工或自动恢复
//   20+    retired      判定真失效，自动下线
//
// 一次成功就把 strikes 清零 —— 账号能正常返回就说明它活着。

export const FAILURE_KIND = {
  TRANSIENT: "transient",
  AUTH: "auth",
  CLIENT: "client",
  CONFIG: "config",
  UNKNOWN: "unknown",
};

export const HEALTH_STATE = {
  HEALTHY: "healthy",
  DEGRADED: "degraded",
  // 刚被捞回来的号：能用，但有请求预算，达标才转正
  PROBATION: "probation",
  QUARANTINED: "quarantined",
  RETIRED: "retired",
};

export const DEFAULT_THRESHOLDS = {
  degradeAt: 5,
  quarantineAt: 10,
  retireAt: 20,
};

/** 各类失败的冷却（毫秒）。transient 短，auth 长。 */
export const COOLDOWN_MS = {
  transient: 60_000,
  auth: 10 * 60_000,
  unknown: 60_000,
  client: 0,
  config: 0,
};

const NETWORK_CODES = new Set([
  "ECONNRESET",
  "ECONNREFUSED",
  "ETIMEDOUT",
  "ENOTFOUND",
  "EAI_AGAIN",
  "EPIPE",
  "UND_ERR_CONNECT_TIMEOUT",
  "UND_ERR_HEADERS_TIMEOUT",
  "UND_ERR_SOCKET",
]);

/**
 * 判断一次失败属于哪一类。
 *
 * @param {any} error 可能是 Error、也可能是 { status, code, message }
 */
export function classifyFailure(error) {
  const status = Number(error?.status ?? error?.statusCode ?? 0);
  const code = String(error?.code ?? error?.cause?.code ?? "").trim();
  const name = String(error?.name ?? "");
  const message = String(error?.message ?? error ?? "");

  // 明确的鉴权失败
  if (status === 401 || status === 403 || code.startsWith("auth_")) {
    return { kind: FAILURE_KIND.AUTH, weight: 3, cooldownMs: COOLDOWN_MS.auth, retryable: true };
  }

  // 限流
  if (status === 429 || code === "rate_limit_exceeded" || code === "too_many_requests") {
    return { kind: FAILURE_KIND.TRANSIENT, weight: 1, cooldownMs: COOLDOWN_MS.transient, retryable: true };
  }

  // 端点不存在 / 方法不允许 —— 是配置问题，不是账号问题。
  // 要放在 5xx 之前：501 也是 5xx，但它通常是「这个接口没实现」。
  if (status === 404 || status === 405 || status === 501) {
    return { kind: FAILURE_KIND.CONFIG, weight: 0, cooldownMs: 0, retryable: false };
  }

  // 上游 5xx
  if (status >= 500 && status <= 599) {
    return { kind: FAILURE_KIND.TRANSIENT, weight: 1, cooldownMs: COOLDOWN_MS.transient, retryable: true };
  }

  // 超时 / 网络
  if (
    code === "ETIMEDOUT" ||
    code === "ECONNRESET" ||
    NETWORK_CODES.has(code) ||
    name === "AbortError" ||
    name === "TimeoutError" ||
    /timeout|timed out|socket hang up|network/i.test(message)
  ) {
    return { kind: FAILURE_KIND.TRANSIENT, weight: 1, cooldownMs: COOLDOWN_MS.transient, retryable: true };
  }

  // 请求本身有问题 —— 调用方的锅
  if (status === 400 || status === 422 || status === 413 || status === 415) {
    return { kind: FAILURE_KIND.CLIENT, weight: 0, cooldownMs: 0, retryable: false };
  }

  return { kind: FAILURE_KIND.UNKNOWN, weight: 1, cooldownMs: COOLDOWN_MS.unknown, retryable: true };
}

/** 权重和 → 状态。 */
export function stateForStrikes(strikes, thresholds = DEFAULT_THRESHOLDS) {
  const value = Number(strikes ?? 0) || 0;
  if (value >= thresholds.retireAt) return HEALTH_STATE.RETIRED;
  if (value >= thresholds.quarantineAt) return HEALTH_STATE.QUARANTINED;
  if (value >= thresholds.degradeAt) return HEALTH_STATE.DEGRADED;
  return HEALTH_STATE.HEALTHY;
}

/**
 * 一次结果的健康推进。
 *
 * 入参是账号当前的健康快照（可以是 store 里的 account，也可以是 pool 的 record）。
 * 返回要写回的字段：state / strikes / healthy / cooldownUntil / lastError。
 *
 * @param {{state?:string, strikes?:number}} current
 * @param {{ok:boolean, error?:any, now?:number, thresholds?:object}} outcome
 */
export function nextHealth(current, { ok, error, now = Date.now(), thresholds = DEFAULT_THRESHOLDS } = {}) {
  const strikes = Number(current?.strikes ?? 0) || 0;

  if (ok) {
    return {
      state: HEALTH_STATE.HEALTHY,
      strikes: 0,
      healthy: true,
      cooldownUntil: 0,
      lastError: null,
      kind: null,
      changed: strikes > 0 || current?.state !== HEALTH_STATE.HEALTHY,
    };
  }

  const classified = classifyFailure(error);
  const nextStrikes = strikes + classified.weight;
  const state = stateForStrikes(nextStrikes, thresholds);
  // 冷却和「状态」是两件事：
  //   状态 = 长期健康判断（要连续多次才降级）
  //   冷却 = 短期避让（一次 429 也该等 60 秒再打，不然就是自己撞墙）
  const cooldownUntil = classified.cooldownMs > 0 ? now + classified.cooldownMs : 0;

  return {
    state,
    strikes: nextStrikes,
    // degraded 仍然可用（只是排后面）；quarantined / retired 不可用
    healthy: state === HEALTH_STATE.HEALTHY || state === HEALTH_STATE.DEGRADED,
    cooldownUntil,
    lastError: classified.weight > 0 ? String(error?.message ?? error ?? "unknown").slice(0, 200) : current?.lastError ?? null,
    kind: classified.kind,
    weight: classified.weight,
    retryable: classified.retryable,
    changed: state !== (current?.state ?? HEALTH_STATE.HEALTHY),
  };
}

/** 排序权重：degraded 排到 healthy 后面。 */
export function selectionRank(account) {
  const state = account?.state ?? (account?.healthy === false ? HEALTH_STATE.QUARANTINED : HEALTH_STATE.HEALTHY);
  // healthy 最优先；degraded 是「已知有点问题但还在服务」；
  // probation 是「刚捞回来，还没证明自己」—— 排在 degraded 后面
  if (state === HEALTH_STATE.HEALTHY) return 0;
  if (state === HEALTH_STATE.DEGRADED) return 1;
  if (state === HEALTH_STATE.PROBATION) return 2;
  if (state === HEALTH_STATE.QUARANTINED) return 3;
  return 4;
}

/** 给面板的一句话解释。 */
export function explainHealth(account) {
  const state = account?.state ?? "healthy";
  const strikes = Number(account?.strikes ?? 0) || 0;
  if (state === HEALTH_STATE.HEALTHY) return "正常";
  if (state === HEALTH_STATE.DEGRADED) {
    return `降级（连续失败权重 ${strikes}，还能用但排后面）`;
  }
  if (state === HEALTH_STATE.PROBATION) {
    return `观察期（${account?.probationSuccesses ?? 0}/${account?.probationBudget ?? 0} 成功）`;
  }
  if (state === HEALTH_STATE.QUARANTINED) {
    return `隔离（连续失败权重 ${strikes}，已从池里摘掉）`;
  }
  return `下线（连续失败权重 ${strikes}，判定失效）`;
}

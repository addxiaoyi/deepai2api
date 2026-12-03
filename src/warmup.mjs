// 养号 / 保号：决定「哪些号该动一下」，以及动完怎么记账。
//
// 为什么需要：
//   1. 很多平台把「长期零调用」的号标记为不活跃，免费额度不再刷新，甚至回收
//   2. 号池里的 token 会悄悄失效，不主动探活就等用户请求时才发现
//   3. 浏览器注册的号（apple / poe）长期不登录会被要求重新验证
//
// 这里只做**决策**，不做执行 —— 执行要碰各条线的上游，放在 warmup-runner 里。
// 分开的好处是策略可以纯函数测试，不用起服务、不用真账号。

import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";

/** 默认策略。可按线覆盖（data/warmup.json 的 lines）。 */
export const DEFAULT_POLICY = {
  enabled: true,
  // 超过这么多天没被用过，就该养一次
  idleDays: 7,
  // 同一个号两次养号的最小间隔（小时）—— 别把「养号」变成「刷号」
  minIntervalHours: 24,
  // 每轮最多动几个号（控制成本；养号本身也要花额度）
  maxPerRound: 3,
  // 连续失败几次就标记为可疑并告警
  maxFailStreak: 3,
  // 新建的号先放几天再动（刚注册就调用反而更像机器人）
  newbornGraceDays: 3,
  // 只在白天的这些小时跑（本地时区），空数组 = 不限
  activeHours: [],
};

/** 各线的差异：有的线养号要真发一条消息，有的只要探活。 */
export const LINE_POLICY = {
  deepai: { idleDays: 5, mode: "chat" },
  poe: { idleDays: 10, mode: "probe" },
  apple: { idleDays: 30, mode: "probe" },
  aws: { idleDays: 21, mode: "probe" },
};

const DAY = 86_400_000;

export function normalizePolicy(policy) {
  const value = policy ?? {};
  const number = (input, fallback, min = 0) => {
    const parsed = Number(input);
    return Number.isFinite(parsed) && parsed >= min ? parsed : fallback;
  };
  return {
    enabled: value.enabled !== false,
    idleDays: number(value.idleDays, DEFAULT_POLICY.idleDays, 0),
    minIntervalHours: number(value.minIntervalHours, DEFAULT_POLICY.minIntervalHours, 0),
    maxPerRound: Math.max(1, Math.floor(number(value.maxPerRound, DEFAULT_POLICY.maxPerRound, 1))),
    maxFailStreak: Math.max(1, Math.floor(number(value.maxFailStreak, DEFAULT_POLICY.maxFailStreak, 1))),
    newbornGraceDays: number(value.newbornGraceDays, DEFAULT_POLICY.newbornGraceDays, 0),
    activeHours: Array.isArray(value.activeHours)
      ? value.activeHours.map(Number).filter((hour) => Number.isInteger(hour) && hour >= 0 && hour <= 23)
      : [],
    // 线级覆盖：{ deepai: { idleDays: 5 }, poe: { mode: "probe" } }
    lines: value.lines && typeof value.lines === "object" ? value.lines : {},
  };
}

/** 某条线实际生效的策略（全局 + 线级覆盖）。 */
export function policyForLine(policy, lineId) {
  const base = normalizePolicy(policy);
  const preset = LINE_POLICY[lineId] ?? {};
  // 优先级：配置文件里的 lines > 内置预设 > 全局
  const override = { ...preset, ...(base.lines?.[lineId] ?? {}) };
  return {
    ...base,
    idleDays: override.idleDays ?? base.idleDays,
    mode: override.mode ?? "probe",
  };
}

/**
 * 算出一个号「该不该养」。
 *
 * @returns {{ due: boolean, reason: string, idleDays: number|null }}
 */
export function evaluateAccount(account, { policy, state, now = Date.now() }) {
  const effective = policyForLine(policy, account.line ?? "");
  if (!effective.enabled) return { due: false, reason: "disabled", idleDays: null };
  if (account.healthy === false) return { due: false, reason: "unhealthy", idleDays: null };
  if (Number(account.cooldownUntil ?? 0) > now) return { due: false, reason: "cooling", idleDays: null };

  const record = state?.accounts?.[account.id] ?? {};
  const lastWarm = record.lastWarmAt ? Date.parse(record.lastWarmAt) : 0;
  if (lastWarm && now - lastWarm < effective.minIntervalHours * 3_600_000) {
    return { due: false, reason: "recently-warmed", idleDays: null };
  }

  const linkedAt = account.linkedAt ? Date.parse(account.linkedAt) : 0;
  // 新号先放着，别刚注册就调用
  if (linkedAt && now - linkedAt < effective.newbornGraceDays * DAY && !lastWarm) {
    return { due: false, reason: "newborn", idleDays: null };
  }

  const lastUsed = account.lastUsedAt ? Date.parse(account.lastUsedAt) : 0;
  const reference = Math.max(lastUsed, lastWarm);
  const idle = reference ? Math.floor((now - reference) / DAY) : null;

  // 从来没被用过、也没养过 —— 直接算 due（放完 grace 之后）
  if (!reference) {
    return { due: true, reason: "never-warmed", idleDays: null };
  }
  if (idle >= effective.idleDays) {
    return { due: true, reason: "idle", idleDays: idle };
  }
  return { due: false, reason: "fresh", idleDays: idle };
}

/**
 * 排一轮要养的号。顺序：从来没养过的 → 最久没动的。
 */
export function planWarmup({ accounts = [], policy = DEFAULT_POLICY, state = {}, now = Date.now() } = {}) {
  const effective = normalizePolicy(policy);

  if (effective.activeHours.length) {
    const hour = new Date(now).getHours();
    if (!effective.activeHours.includes(hour)) {
      return { plan: [], skipped: "outside-active-hours", hour };
    }
  }

  const rows = [];
  for (const account of accounts) {
    const verdict = evaluateAccount(account, { policy: effective, state, now });
    if (!verdict.due) continue;
    const lastUsed = account.lastUsedAt ? Date.parse(account.lastUsedAt) : 0;
    rows.push({
      accountId: account.id,
      label: account.label ?? account.id,
      line: account.line ?? "",
      reason: verdict.reason,
      idleDays: verdict.idleDays,
      mode: policyForLine(effective, account.line ?? "").mode,
      // 排序用：越久没碰越靠前；never-warmed 用 0 让它排最前
      sortKey: lastUsed || 0,
    });
  }

  rows.sort((a, b) => {
    if (a.reason === "never-warmed" && b.reason !== "never-warmed") return -1;
    if (b.reason === "never-warmed" && a.reason !== "never-warmed") return 1;
    return a.sortKey - b.sortKey;
  });

  return { plan: rows.slice(0, effective.maxPerRound), total: rows.length, policy: effective };
}

/** 记一次养号结果。返回新的 state 片段（不改入参）。 */
export function applyWarmResult(
  state,
  { accountId, ok, at = new Date().toISOString(), error = "", weight = 1, kind = "" } = {},
) {
  const next = {
    accounts: { ...(state?.accounts ?? {}) },
  };
  const record = { ...(next.accounts[accountId] ?? {}) };
  record.lastAttemptAt = at;
  if (ok) {
    record.lastOkAt = at;
    record.lastWarmAt = at;
    record.warmCount = (record.warmCount ?? 0) + 1;
    record.failStreak = 0;
    record.lastError = "";
    record.lastFailureKind = "";
  } else {
    // 按失败类型加权：限流/超时/5xx 只记 1 分，401/403 记 3 分。
    // 客户端错误（400/422）weight=0 —— 那是我们自己参数写错了，不该赖账号。
    const step = Number.isFinite(Number(weight)) ? Math.max(0, Number(weight)) : 1;
    record.failStreak = (record.failStreak ?? 0) + step;
    record.lastError = String(error).slice(0, 300);
    record.lastFailureKind = String(kind || "").slice(0, 40);
  }
  next.accounts[accountId] = record;
  return next;
}

/** 汇总：给面板用。 */
export function summarizeWarmup({ accounts = [], policy = DEFAULT_POLICY, state = {}, now = Date.now() } = {}) {
  const effective = normalizePolicy(policy);
  const rows = accounts.map((account) => {
    const record = state?.accounts?.[account.id] ?? {};
    const verdict = evaluateAccount(account, { policy: effective, state, now });
    return {
      accountId: account.id,
      label: account.label ?? account.id,
      line: account.line ?? "",
      due: verdict.due,
      reason: verdict.reason,
      idleDays: verdict.idleDays,
      warmCount: record.warmCount ?? 0,
      failStreak: record.failStreak ?? 0,
      lastWarmAt: record.lastWarmAt ?? null,
      lastError: record.lastError ?? "",
      suspicious: (record.failStreak ?? 0) >= effective.maxFailStreak,
    };
  });

  return {
    policy: effective,
    total: rows.length,
    due: rows.filter((row) => row.due).length,
    suspicious: rows.filter((row) => row.suspicious).length,
    neverWarmed: rows.filter((row) => row.reason === "never-warmed").length,
    accounts: rows.sort((a, b) => {
      if (a.due !== b.due) return a.due ? -1 : 1;
      return (b.idleDays ?? -1) - (a.idleDays ?? -1);
    }),
  };
}


// ---------------------------------------------------------------- 配置读写

export function warmupConfigPath(repoRoot) {
  return join(repoRoot, "data", "warmup.json");
}

export function readWarmupConfig(repoRoot) {
  const path = warmupConfigPath(repoRoot);
  if (!existsSync(path)) return { policy: { ...DEFAULT_POLICY }, lines: {}, recovery: {}, probation: {} };
  try {
    const parsed = JSON.parse(readFileSync(path, "utf8"));
    return {
      policy: normalizePolicy({ ...DEFAULT_POLICY, ...(parsed?.policy ?? {}) }),
      lines: parsed?.lines ?? {},
      // 自动恢复 / 观察期的策略也放同一份文件，少几个配置文件
      recovery: parsed?.recovery ?? {},
      probation: parsed?.probation ?? {},
    };
  } catch {
    return { policy: { ...DEFAULT_POLICY }, lines: {}, recovery: {}, probation: {} };
  }
}

export function writeWarmupConfig(repoRoot, next) {
  const path = warmupConfigPath(repoRoot);
  mkdirSync(dirname(path), { recursive: true });
  const merged = {
    policy: normalizePolicy({ ...DEFAULT_POLICY, ...(next?.policy ?? {}) }),
    lines: next?.lines ?? {},
    recovery: next?.recovery ?? {},
    probation: next?.probation ?? {},
  };
  const tmp = `${path}.${process.pid}.tmp`;
  writeFileSync(tmp, JSON.stringify(merged, null, 2), { mode: 0o600 });
  renameSync(tmp, path);
  return merged;
}

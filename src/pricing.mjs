// 模型价格表：把 token 换算成钱。
//
// 为什么需要：token/次数额度都太抽象。面板上「这个 Key 花了 $3.42 / 预算 $10」
// 比「用了 128 万 token」直观得多。
//
// 价格从 data/pricing.json 读，可按需覆盖；内置一份常见模型的默认值。
// 单位统一：**美元 / 每 100 万 token**。

import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { randomUUID } from "node:crypto";
import { dirname, join } from "node:path";

/** 默认价目（USD / 1M tokens）。拿不准就写 0，表示不计费。 */
export const DEFAULT_PRICING = {
  _note: "USD per 1M tokens. model 支持前缀匹配，越靠前优先级越高。",
  models: {
    "gpt-6": { input: 2.5, output: 10 },
    "gpt-": { input: 2, output: 8 },
    "claude-opus": { input: 15, output: 75 },
    "claude-sonnet": { input: 3, output: 15 },
    "claude-haiku": { input: 0.8, output: 4 },
    "claude-": { input: 3, output: 15 },
    "glm-": { input: 0.6, output: 2.2 },
    "deepseek-": { input: 0.27, output: 1.1 },
    "qwen-": { input: 0.4, output: 1.2 },
    "mimo-": { input: 0.4, output: 1.2 },
    "minimax-": { input: 0.3, output: 1.2 },
    "gemini-": { input: 0.3, output: 1.2 },
    "grok-": { input: 2, output: 10 },
    "default": { input: 0, output: 0 },
  },
};

export function pricingPath(repoRoot) {
  return join(repoRoot, "data", "pricing.json");
}

export function readPricing(repoRoot) {
  const path = pricingPath(repoRoot);
  try {
    if (!existsSync(path)) return { ...DEFAULT_PRICING, models: { ...DEFAULT_PRICING.models } };
    const parsed = JSON.parse(readFileSync(path, "utf8"));
    return {
      ...DEFAULT_PRICING,
      ...parsed,
      models: { ...DEFAULT_PRICING.models, ...(parsed.models ?? {}) },
    };
  } catch {
    return { ...DEFAULT_PRICING, models: { ...DEFAULT_PRICING.models } };
  }
}

export function writePricing(repoRoot, next) {
  const path = pricingPath(repoRoot);
  mkdirSync(dirname(path), { recursive: true });
  const merged = {
    ...DEFAULT_PRICING,
    ...next,
    models: { ...DEFAULT_PRICING.models, ...(next?.models ?? {}) },
  };
  const tmp = `${path}.${randomUUID()}.tmp`;
  writeFileSync(tmp, JSON.stringify(merged, null, 2), { mode: 0o600 });
  renameSync(tmp, path);
  return merged;
}

/**
 * 找模型的价格。
 *
 * 精确匹配优先，然后按 key 长度倒序做前缀匹配 —— 这样 `gpt-6` 不会被 `gpt-` 抢走。
 */
export function priceFor(models, modelName) {
  const name = String(modelName ?? "").toLowerCase();
  if (!name) return models.default ?? { input: 0, output: 0 };

  const keys = Object.keys(models).filter((key) => key !== "default");
  if (Object.prototype.hasOwnProperty.call(models, name)) return models[name];

  const candidates = keys
    .filter((key) => name.startsWith(key.toLowerCase()))
    .sort((a, b) => b.length - a.length);

  if (candidates.length) return models[candidates[0]];
  return models.default ?? { input: 0, output: 0 };
}

/** 算一次请求的成本（USD）。 */
export function costOf(pricing, { model, promptTokens = 0, completionTokens = 0 } = {}) {
  const price = priceFor(pricing.models ?? pricing, model);
  // 负数按 0 算：上游给脏数据不能让我们倒找钱
  const input = Math.max(0, Number(promptTokens) || 0) / 1_000_000;
  const output = Math.max(0, Number(completionTokens) || 0) / 1_000_000;
  return Number((input * (price.input ?? 0) + output * (price.output ?? 0)).toFixed(6));
}

/** 价格表摘要，给面板显示。 */
export function summarizePricing(pricing) {
  const rows = Object.entries(pricing.models ?? {})
    .filter(([key]) => key !== "default")
    .map(([pattern, price]) => ({ pattern, input: price.input ?? 0, output: price.output ?? 0 }));
  const def = (pricing.models ?? {}).default ?? { input: 0, output: 0 };
  return { rows, default: { input: def.input ?? 0, output: def.output ?? 0 }, unit: "USD / 1M tokens" };
}

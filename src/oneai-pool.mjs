// One AI API Key 线：OpenAI 兼容网关 + 注册机（keyreg: oneai）。
//
// 实测（2026-11-29）：
//   GET  https://api.oneaiapikey.com/v1/models   → 401（主机+路径正确，需 key）
//   POST https://api.oneaiapikey.com/v1/chat/completions → 同上
//   GET  https://oneaiapikey.com/console/keys    → 200（建 Key 只能走控制台 UI）
//   免费额度：注册送 $10 + 每日 100 次请求 + 47 个免费模型
//
// 所以这条线是 **key 型**：池里存 key，key 由 `python -m keyreg signup --target oneai` 产出。
import { defineLine } from "./openai-lines.mjs";

export const POOL_SCHEMA = "dcg.pool/oneai@1";

export const ONEAI_BASE = "https://api.oneaiapikey.com/v1";

export const ONEAI_LINE = defineLine({
  id: "oneai",
  name: "One AI API Key",
  baseUrl: "https://oneaiapikey.com",
  apiBase: process.env.ONEAI_API_BASE || ONEAI_BASE,
  keyPrefix: "sk-",
  // 免费额度：$10 赠额 + 100 请求/天 + 47 个免费模型（具体 id 登录后才能列）
  models: [],
  envPrefix: "ONEAI_",
  schema: POOL_SCHEMA,
  docs: ["docs/ONEAI-POOL.md"],
  note: "key 型：注册机在 tools/keyreg（target=oneai，需 Turnstile + 邮箱验证码）",
});

/** 这条线是否像"免费模型 id"（用于面板/日志展示）。 */
export const isFreeModel = (id) => /:free$/i.test(String(id ?? ""));

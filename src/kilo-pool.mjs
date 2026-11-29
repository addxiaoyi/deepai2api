// Kilo Code 网关线定义（OpenAI 兼容，匿名可用 :free 模型）。
//
// 实测（2026-11-28）：
//   GET  https://ai-gateway.kilo.ai/api/v1/models           → 464 个模型
//   POST .../chat/completions {"model":"kilo-auto/free"}    → 200（自动路由 nvidia/liquid 免费模型）
//   无 Key 打付费模型 → 401 PAID_MODEL_AUTH_REQUIRED；错 Key → 401 INVALID_TOKEN
//   镜像 https://kilo.ai/api/gateway/v1 行为一致
//
// 所以这条线默认 **anonymous**：免费模型不需要号池；付费模型才需要 app.kilo.ai 的 JWT。
import { defineLine } from "./openai-lines.mjs";

export const POOL_SCHEMA = "dcg.pool/kilo@1";

export const KILO_BASE = "https://ai-gateway.kilo.ai/api/v1";
export const KILO_MIRROR = "https://kilo.ai/api/gateway/v1";

export const KILO_LINE = defineLine({
  id: "kilo",
  name: "Kilo Code",
  baseUrl: "https://kilo.ai",
  // KILO_API_BASE 可覆盖（例如指向镜像或自建网关）
  apiBase: process.env.KILO_API_BASE || KILO_BASE,
  keyPrefix: "",
  // `*:free` 与 `kilo-auto/free` 不带 Key 就能用
  anonymous: true,
  freeSuffix: ":free",
  models: [
    "kilo-auto/free",
    "baidu/ernie-5.5-flash-preview:free",
    "liquid/lfm-3-1.7b:free",
    "particle-ai/particle-1:free",
    "recursive/flint-v1.0:free",
    "nvidia/nemotron-3.5-lightning:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
  ],
  envPrefix: "KILO_",
  schema: POOL_SCHEMA,
  docs: ["docs/KILO-POOL.md"],
  note: "匿名可用 :free（约 200 请求/小时/IP）；付费模型要 app.kilo.ai 的 JWT Bearer，组织加 X-KiloCode-OrganizationId。",
});

/** 判定一个模型 id 是否免费（与 worker 侧 gateway.is_free 同语义）。 */
export const isFreeModel = (id) => /:free$|kilo-auto\/free/i.test(String(id ?? ""));

/** 免费子集，按需截断。 */
export const freeModels = (models, limit = 0) => {
  const rows = (models ?? []).filter(isFreeModel);
  return limit > 0 ? rows.slice(0, limit) : rows;
};
// Muse 线定义：协议网关，覆盖聊天 + 生图 + 生视频。

import { readFileSync } from "node:fs";
//
// 与别的线不同的两点：
//   1. 号池有 registered（已注册待租工作区）这一态 —— 不是「注册完就能用」
//   2. 除了 /chat/completions，还有异步任务（视频要轮询）

export const MUSE_MODELS = [
  { id: "muse-spark", kind: "chat", label: "Muse Spark" },
  { id: "muse-image", kind: "image", label: "Muse Image" },
  { id: "muse-video", kind: "video", label: "Muse Video" },
];

export const MUSE_CORE_MODELS = ["muse-spark"];

export const MUSE_SCHEMA = "dcg.pool/muse@1";

export function museLine() {
  return {
    id: "muse",
    name: "Muse 协议网关",
    kind: "openai-relay",
    schema: MUSE_SCHEMA,
    apiBase: "https://api.muse.ai",
    relayPrefix: "/muse/v1/",
    keyPrefix: "sk-",
    models: MUSE_MODELS.map((row) => ({ ...row })),
    docs: ["docs/MUSE.md"],
    pyModule: "muse",
    toolDir: "tools/muse",
    // 媒体走网关代理，避免上游签名过期/泄露账号
    mediaPrefix: "/muse/media/",
  };
}

export function isMuseModel(model) {
  const id = stripMusePrefix(model);
  return MUSE_MODELS.some((row) => row.id === id);
}

export function stripMusePrefix(model) {
  const text = String(model ?? "");
  return text.startsWith("muse/") ? text.slice(5) : text;
}

export function modelKind(model) {
  const id = stripMusePrefix(model);
  return MUSE_MODELS.find((row) => row.id === id)?.kind ?? "";
}

export function defaultPoolPath(root) {
  return `${String(root ?? ".").replace(/[\\/]+$/, "")}/data/muse-pool.json`;
}

/** 坏文件返回空池：池坏掉不该让网关起不来。 */
export function loadMusePool(root) {
  const path = defaultPoolPath(root);
  try {
    return JSON.parse(readFileSync(path, "utf8"));
  } catch {
    return { version: 1, accounts: [] };
  }
}

export function poolStats(pool) {
  const rows = Array.isArray(pool?.accounts) ? pool.accounts : [];
  const counts = { total: rows.length, registered: 0, available: 0, leased: 0, disabled: 0 };
  for (const row of rows) {
    const status = String(row?.status ?? "registered");
    counts[status] = (counts[status] ?? 0) + 1;
  }
  return counts;
}

// AWS Builder ID 线定义。
//
// 为什么 kind 是 registrar 而不是 openai-relay：
//   Builder ID 本身不提供 OpenAI 接口 —— 它是 Amazon Q / Kiro / CodeWhisperer
//   的登录凭证。它进池之后由别的线（或人）去用，网关不替它转发。

import { readFileSync } from "node:fs";

export const BUILDERID_STEPS = ["open", "email", "code", "password", "profile", "done"];

export const BUILDERID_REGIONS = {
  us: { lang: "en-US", tz: "America/New_York" },
  de: { lang: "de-DE", tz: "Europe/Berlin" },
  jp: { lang: "ja-JP", tz: "Asia/Tokyo" },
};

export const BUILDERID_SCHEMA = "dcg.pool/builderid@1";

export function builderidLine() {
  return {
    id: "builderid",
    name: "AWS Builder ID",
    kind: "registrar",
    schema: BUILDERID_SCHEMA,
    relayPrefix: "",
    keyPrefix: "",
    models: [],
    regions: Object.keys(BUILDERID_REGIONS),
    steps: [...BUILDERID_STEPS],
    pyModule: "builderid_reg",
    toolDir: "tools/builderid-reg",
    docs: ["docs/BUILDERID.md"],
  };
}

export function isBuilderIdRegion(region) {
  return Object.prototype.hasOwnProperty.call(BUILDERID_REGIONS, String(region ?? ""));
}

export function defaultPoolPath(root) {
  return `${String(root ?? ".").replace(/[\\/]+$/, "")}/data/builderid-pool.json`;
}

/** 坏文件返回空池：池坏掉不该让网关起不来。`readFileSync` 可注入，方便单测。 */
export function loadBuilderIdPool(root, { readFileSync: reader = readFileSync } = {}) {
  try {
    return JSON.parse(reader(defaultPoolPath(root), "utf8"));
  } catch {
    return { version: 1, accounts: [] };
  }
}

export function poolStats(pool) {
  const rows = Array.isArray(pool?.accounts) ? pool.accounts : [];
  const counts = { total: rows.length, active: 0, disabled: 0 };
  for (const row of rows) {
    const status = String(row?.status ?? "active");
    counts[status] = (counts[status] ?? 0) + 1;
  }
  return counts;
}

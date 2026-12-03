// 站点适配器注册表：描述「一条线怎么注册」的元数据。
//
// 为什么需要这张表：
//   any-auto-register 的核心抽象是「一个站点一个适配器」。本项目加线时
//   每次都要重新想一遍「这个站是协议注册还是浏览器注册、要不要验证码、
//   要不要代理」，然后散在代码里。把这些事实提到一张可校验的表上，
//   新线接入时先填表，再写注册机 —— 表是契约，代码是实现。
//
// 边界（重要）：
//   它**只描述，不执行**。没有派发、没有调度、没有注册动作。
//   想要调度请找 src/autopilot.mjs / tools/*/-reg。

export const ADAPTER_SCHEMA = 1;

export const MODES = ["protocol", "browser", "hybrid"];

const NEED_KEYS = ["mail", "captcha", "phone", "proxy"];

const ID_RE = /^[a-z0-9][a-z0-9-]{1,40}$/;

// 域名合法性：只接受主机名（可带端口），不接受协议、路径、通配符、空白。
const DOMAIN_RE = /^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.([A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?))*$/;

/**
 * 校验一条适配器规格。
 * @returns {{ ok: boolean, errors: string[] }}
 */
export function validateAdapter(spec) {
  const errors = [];
  const rows = spec && typeof spec === "object" ? spec : {};

  const id = String(rows.id ?? "").trim();
  if (!id) errors.push("id 必填");
  else if (!ID_RE.test(id)) errors.push(`id 格式非法：${id}（小写字母数字与连字符，2-41 位）`);

  const domains = rows.domains;
  if (!Array.isArray(domains) || domains.length === 0) errors.push("domains 必填且至少一项");
  else {
    const bad = domains.find((item) => !DOMAIN_RE.test(String(item ?? "").trim()));
    if (bad !== undefined) errors.push(`domains 里有非法主机名：${bad}`);
  }

  const mode = String(rows.mode ?? "").trim();
  if (!MODES.includes(mode)) errors.push(`mode 必须是 ${MODES.join(" / ")}，收到 ${mode || "空"}`);

  const steps = rows.steps;
  if (!Array.isArray(steps) || steps.length === 0) errors.push("steps 必填且至少一项");
  else {
    if (steps[0] !== "open") errors.push("steps 第一项必须是 open");
    const seen = new Set();
    for (const step of steps) {
      const key = String(step);
      if (seen.has(key)) errors.push(`steps 有重复项：${key}`);
      seen.add(key);
    }
  }

  const needs = rows.needs;
  if (needs && typeof needs === "object") {
    for (const key of Object.keys(needs)) {
      if (!NEED_KEYS.includes(key)) errors.push(`needs 里有未知键：${key}（只允许 ${NEED_KEYS.join(" / ")}）`);
      else if (typeof needs[key] !== "boolean") errors.push(`needs.${key} 必须是布尔`);
    }
  }

  // 未知字段直接报错：拼错的键会静默失效，排查时非常痛苦
  const known = new Set([
    "id", "name", "domains", "mode", "steps", "registerPath", "endpoints", "notes", "needs", "schema",
    ...NEED_KEYS.map((k) => `needs.${k}`),
    ...Object.keys(rows.endpoints && typeof rows.endpoints === "object" ? rows.endpoints : {}).map((k) => `endpoints.${k}`),
  ]);
  const nested = ["endpoints"];
  for (const key of Object.keys(rows)) {
    if (nested.includes(key)) continue;
    if (known.has(key) || key.startsWith("needs.") || key.startsWith("endpoints.")) continue;
    errors.push(`未知字段：${key}`);
  }

  return { ok: errors.length === 0, errors };
}

/** 补齐缺省值并冻结。校验不通过就抛。 */
export function defineAdapter(spec) {
  const { ok, errors } = validateAdapter(spec);
  if (!ok) throw new Error(`适配器校验失败：${errors.join("；")}`);

  const endpoints = spec.endpoints && typeof spec.endpoints === "object" ? { ...spec.endpoints } : {};
  return Object.freeze({
    schema: ADAPTER_SCHEMA,
    id: String(spec.id).trim(),
    name: String(spec.name ?? spec.id).trim(),
    domains: [...spec.domains].map((item) => String(item).trim().toLowerCase()),
    mode: String(spec.mode).trim(),
    registerPath: String(spec.registerPath ?? "/signup"),
    steps: [...spec.steps],
    needs: { mail: true, captcha: false, phone: false, proxy: false, ...spec.needs },
    endpoints,
    notes: String(spec.notes ?? ""),
  });
}

/** 内置适配器：把本项目已有的线映射进来。 */
export const BUILTIN_ADAPTERS = [
  defineAdapter({
    id: "kilo",
    name: "Kilo Code",
    domains: ["kilo.ai"],
    mode: "protocol",
    steps: ["open", "email", "code", "password", "done"],
    needs: { mail: true, proxy: false },
    notes: "协议注册，不碰浏览器",
  }),
  defineAdapter({
    id: "agnes",
    name: "Agnes",
    domains: ["agnes.io"],
    mode: "protocol",
    steps: ["open", "email", "code", "password", "done"],
    needs: { mail: true },
  }),
  defineAdapter({
    id: "cerebras",
    name: "Cerebras",
    domains: ["inference.cerebras.ai"],
    mode: "protocol",
    steps: ["open", "email", "code", "password", "done"],
    needs: { mail: true },
  }),
  defineAdapter({
    id: "openai",
    name: "OpenAI",
    domains: ["chat.openai.com", "auth.openai.com"],
    mode: "protocol",
    steps: ["open", "email", "code", "password", "done"],
    needs: { mail: true, phone: true },
    notes: "需要手机号接收验证码",
  }),
  defineAdapter({
    id: "claude",
    name: "Claude",
    domains: ["claude.ai", "anthropic.com"],
    mode: "hybrid",
    steps: ["open", "email", "code", "age", "password", "done"],
    needs: { mail: true, captcha: true },
    notes: "年龄验证需要浏览器",
  }),
  defineAdapter({
    id: "croli",
    name: "Croli 免费模型",
    domains: ["ds.croli.net", "api.croli.net"],
    mode: "browser",
    steps: ["open", "device", "session", "relay", "done"],
    needs: { mail: false, proxy: false },
    notes: "没有公开注册接口，走客户端登录态导入",
  }),
  defineAdapter({
    id: "builderid",
    name: "AWS Builder ID",
    domains: ["builderid.aws.amazon.com", "signin.aws.amazon.com"],
    mode: "browser",
    steps: ["open", "email", "code", "password", "profile", "done"],
    needs: { mail: true, proxy: true },
    notes: "浏览器注册，地区环境模拟",
  }),
  defineAdapter({
    id: "muse",
    name: "Muse 协议网关",
    domains: ["muse.ai"],
    mode: "hybrid",
    steps: ["open", "email", "code", "age", "password", "workspace", "done"],
    needs: { mail: true, proxy: true },
    notes: "注册后还要租工作区才能用",
  }),
];

const registry = new Map();
for (const adapter of BUILTIN_ADAPTERS) registry.set(adapter.id, adapter);

/** 运行期注册。已存在就抛，避免悄悄覆盖内置定义。 */
export function registerAdapter(spec) {
  const adapter = defineAdapter(spec);
  if (registry.has(adapter.id)) throw new Error(`适配器已存在：${adapter.id}`);
  registry.set(adapter.id, adapter);
  return adapter;
}

export function listAdapters() {
  return [...registry.values()];
}

export function getAdapter(id) {
  return registry.get(String(id ?? "")) ?? null;
}

/** 按 URL 找适配器：命中自身域名或它的子域。 */
export function matchAdapter(url) {
  if (!url) return null;
  let host = "";
  try {
    host = new URL(String(url)).hostname.toLowerCase();
  } catch {
        // 传进来的可能只是 host，也认
    host = String(url).replace(/^https?:\/\//, "").split("/")[0]?.split(":")[0]?.toLowerCase() ?? "";
  }
  if (!host) return null;

  const adapter = listAdapters().find((row) => row.domains.some((domain) => host === domain || host.endsWith(`.${domain}`)));
  return adapter ?? null;
}

export function adaptersForMode(mode) {
  return listAdapters().filter((row) => row.mode === mode);
}

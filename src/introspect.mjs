// 上游"自动逆向"的纯逻辑：从站点 bundle 里抽信号 → 和上次快照 diff → 给出升级动作。
//
// 为什么需要它：这些线的反代依赖的都是**前端 bundle 里的常量**（接口路径、sitekey、
// 必带 header、版本号）。上游一改版，反代就静默 404/401。所以定时抓一次、比对一次，
// 把变化变成可执行的动作，而不是等人肉发现。
//
// 设计约束：
//   * 只做**加法**自动应用（新增候选端点写 overlay），删除/改签名只报警不动代码；
//   * 所有动作落成 JSON，worker 侧读 overlay 即可（`data/introspect/<line>-overlay.json`）；
//   * 纯函数，方便测试；网络抓取在 scripts/rev-watch.mjs 里。
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";

/* ------------------------------------------------------------------ 信号抽取 */

// 站点 bundle 里值得盯的东西
export const PATTERNS = {
  // /api/xxx、/v1/xxx 这类路径
  api: /["'`](\/?(?:api|v1|v2|zen|appserver)\/[a-zA-Z0-9_\-\/\.{}$:]{2,80})["'`]/g,
  // Cloudflare Turnstile sitekey / reCAPTCHA sitekey
  sitekey: /\b(0x4A{2}[A-Za-z0-9_-]{10,}|6L[a-zA-Z0-9_-]{20,})\b/g,
  // 自定义请求头（x-… / 版本号头）
  header: /["'`]((?:x|X)-[a-zA-Z0-9-]{3,40})["'`]/g,
  // 版本常量：Version / X-Version / appVersion 之类
  version: /(?:Version|version)["']?\s*[:=]\s*["']([0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3})["']/g,
  // 上游主机
  host: /https?:\/\/([a-z0-9.\-]+\.[a-z]{2,})(?::\d+)?/gi,
  // 注册机的 DOM 锚点：data-testid / querySelector("#id")
  testid: /(?:data-testid|data-test-id)["'\s:=]+["']([a-zA-Z0-9_\-:.]{2,48})["']/g,
  // 页面里用到的选择器（#emailAddress / [data-testid='x']）
  selector: /querySelector(?:All)?\(\s*["'`]([#\[][a-zA-Z0-9_\-\[\]='"=:. ]{2,60})["'`]/g,
  // Firebase Web API Key（`AIza` + 35 字符）：cleverai 走 Firebase Auth，key 轮换会直接打死注册
  firebaseKey: /\b(AIza[0-9A-Za-z_\-]{35})\b/g,
  // GraphQL operation 名：`query Foo(` / `mutation Bar(` / `operationName:"Foo"`
  gqlOp: /(?:query|mutation|subscription)\s+([A-Za-z][A-Za-z0-9_]{2,48})\s*[({]|operationName\s*[:=]\s*["']([A-Za-z][A-Za-z0-9_]{2,48})["']/g,
  // GraphQL 持久化查询哈希（sha256 前 8-64 位）
  gqlHash: /(?:sha256Hash|sha256|persistedQueryId|documentId)\s*[:=]\s*["']?([a-f0-9]{8,64})["']?/gi,
  // 视作"必须仍存在"的关键字段名（注册协议契约）
  knownField:
    /["']?\b(emailAddress|accountName|metadata1|captchaStatusToken|amsAccessCode|hcaptchaToken|phoneNumber|otp|csrf|password|fullName|countryCode|step|timeSpentOnPage)\b["']?/g,
};

const uniq = (rows) => [...new Set(rows)].sort();

/** 从任意文本（HTML/JS）里抽信号。 */
export function extractSignals(text, { patterns = PATTERNS } = {}) {
  const blob = String(text ?? "");
  const out = {
    apis: [],
    sitekeys: [],
    headers: [],
    versions: [],
    hosts: [],
    selectors: [],
    fields: [],
    apikeys: [],
    gqlops: [],
    gqlhashes: [],
  };
  for (const match of blob.matchAll(patterns.api)) {
    const path = match[1];
    // 过滤掉静态资源与明显的模板片段
    if (/\.(js|css|png|jpg|svg|webp|woff2?)$/i.test(path)) continue;
    if (path.includes("${")) continue;
    out.apis.push(path.startsWith("/") ? path : `/${path}`);
  }
  for (const match of blob.matchAll(patterns.sitekey)) out.sitekeys.push(match[1]);
  for (const match of blob.matchAll(patterns.header)) out.headers.push(match[1].toLowerCase());
  for (const match of blob.matchAll(patterns.version)) out.versions.push(match[1]);
  for (const match of blob.matchAll(patterns.host)) out.hosts.push(match[1].toLowerCase());
  // 注册机的 DOM 锚点与字段契约
  for (const match of blob.matchAll(patterns.testid ?? /$^/g)) out.selectors.push(`[data-testid='${match[1]}']`);
  for (const match of blob.matchAll(patterns.selector ?? /$^/g)) out.selectors.push(match[1].trim());
  for (const match of blob.matchAll(patterns.knownField ?? /$^/g)) out.fields.push(match[1]);
  // Firebase key（cleverai）：前缀 AIza + 35 位
  for (const match of blob.matchAll(patterns.firebaseKey ?? /$^/g)) out.apikeys.push(match[1]);
  // GraphQL operation 名（poe）：契约是"名字 + 哈希"，不是 URL
  for (const match of blob.matchAll(patterns.gqlOp ?? /$^/g)) out.gqlops.push(match[1] || match[2]);
  for (const match of blob.matchAll(patterns.gqlHash ?? /$^/g)) out.gqlhashes.push(match[1].toLowerCase());
  return {
    apis: uniq(out.apis),
    sitekeys: uniq(out.sitekeys),
    headers: uniq(out.headers),
    versions: uniq(out.versions),
    hosts: uniq(out.hosts),
    selectors: uniq(out.selectors),
    fields: uniq(out.fields),
    apikeys: uniq(out.apikeys),
    gqlops: uniq(out.gqlops),
    gqlhashes: uniq(out.gqlhashes),
  };
}

/** 把一次抓取的多份文本合并成一份信号集（HTML + 若干 bundle）。 */
export function mergeSignals(list) {
  const acc = {
    apis: [],
    sitekeys: [],
    headers: [],
    versions: [],
    hosts: [],
    selectors: [],
    fields: [],
    apikeys: [],
    gqlops: [],
    gqlhashes: [],
  };
  for (const item of list ?? []) {
    const signals = item?.signals ?? item ?? {};
    for (const key of Object.keys(acc)) acc[key].push(...(signals[key] ?? []));
  }
  return {
    apis: uniq(acc.apis),
    sitekeys: uniq(acc.sitekeys),
    headers: uniq(acc.headers),
    versions: uniq(acc.versions),
    hosts: uniq(acc.hosts),
    selectors: uniq(acc.selectors),
    fields: uniq(acc.fields),
    apikeys: uniq(acc.apikeys),
    gqlops: uniq(acc.gqlops),
    gqlhashes: uniq(acc.gqlhashes),
  };
}

/* -------------------------------------------------------------------- 快照与 diff */

export function makeSnapshot(line, signals, { sources = [], at = new Date().toISOString() } = {}) {
  return {
    schema: "dcg.introspect@1",
    line,
    at,
    sources,
    counts: Object.fromEntries(Object.entries(signals).map(([k, v]) => [k, v.length])),
    signals,
  };
}

const setDiff = (before, after) => {
  const prev = new Set(before ?? []);
  const next = new Set(after ?? []);
  return {
    added: [...next].filter((v) => !prev.has(v)).sort(),
    removed: [...prev].filter((v) => !next.has(v)).sort(),
  };
};

/**
 * 两次快照的差异。对"接口/头/sitekey"这类**集合**做增删比较；
 * 版本号单独按"值是否变化"报告（它是单值语义）。
 */
export function diffSnapshots(prev, next) {
  const before = prev?.signals ?? {};
  const after = next?.signals ?? {};
  const out = {
    line: next?.line ?? prev?.line ?? "",
    changed: false,
    apis: setDiff(before.apis, after.apis),
    headers: setDiff(before.headers, after.headers),
    sitekeys: setDiff(before.sitekeys, after.sitekeys),
    hosts: setDiff(before.hosts, after.hosts),
    selectors: setDiff(before.selectors, after.selectors),
    fields: setDiff(before.fields, after.fields),
    apikeys: setDiff(before.apikeys, after.apikeys),
    gqlops: setDiff(before.gqlops, after.gqlops),
    gqlhashes: setDiff(before.gqlhashes, after.gqlhashes),
    versions: {
      before: before.versions ?? [],
      after: after.versions ?? [],
      changed: JSON.stringify(before.versions ?? []) !== JSON.stringify(after.versions ?? []),
    },
  };
  out.changed =
    out.apis.added.length + out.apis.removed.length + out.headers.added.length + out.headers.removed.length +
      out.sitekeys.added.length + out.sitekeys.removed.length + out.hosts.added.length + out.hosts.removed.length +
      out.selectors.added.length + out.selectors.removed.length + out.fields.added.length + out.fields.removed.length +
      out.apikeys.added.length + out.apikeys.removed.length +
      out.gqlops.added.length + out.gqlops.removed.length +
      out.gqlhashes.added.length + out.gqlhashes.removed.length >
      0 || out.versions.changed;
  return out;
}

/* ------------------------------------------------------- 采集可信度（防误报） */

/**
 * 判断这次采集是否"可信"。
 *
 * 为什么需要：一次网络抖动会让 bundle 全部抓不到，信号集瞬间变空 —— 直接 diff
 * 就会报"上游删掉了所有接口"，那是纯误报。cron 每 6 小时跑一次，这种误报会淹没真信号。
 *
 * 规则：
 *   * 本次信号总数为 0                       → 不可信
 *   * 本次比上次少 60% 以上且抓取有失败       → 不可信（多半是没抓全）
 *   * 抓取来源里失败比例 > 50%               → 不可信
 */
export function assessSnapshot(prev, next, { minSignals = 1, dropRatio = 0.6 } = {}) {
  const count = (snap) =>
    Object.values(snap?.signals ?? {}).reduce((sum, list) => sum + (Array.isArray(list) ? list.length : 0), 0);

  const nextCount = count(next);
  const prevCount = count(prev);
  const sources = next?.sources ?? [];
  const failed = sources.filter((s) => Number(s?.status ?? 0) === 0 || Number(s?.status ?? 0) >= 400).length;
  const failureRate = sources.length ? failed / sources.length : 0;

  if (nextCount < minSignals) {
    return { trusted: false, reason: "本次没抽到任何信号（网络/站点问题）", nextCount, prevCount, failureRate };
  }
  if (failureRate > 0.5) {
    return { trusted: false, reason: `抓取失败率 ${(failureRate * 100).toFixed(0)}%，结果不可信`, nextCount, prevCount, failureRate };
  }
  if (prevCount > 0 && nextCount < prevCount * (1 - dropRatio)) {
    return {
      trusted: false,
      reason: `信号从 ${prevCount} 掉到 ${nextCount}（跌幅 > ${(dropRatio * 100).toFixed(0)}%），多半是没抓全`,
      nextCount,
      prevCount,
      failureRate,
    };
  }
  return { trusted: true, reason: "", nextCount, prevCount, failureRate };
}

/* ------------------------------------------------------------------ 动作规划 */

/**
 * 把 diff 翻译成动作。**只有新增接口是"可以自动应用"的**，其余都要人看一眼。
 *
 * action.kind:
 *   add-candidates  新增接口 → 写 overlay 的 key_candidates（安全，加法）
 *   sitekey-changed sitekey 变了 → 验证码站点要更新配置（报警）
 *   header-changed  自定义头变化 → 反代可能要补头（报警）
 *   endpoint-removed 接口消失 → 上游改版，反代可能断（报警）
 *   version-changed 版本常量变化 → 客户端版本头可能要跟（报警）
 */
export function planActions(diff, { line = "", maxCandidates = 12 } = {}) {
  const actions = [];
  const endpoints = diff.apis?.added ?? [];
  if (endpoints.length) {
    actions.push({
      kind: "add-candidates",
      auto: true,
      line,
      endpoints: endpoints.slice(0, maxCandidates),
      reason: `上游新增了 ${endpoints.length} 个接口，先作为"候选"喂给 worker（不改代码）`,
    });
  }
  if (diff.apikeys?.added?.length || diff.apikeys?.removed?.length) {
    actions.push({
      kind: "apikey-rotated",
      auto: false,
      line,
      apikeys: [...(diff.apikeys.removed ?? []), ...(diff.apikeys.added ?? [])].slice(0, 6),
      reason:
        "上游 Firebase Web API Key 变了（或新增）：用 Firebase Auth 的注册机（cleverai）会直接 400，必须同步",
    });
  }
  if (diff.gqlops?.removed?.length) {
    actions.push({
      kind: "gql-op-removed",
      auto: false,
      line,
      ops: diff.gqlops.removed.slice(0, 12),
      reason: `GraphQL operation 消失 ${diff.gqlops.removed.length} 个：模板/字段变了，GraphQL 线（poe）要重新抓包`,
    });
  }
  if (diff.gqlhashes?.removed?.length) {
    actions.push({
      kind: "gql-hash-changed",
      auto: false,
      line,
      hashes: diff.gqlhashes.removed.slice(0, 12),
      reason: `持久化查询哈希变了 ${diff.gqlhashes.removed.length} 个：GraphQL 线会 400/500`,
    });
  }
  if (diff.selectors?.removed?.length) {
    actions.push({
      kind: "selector-removed",
      auto: false,
      line,
      selectors: diff.selectors.removed.slice(0, maxCandidates),
      reason: `注册页少了 ${diff.selectors.removed.length} 个 DOM 锚点：向导改版，浏览器腿的选择器会失效`,
    });
  }
  if (diff.selectors?.added?.length) {
    actions.push({
      kind: "selector-added",
      auto: true,
      line,
      selectors: diff.selectors.added.slice(0, maxCandidates),
      reason: `注册页新增 ${diff.selectors.added.length} 个锚点：可作为更稳的备用选择器写进 overlay`,
    });
  }
  if (diff.fields?.removed?.length) {
    actions.push({
      kind: "field-contract-broken",
      auto: false,
      line,
      fields: diff.fields.removed.slice(0, maxCandidates),
      reason: `注册协议字段消失：${diff.fields.removed.slice(0, 5).join(", ")} —— 提交体会被上游拒`,
    });
  }
  if (diff.apis?.removed?.length) {
    actions.push({
      kind: "endpoint-removed",
      auto: false,
      line,
      endpoints: diff.apis.removed,
      reason: "上游删掉了这些接口：反代里用到的话会 404，需要人工确认替代路径",
    });
  }
  if (diff.sitekeys?.added?.length || diff.sitekeys?.removed?.length) {
    actions.push({
      kind: "sitekey-changed",
      auto: false,
      line,
      added: diff.sitekeys.added,
      removed: diff.sitekeys.removed,
      reason: "人机验证 sitekey 变了：注册机的 captcha 配置要跟着改，否则会一直 captcha_required",
    });
  }
  if (diff.headers?.added?.length || diff.headers?.removed?.length) {
    actions.push({
      kind: "header-changed",
      auto: false,
      line,
      added: diff.headers.added,
      removed: diff.headers.removed,
      reason: "自定义头变了：反代可能需要补/去掉某个头（之前 DeepAI 的机器指纹头就是这么断的）",
    });
  }
  if (diff.versions?.changed) {
    actions.push({
      kind: "version-changed",
      auto: false,
      line,
      before: diff.versions.before,
      after: diff.versions.after,
      reason: "版本常量变了：客户端版本头（Version/X-Version）可能要跟着升",
    });
  }
  return actions;
}

/* -------------------------------------------------------------------- 落盘 */

export const introspectDir = (dataDir) => resolve(dataDir, "introspect");
export const snapshotPath = (dataDir, line) => join(introspectDir(dataDir), `${line}.json`);
export const overlayPath = (dataDir, line) => join(introspectDir(dataDir), `${line}-overlay.json`);
export const driftPath = (dataDir, line) => join(introspectDir(dataDir), `${line}-drift.json`);

const readJson = (file, fallback = null) => {
  try {
    if (!existsSync(file)) return fallback;
    return JSON.parse(readFileSync(file, "utf8"));
  } catch {
    return fallback;
  }
};

export const readSnapshot = (dataDir, line) => readJson(snapshotPath(dataDir, line), null);
export const readOverlay = (dataDir, line) => readJson(overlayPath(dataDir, line), null);

const writeJson = (file, payload) => {
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(file, JSON.stringify(payload, null, 2), "utf8");
  return file;
};

export const writeSnapshot = (dataDir, snapshot) => writeJson(snapshotPath(dataDir, snapshot.line), snapshot);
export const writeDrift = (dataDir, drift) => writeJson(driftPath(dataDir, drift.line), drift);

/**
 * 应用"安全动作"：把新增接口写进 overlay（worker 读它当候选端点）。
 * 其它动作只写 drift 报告，不动代码。
 */
export function applyActions(dataDir, line, actions, { signals = null } = {}) {
  const existing = readOverlay(dataDir, line) ?? {
    schema: "dcg.introspect-overlay@1",
    line,
    candidates: [],
    selectors: [],
    fields: [],
    missing: { selectors: [], fields: [] },
    history: [],
  };
  const merged = new Set([...(existing.candidates ?? []), ...(existing.keyCandidates ?? [])]);
  const extraSelectors = new Set(existing.selectors ?? []);
  const removedSelectors = new Set(existing.missing?.selectors ?? []);
  const removedFields = new Set(existing.missing?.fields ?? []);
  const applied = [];

  for (const action of actions) {
    if (action.kind === "add-candidates" && action.auto) {
      for (const endpoint of action.endpoints ?? []) merged.add(endpoint);
      applied.push(action);
    }
    if (action.kind === "selector-added" && action.auto) {
      for (const selector of action.selectors ?? []) {
        extraSelectors.add(selector);
        removedSelectors.delete(selector);
      }
      applied.push(action);
    }
    // 消失的东西不自动"删"，只记进 missing 让 worker 提前失败/换备用
    if (action.kind === "selector-removed") for (const s of action.selectors ?? []) removedSelectors.add(s);
    if (action.kind === "field-contract-broken") for (const f of action.fields ?? []) removedFields.add(f);
    if (action.kind === "registrar-field-gone" && action.field) removedFields.add(action.field);
    if (action.kind === "registrar-selector-gone" && action.selector) removedSelectors.add(action.selector);
  }

  // 本次快照里真实出现的锚点/字段也记下来：worker 可以按"最新已知"取用
  const observedSelectors = signals?.selectors ?? [];
  const observedFields = signals?.fields ?? [];
  for (const selector of observedSelectors) {
    extraSelectors.add(selector);
    removedSelectors.delete(selector);
  }
  for (const field of observedFields) removedFields.delete(field);

  const payload = {
    ...existing,
    schema: "dcg.introspect-overlay@1",
    line,
    candidates: [...merged].sort(),
    selectors: [...extraSelectors].sort(),
    fields: [...observedFields].sort(),
    missing: {
      selectors: [...removedSelectors].sort(),
      fields: [...removedFields].sort(),
    },
    updatedAt: new Date().toISOString(),
    history: [
      ...(existing.history ?? []).slice(-20),
      ...applied.map((a) => ({
        at: new Date().toISOString(),
        kind: a.kind,
        endpoints: a.endpoints,
        selectors: a.selectors,
      })),
    ],
  };
  writeJson(overlayPath(dataDir, line), payload);
  return {
    overlay: overlayPath(dataDir, line),
    candidates: payload.candidates.length,
    selectors: payload.selectors.length,
    fields: payload.fields.length,
    missingSelectors: payload.missing.selectors.length,
    missingFields: payload.missing.fields.length,
    applied: applied.length,
  };
}

/* ---------------------------------------------------------------- 反代健康判定 */

/**
 * 反代探针判定。
 *
 *   200        → 通
 *   401/403    → 网关鉴权挡住了（没带 Key 时是正常的；带了 Key 就不正常）
 *   404        → 反代没挂 / 上游路径变了（**最危险**）
 *   5xx        → 上游或网关故障
 *   0          → 连不上
 */
export function judgeRelay({ status, hadKey = false, text = "" }) {
  if (status === 0) return { level: "unreachable", note: "连不上网关" };
  if (status === 200) return { level: "ok", note: "反代 200" };
  if (status === 401 || status === 403) {
    return hadKey
      ? { level: "auth-rejected", note: `带了 Key 还 ${status}：网关 Key 失效或反代鉴权写错了` }
      : { level: "ok-gated", note: `${status} = 鉴权门（没带 Key 时正常）` };
  }
  if (status === 404) return { level: "broken", note: "404：反代路由没挂、或上游路径改了" };
  if (status >= 500) return { level: "upstream-error", note: `HTTP ${status}：上游/网关故障` };
  if (status === 400) return { level: "ok", note: "400 = 参数问题，路由是通的" };
  return { level: "suspect", note: `HTTP ${status} ${String(text).slice(0, 80)}` };
}


/* ------------------------------------------------------- 注册机逆向登记表 */

/**
 * 每个注册机要盯什么。`kind: "registrar"` 的线会额外比对 selectors / fields。
 *
 * 设计原则和反代线一致：**只自动应用"加法"**（新端点、新选择器写进 overlay），
 * 消失的选择器/字段只报警 —— 因为它们意味着"向导改版"，需要人改流程。
 */
export const REGISTRAR_TARGETS = {
  aws: {
    kind: "registrar",
    home: "https://signin.aws.amazon.com/signup?request_type=register",
    // Next.js：入口 HTML 里带 chunk 列表
    bundleHint: /\/v2\/assets\/_next\/static\/chunks\/[^"'\s]+\.js/g,
    // 只关心注册相关的 chunk，避免把整站 5MB 都抓下来
    bundleFilter: /(signup|signup-confirm|pages\/signup|framework|main)/i,
    requiredFields: ["emailAddress", "accountName", "otp", "password", "metadata1", "captchaStatusToken"],
    requiredSelectors: [
      "[data-testid='collect-email-submit-button']",
      "[data-testid='verify-email-submit-button']",
    ],
    docs: "docs/AWS-SIGNUP.md",
  },
  apple: {
    kind: "registrar",
    home: "https://appleid.apple.com/sign-in",
    bundleHint: /https:\/\/appleid\.cdn-apple\.com\/[^"'\s]+\.js/g,
    bundleFilter: /(authService|home|signin)/i,
    requiredFields: ["accountName", "password", "verificationCode"],
    requiredSelectors: ["#account_name_text_field", "#password_text_field", "button#sign-in"],
    docs: "docs/APPLE-POOL.md",
  },
  jevai: {
    kind: "registrar",
    home: "https://jev-ai.org/settings/apikeys",
    // 这些线的锚点/字段还没人工登记，靠 rev-scan 观察到后自动补（见 requiredFieldsAuto）
    bundleHint: null,
    bundleFilter: null,
    requiredFields: [],
    requiredSelectors: [],
    autoRegistry: true,
    docs: "docs/JEVAI-POOL.md",
  },
  agnes: {
    kind: "registrar",
    home: "https://platform.agnes-ai.cn/login",
    // 这些线的锚点/字段还没人工登记，靠 rev-scan 观察到后自动补（见 requiredFieldsAuto）
    bundleHint: null,
    bundleFilter: null,
    requiredFields: [],
    requiredSelectors: [],
    autoRegistry: true,
    docs: "docs/AGNES-POOL.md",
  },
  cleverai: {
    kind: "registrar",
    // Firebase key 在 /login 的某个 chunk 里（首页 marketing 包不含），所以指到登录页
    home: "https://cleverai.app/login",
    // 这些线的锚点/字段还没人工登记，靠 rev-scan 观察到后自动补（见 requiredFieldsAuto）
    bundleHint: null,
    bundleFilter: null,
    requiredFields: [],
    requiredSelectors: [],
    autoRegistry: true,
    docs: "docs/CLEVERAI-POOL.md",
  },
  gabai: {
    kind: "registrar",
    home: "https://gab.ai/",
    // 这些线的锚点/字段还没人工登记，靠 rev-scan 观察到后自动补（见 requiredFieldsAuto）
    bundleHint: null,
    bundleFilter: null,
    requiredFields: [],
    requiredSelectors: [],
    autoRegistry: true,
    docs: "docs/GAB-POOL.md",
  },
  opencode: {
    kind: "registrar",
    home: "https://opencode.ai/zen",
    // 这些线的锚点/字段还没人工登记，靠 rev-scan 观察到后自动补（见 requiredFieldsAuto）
    bundleHint: null,
    bundleFilter: null,
    requiredFields: [],
    requiredSelectors: [],
    autoRegistry: true,
    docs: "docs/OPENCODE-ZEN-POOL.md",
  },
  requesty: {
    kind: "registrar",
    home: "https://app.requesty.ai/",
    // 这些线的锚点/字段还没人工登记，靠 rev-scan 观察到后自动补（见 requiredFieldsAuto）
    bundleHint: null,
    bundleFilter: null,
    requiredFields: [],
    requiredSelectors: [],
    autoRegistry: true,
    docs: "docs/REQUESTY-POOL.md",
  },
  unorouter: {
    kind: "registrar",
    home: "https://unorouter.com/token",
    // 这些线的锚点/字段还没人工登记，靠 rev-scan 观察到后自动补（见 requiredFieldsAuto）
    bundleHint: null,
    bundleFilter: null,
    requiredFields: [],
    requiredSelectors: [],
    autoRegistry: true,
    docs: "docs/UNOROUTER-POOL.md",
  },
  proxyscrape: {
    kind: "registrar",
    home: "https://dashboard.proxyscrape.com/v2/sign-up",
    // 这些线的锚点/字段还没人工登记，靠 rev-scan 观察到后自动补（见 requiredFieldsAuto）
    bundleHint: null,
    bundleFilter: null,
    requiredFields: [],
    requiredSelectors: [],
    autoRegistry: true,
    docs: "docs/PROXYSCRAPE-POOL.md",
  },
  amd: {
    kind: "registrar",
    home: "https://developer.amd.com.cn/",
    // 这些线的锚点/字段还没人工登记，靠 rev-scan 观察到后自动补（见 requiredFieldsAuto）
    bundleHint: null,
    bundleFilter: null,
    requiredFields: [],
    requiredSelectors: [],
    autoRegistry: true,
    docs: "docs/AMD-POOL.md",
  },
  giteeai: {
    kind: "registrar",
    home: "https://ai.gitee.com/",
    // 这些线的锚点/字段还没人工登记，靠 rev-scan 观察到后自动补（见 requiredFieldsAuto）
    bundleHint: null,
    bundleFilter: null,
    requiredFields: [],
    requiredSelectors: [],
    autoRegistry: true,
    docs: "docs/GITEEAI-POOL.md",
  },
  cerebras: {
    kind: "registrar",
    home: "https://cloud.cerebras.ai/",
    // 这些线的锚点/字段还没人工登记，靠 rev-scan 观察到后自动补（见 requiredFieldsAuto）
    bundleHint: null,
    bundleFilter: null,
    requiredFields: [],
    requiredSelectors: [],
    autoRegistry: true,
    docs: "docs/CEREBRAS-POOL.md",
  },
  pollinations: {
    kind: "registrar",
    home: "https://pollinations.ai/",
    // 这些线的锚点/字段还没人工登记，靠 rev-scan 观察到后自动补（见 requiredFieldsAuto）
    bundleHint: null,
    bundleFilter: null,
    requiredFields: [],
    requiredSelectors: [],
    autoRegistry: true,
    docs: "docs/POLLINATIONS-POOL.md",
  },
  // ---- 补齐剩下 5 条：让 20 条线都有逆向目标（providers 是多 provider 路由，无单站点） ----
  deepai: {
    kind: "registrar",
    home: "https://deepai.org/",
    bundleHint: null,
    bundleFilter: null,
    // DeepAI 走社交登录：要盯的是 desktop_auth 的端点与 OAuth provider 列表
    requiredFields: ["api_key", "state", "port", "code_challenge", "code_verifier"],
    requiredSelectors: [],
    autoRegistry: true,
    docs: "docs/DEEPAI-GOOGLE.md",
  },
  allmodels: {
    kind: "registrar",
    home: "https://dash.allmodels.io",
    bundleHint: null,
    bundleFilter: null,
    requiredFields: ["email", "password", "apiKey"],
    requiredSelectors: [],
    autoRegistry: true,
    docs: "docs/ALLMODELS-POOL.md",
  },
  poe: {
    kind: "registrar",
    home: "https://poe.com/",
    // 实测：poe.com 对所有请求返回 Cloudflare "Just a moment..."（Turnstile）
    // 数据中心 IP 过不去，必须住宅 IP 或 cf_clearance；扫描器会直接跳过并报明原因
    requiresBrowser: true,
    blockedBy: "cloudflare",
    bundleHint: null,
    bundleFilter: /(poe|main|app)/i,
    requiredFields: ["email", "password", "formkey"],
    requiredSelectors: [],
    autoRegistry: true,
    docs: "docs/POE-POOL.md",
  },
  kilo: {
    kind: "registrar",
    home: "https://kilo.ai/",
    bundleHint: null,
    bundleFilter: null,
    // Kilo 免费模型匿名可用，注册只在付费时需要
    requiredFields: ["models", "data", "id"],
    requiredSelectors: [],
    autoRegistry: true,
    docs: "docs/KILO-POOL.md",
  },
  providers: {
    kind: "router",
    home: "",
    bundleHint: null,
    bundleFilter: null,
    requiredFields: [],
    requiredSelectors: [],
    autoRegistry: false,
    docs: "docs/PROVIDERS.md",
    note: "多 provider 路由线，没有单一站点可抓；逆向跟随各 provider 自己的线",
  },
  quickwork: {
    kind: "session",
    home: "",            // 本地 Electron 应用，没有可抓的站点
    bundleHint: null,
    bundleFilter: null,
    requiredFields: [],
    requiredSelectors: [],
    docs: "docs/QUICKWORK-REVERSE.md",
    note: "本地 asar，靠 app-update.yml 的版本号判断是否变版（见 rev-watch 的 localProbe）",
  },
};

/**
 * 注册机专用动作：把"契约字段/锚点"缺失单独报出来，并给出人可执行的修法。
 */
export function planRegistrarActions(diff, { line = "", spec = null } = {}) {
  const actions = [];
  const required = spec?.requiredFields ?? [];
  const requiredSelectors = spec?.requiredSelectors ?? [];
  const missingFields = required.filter((field) => (diff.fields?.removed ?? []).includes(field));
  const missingSelectors = requiredSelectors.filter((sel) => (diff.selectors?.removed ?? []).includes(sel));

  for (const field of missingFields) {
    actions.push({
      kind: "registrar-field-gone",
      auto: false,
      line,
      field,
      reason: `注册协议字段 ${field} 从上游 bundle 消失 —— 提交体要跟着改`,
      docs: spec?.docs ?? "",
    });
  }
  for (const selector of missingSelectors) {
    actions.push({
      kind: "registrar-selector-gone",
      auto: false,
      line,
      selector,
      reason: `向导锚点 ${selector} 消失 —— 浏览器腿会点不到，需要重新抓 DOM`,
      docs: spec?.docs ?? "",
    });
  }
  if (diff.apis?.added?.length) {
    actions.push({
      kind: "registrar-endpoint-candidate",
      auto: true,
      line,
      endpoints: diff.apis.added.slice(0, 12),
      reason: "上游新增注册/确认端点：写进 overlay 作为候选，worker 优先试",
    });
  }
  const healthy = !missingFields.length && !missingSelectors.length;
  return { line, healthy, actions };
}

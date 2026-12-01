// 每条线能用什么邮箱：域名邮箱 / Gmail / iCloud / Outlook。
//
// 为什么单开一张表：邮箱不是"配一个就全能用"。有的线明确拒绝 Gmail，
// 有的线必须走 Google/Apple 社交登录（等于必须有 Gmail 或 Apple ID），
// 还有的线虽然收域名邮箱但会拒一次性地址。
//
// 结论都来自实测（各线 docs 与注册机代码里的错误分支），不是猜的。
//
// 字段：
//   accepts        这个邮箱类型能不能用来注册
//   preferred      推荐用哪种（最稳、成功率最高）
//   needsPhone     注册过程是否必须手机号（没有短信供应商就到不了可用状态）
//   note           一句话说明坑在哪
//   docs           出处

export const MAIL_KINDS = {
  domain: "自有域 catch-all（IMAP 收信）",
  gmail: "Gmail / Google 账号",
  icloud: "iCloud / Apple ID",
  outlook: "Outlook / Hotmail",
  none: "不需要邮箱",
};

/**
 * accepts 取值：
 *   "ok"      可以用
 *   "blocked" 明确被拒（有实测证据）
 *   "unknown" 没验证过
 *   "n/a"     这条线不需要邮箱
 */
export const LINE_MAIL_POLICY = {
  agnes: {
    accepts: { domain: "ok", gmail: "ok", icloud: "ok", outlook: "ok" },
    preferred: "domain",
    needsPhone: false,
    note: "只要邮箱验证码；一次性邮箱容易被频率限制，自有域最稳。",
    docs: "docs/AGNES-POOL.md",
  },
  kilo: {
    accepts: { domain: "ok", gmail: "ok", icloud: "ok", outlook: "ok" },
    preferred: "domain",
    needsPhone: false,
    note: "免费模型匿名可用，根本不用注册；要付费档才需要账号（支持邮箱/Google/GitHub）。",
    docs: "docs/KILO-POOL.md",
  },
  oneai: {
    accepts: { domain: "ok", gmail: "ok", icloud: "ok", outlook: "ok" },
    preferred: "domain",
    needsPhone: false,
    note: "一次性邮箱大概率被拒（同类站点实测），必须自有域 catch-all。",
    docs: "docs/ONEAI-POOL.md",
  },
  quadcode: {
    accepts: { domain: "ok", gmail: "ok", icloud: "ok", outlook: "ok" },
    preferred: "domain",
    needsPhone: false,
    note: "邮箱 + Turnstile；域名邮箱没问题。",
    docs: "docs/QUADCODE-POOL.md",
  },
  cerebras: {
    accepts: { domain: "ok", gmail: "ok", icloud: "ok", outlook: "ok" },
    preferred: "domain",
    needsPhone: false,
    note: "邮箱 + 验证信。",
    docs: "docs/CEREBRAS-POOL.md",
  },
  "opencode-zen": {
    accepts: { domain: "ok", gmail: "ok", icloud: "ok", outlook: "ok" },
    preferred: "domain",
    needsPhone: false,
    note: "邮箱 + 验证信。",
    docs: "docs/OPENCODE-ZEN-POOL.md",
  },
  requesty: {
    accepts: { domain: "ok", gmail: "ok", icloud: "ok", outlook: "ok" },
    preferred: "domain",
    needsPhone: false,
    note: "邮箱 + 验证信。",
    docs: "docs/REQUESTY-POOL.md",
  },
  unorouter: {
    accepts: { domain: "ok", gmail: "ok", icloud: "ok", outlook: "ok" },
    preferred: "domain",
    needsPhone: false,
    note: "邮箱 / Discord / GitHub 三选一。",
    docs: "docs/UNOROUTER-POOL.md",
  },
  giteeai: {
    accepts: { domain: "blocked", gmail: "blocked", icloud: "blocked", outlook: "blocked" },
    preferred: "none",
    needsPhone: true,
    note: "没有自动注册：Gitee 注册要实名手机号，只能用已有账号的 token 导入。",
    docs: "docs/GITEEAI-POOL.md",
  },
  pollinations: {
    accepts: { domain: "n/a", gmail: "n/a", icloud: "n/a", outlook: "n/a" },
    preferred: "none",
    needsPhone: false,
    note: "匿名线，按 IP 限速，不需要任何邮箱。",
    docs: "docs/POLLINATIONS-POOL.md",
  },
  cleverai: {
    accepts: { domain: "ok", gmail: "ok", icloud: "ok", outlook: "ok" },
    preferred: "domain",
    needsPhone: false,
    note: "Firebase 鉴权；要有 App Check，邮箱本身不挑。",
    docs: "docs/CLEVERAI-POOL.md",
  },
  gabai: {
    accepts: { domain: "ok", gmail: "ok", icloud: "ok", outlook: "ok" },
    preferred: "domain",
    needsPhone: false,
    note: "浏览器注册；多轮工具调用要粘同一个账号（session affinity）。",
    docs: "docs/GABAI-POOL.md",
  },
  jevai: {
    accepts: { domain: "ok", gmail: "ok", icloud: "ok", outlook: "ok" },
    preferred: "domain",
    needsPhone: false,
    note: "Better Auth；一次性/占位邮箱直接被拒，自有域可以。",
    docs: "docs/JEVAI-POOL.md",
  },
  allmodels: {
    accepts: { domain: "ok", gmail: "blocked", icloud: "ok", outlook: "ok" },
    preferred: "domain",
    needsPhone: false,
    note: "**明确拒绝 gmail.com / googlemail.com**（客户端先拦，服务端也拒）。必须自有域。",
    docs: "docs/ALLMODELS-POOL.md",
  },
  poe: {
    accepts: { domain: "ok", gmail: "ok", icloud: "ok", outlook: "ok" },
    preferred: "domain",
    needsPhone: true,
    note: "邮箱验证后还要绑手机；没有短信供应商只能停在 email_verified。",
    docs: "docs/POE-POOL.md",
  },
  proxyscrape: {
    accepts: { domain: "ok", gmail: "ok", icloud: "ok", outlook: "ok" },
    preferred: "domain",
    needsPhone: false,
    note: "只是注册个账号拿代理额度，邮箱不挑。",
    docs: "docs/PROXYSCRAPE-POOL.md",
  },
  deepai: {
    accepts: { domain: "blocked", gmail: "ok", icloud: "ok", outlook: "blocked" },
    preferred: "gmail",
    needsPhone: true,
    note: "只认 Google / Apple 社交登录，邮箱注册的号一律 social_login_required。域名邮箱只能先注册成 Google Workspace 账号。",
    docs: "docs/DEEPAI-GOOGLE.md",
  },
  amd: {
    accepts: { domain: "ok", gmail: "ok", icloud: "ok", outlook: "ok" },
    preferred: "domain",
    needsPhone: false,
    note: "AMD 开发者账号，邮箱注册；换 GPU 小时要 Devpoints。",
    docs: "docs/AMD-POOL.md",
  },
  quickwork: {
    accepts: { domain: "n/a", gmail: "n/a", icloud: "n/a", outlook: "n/a" },
    preferred: "none",
    needsPhone: false,
    note: "会话中继，没有注册流程；账号来自已登录的桌面端。",
    docs: "docs/QUICKWORK-REVERSE.md",
  },
  aws: {
    accepts: { domain: "ok", gmail: "ok", icloud: "ok", outlook: "ok" },
    preferred: "icloud",
    needsPhone: true,
    note: "iCloud / duck.com / 自有域 catch-all 都行；卡点在 AWS WAF + 手机验证，一个号一次。",
    docs: "docs/AWS-SIGNUP.md",
  },
  apple: {
    accepts: { domain: "ok", gmail: "ok", icloud: "ok", outlook: "ok" },
    preferred: "icloud",
    needsPhone: true,
    note: "Apple ID 可以用任意邮箱注册，但必须绑手机 + TOTP；@icloud.com 要单独开通 iCloud 邮箱。",
    docs: "docs/APPLE-POOL.md",
  },
};

/** 统计：多少条线只认社交账号、多少条拒绝 Gmail。 */
export function mailPolicySummary() {
  const rows = Object.entries(LINE_MAIL_POLICY).map(([id, policy]) => ({ id, ...policy }));
  return {
    total: rows.length,
    domainOnly: rows.filter((row) => row.accepts.domain === "ok" && row.accepts.gmail === "blocked").map((row) => row.id),
    socialOnly: rows.filter((row) => row.accepts.domain === "blocked" && row.accepts.gmail === "ok").map((row) => row.id),
    needsPhone: rows.filter((row) => row.needsPhone).map((row) => row.id),
    noMail: rows.filter((row) => row.accepts.domain === "n/a").map((row) => row.id),
    rows,
  };
}

/** 给 readiness 用：这条线用当前邮箱配置能不能跑。 */
export function mailFitsLine(lineId, provider) {
  const policy = LINE_MAIL_POLICY[lineId];
  if (!policy) return { fits: true, reason: "未登记邮箱策略" };
  if (policy.accepts.domain === "n/a") return { fits: true, reason: "这条线不需要邮箱" };
  // provider: imap | outlook | cloudflare | duckmail | manual
  const kind = provider === "outlook" ? "outlook" : provider === "imap" || provider === "cloudflare" || provider === "duckmail" ? "domain" : "unknown";
  const verdict = policy.accepts[kind] ?? "unknown";
  if (verdict === "blocked") {
    return { fits: false, reason: `这条线不接受${MAIL_KINDS[kind] ?? kind}：${policy.note}` };
  }
  return { fits: true, reason: policy.note };
}

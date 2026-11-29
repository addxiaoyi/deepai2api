// 注册机账号池（aws / apple / 未来的 chatgpt、grok）。
//
// 注册机与反代线的区别：
//   * 反代线的池存"能直接调用的 Key"；
//   * 注册机的池存"注册出来的账号"（邮箱+密码+2FA/指纹+产出的凭据），
//     后续由别的 worker 拿去登录/换 Key。
//
// 所以这里用同一个 LinePool 存储引擎，但 schema 独立：
//   dcg.registrar/aws@1    {email, password, phone, totp?, metadata1?, captchaToken?}
//   dcg.registrar/apple@1  {email, password, totp_secret, api_key?}
import { LinePool, defineLine, maskAccount } from "./openai-lines.mjs";

export const REGISTRAR_SPECS = {
  aws: {
    id: "aws",
    name: "AWS 账号注册机",
    kind: "registrar",
    schema: "dcg.registrar/aws@1",
    baseUrl: "https://signin.aws.amazon.com",
    apiBase: "https://signin.aws.amazon.com",
    keyPrefix: "",
    models: [],
    envPrefix: "AWS_",
    pyModule: "aws_reg",
    toolDir: "tools/aws-reg",
    docs: ["docs/AWS-SIGNUP.md"],
    note: "signup 协议 + 浏览器向导；需要邮箱 OTP + AMS 验证码 + 手机",
  },
  apple: {
    id: "apple",
    name: "Apple ID / iCloud",
    kind: "registrar",
    schema: "dcg.registrar/apple@1",
    baseUrl: "https://appleid.apple.com",
    apiBase: "https://appleid.apple.com",
    keyPrefix: "",
    models: [],
    envPrefix: "APPLE_",
    pyModule: "apple_reg",
    toolDir: "tools/apple-reg",
    docs: ["docs/APPLE-POOL.md"],
    note: "Apple ID 登录（含 TOTP 2FA）→ desktop_auth PKCE → DeepAI Key",
  },
};

export const REGISTRAR_IDS = Object.keys(REGISTRAR_SPECS);

/** 每条线的 defineLine 规格（供 LinePool 用）。 */
export const registrarLine = (id) => {
  const spec = REGISTRAR_SPECS[id];
  if (!spec) throw new Error(`未知注册机：${id}（可选：${REGISTRAR_IDS.join(", ")}）`);
  return defineLine(spec);
};

export const registrarPoolAt = (id, dataDir, options = {}) =>
  LinePool.at(registrarLine(id), dataDir, options);

/** 池概览：多少号、多少已出凭据、多少失败。 */
export function registrarSummary(pool) {
  const rows = pool.accounts ?? [];
  const withKey = rows.filter((row) => row.apiKey).length;
  const healthy = rows.filter((row) => row.healthy !== false).length;
  return {
    accounts: rows.length,
    withKey,
    healthy,
    failed: rows.length - healthy,
  };
}

/**
 * 注册机账号的脱敏视图。
 *
 * 特意**不返回** password / totp_secret / metadata1 的完整值：
 * 这些是注册成果，只给面板看"有没有"，真要导出走 /pool/export。
 */
export function maskRegistrarAccount(account) {
  const email = String(account.email ?? "");
  const local = email.split("@")[0] ?? "";
  return {
    id: account.id,
    email: local ? `${local.slice(0, 3)}***@${email.split("@")[1] ?? ""}` : "",
    label: account.name || local || "account",
    region: account.region ?? "",
    hasPassword: Boolean(account.password),
    hasTotp: Boolean(account.totp_secret ?? account.totpSecret),
    hasPhone: Boolean(account.phone),
    hasMetadata: Boolean(account.metadata1 ?? account.metadata),
    hasCredential: Boolean(account.apiKey),
    healthy: account.healthy !== false,
    status: account.status ?? "active",
    lastError: account.lastError ?? null,
    createdAt: account.createdAt ?? "",
  };
}

export { maskAccount };

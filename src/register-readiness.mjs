// 注册前置条件检查：一条线到底能不能跑注册，缺哪一样。
//
// 背景：21 条线里 20 条一个账号都没有。面板上只有一个「开始注册」按钮，
// 点下去失败，但没人知道是缺邮箱、缺验证码、还是注册机本身没装。
//
// 这个模块把"能不能注册"拆成三个可判定的条件：
//   1. 注册机工具在不在（tools/<id>-reg/<module>/cli.py）
//   2. 邮箱通道通不通（data/mailhub.json 或 LINE_IMAP_* 环境变量）
//   3. 验证码能不能解（本地 captcha-solver 或云端 provider key）
//
// 只做**本地可判定**的检查，不去真连上游（那属于执行阶段）。

import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { readSmsConfig } from "./smshub.mjs";
import { LINE_MAIL_POLICY } from "./line-mail.mjs";

/** 邮箱配置：优先 data/mailhub.json，其次 LINE_IMAP_* 环境变量。 */
export function readMailConfig(repoRoot) {
  const path = join(repoRoot, "data", "mailhub.json");
  let file = null;
  if (existsSync(path)) {
    try {
      file = JSON.parse(readFileSync(path, "utf8"));
    } catch {
      file = null;
    }
  }

  const provider = String(file?.provider ?? (process.env.LINE_IMAP_HOST ? "imap" : "")).trim();
  const host = String(file?.host ?? file?.imap_host ?? process.env.LINE_IMAP_HOST ?? "").trim();
  const user = String(file?.user ?? file?.imap_user ?? process.env.LINE_IMAP_USER ?? "").trim();
  const password = String(file?.password ?? file?.imap_password ?? process.env.LINE_IMAP_PASSWORD ?? "").trim();
  const domain = String(file?.domain ?? process.env.LINE_MAIL_DOMAIN ?? "").trim();

  const configured =
    provider === "imap"
      ? Boolean(host && user && password)
      : provider === "outlook"
        ? Boolean(file?.accounts_file && existsSync(String(file.accounts_file)))
        : provider === "cloudflare" || provider === "duckmail"
          ? Boolean(file?.base)
          : false;

  const base = String(file?.base ?? "").trim();
  // 指向本机的一定是占位服务，不能真收信
  const mock = /^https?:\/\/(127\.0\.0\.1|localhost)(:|\/|$)/i.test(base) || /^https?:\/\/(127\.0\.0\.1|localhost)(:|\/|$)/i.test(host);

  return {
    path,
    present: existsSync(path),
    provider: provider || null,
    domain: domain || null,
    configured,
    mock,
    // 只回显"有没有配"，绝不把密码写进响应
    detail: {
      host: host || null,
      base: base || null,
      user: user ? `${user.slice(0, 2)}***` : null,
      hasPassword: Boolean(password),
    },
  };
}

/** 验证码配置：本地 solver + 云端 provider。 */
export function readCaptchaConfig(repoRoot) {
  const path = join(repoRoot, "data", "captchahub.json");
  let file = null;
  if (existsSync(path)) {
    try {
      file = JSON.parse(readFileSync(path, "utf8"));
    } catch {
      file = null;
    }
  }

  const localUrl = String(file?.solverUrl ?? process.env.CAPTCHA_SOLVER_URL ?? "http://127.0.0.1:5000");
  const cloud = file?.providers ?? {};
  const enabled = Object.entries(cloud)
    .filter(([, value]) => value && (value.key || value.token))
    .map(([name]) => name);

  const mock = /^https?:\/\/(127\.0\.0\.1|localhost)(:|\/|$)/i.test(localUrl);

  return {
    path,
    present: existsSync(path),
    solverUrl: localUrl,
    cloudProviders: enabled,
    mock,
    // 只要有云端 key 就算能解；本地 solver 是否在线要真连，放 probe 里做
    configured: enabled.length > 0,
  };
}

/** 注册机工具是否就位（和 openai-lines.mjs 的 toolDir 规则保持一致）。 */
export function checkRegistrarTool(repoRoot, line) {
  const dir = process.env[`${line.envPrefix ?? ""}REGISTER_DIR`] || join(repoRoot, "tools", `${line.id}-reg`);
  const module = line.pyModule ?? `${String(line.id).replace(/-/g, "_")}_reg`;
  const cli = join(dir, module, "cli.py");
  return {
    dir,
    module,
    present: existsSync(cli),
  };
}

/**
 * 一条线的注册就绪度。
 *
 * @returns {{ ready: boolean, blockers: string[], checks: object }}
 */
export function readinessFor(repoRoot, line, mail, captcha, sms = null) {
  const tool = checkRegistrarTool(repoRoot, line);
  const type = line.registrarType ?? "protocol";

  const blockers = [];

  if (type === "none" || type === "external") {
    // 不需要注册机：这条线天然"就绪"（只是没有账号可加）
    return {
      ready: true,
      blockers: [],
      checks: { tool: { present: false, skipped: true }, mail: { skipped: true }, captcha: { skipped: true } },
    };
  }

  if (!tool.present) blockers.push(`注册机未安装（缺 ${tool.dir}/${tool.module}/cli.py）`);
  if (!mail.configured) blockers.push("邮箱通道未配置（data/mailhub.json）");
  if (!captcha.configured) blockers.push("验证码未配置（data/captchahub.json 或本地 solver）");

  // 必须手机号的线：没配短信通道就到不了可用状态。
  // 这里的文案要能直接照着做 —— 只说"未配置"没用，要告诉人去哪配。
  const needsPhone = LINE_MAIL_POLICY[line.id]?.needsPhone === true;
  if (needsPhone && sms && !sms.configured) {
    blockers.push(
      "需要手机号，但短信通道未配置 —— 到「注册机 → 设置 → 短信通道」选 1024sms 并填 API 密钥" +
        "（data/smshub.json），或先用 --sms-provider manual 手工给号",
    );
  }

  return {
    ready: blockers.length === 0,
    blockers,
    checks: {
      tool,
      mail: { configured: mail.configured, provider: mail.provider },
      captcha: { configured: captcha.configured, cloudProviders: captcha.cloudProviders, solverUrl: captcha.solverUrl },
      sms: {
        needed: needsPhone,
        configured: sms?.configured === true,
        provider: sms?.provider ?? null,
      },
    },
  };
}

/** 全量：给 /api/admin/register/readiness 用。 */
export function readinessReport(repoRoot, lines) {
  const mail = readMailConfig(repoRoot);
  const captcha = readCaptchaConfig(repoRoot);
  const sms = readSmsConfig(repoRoot);
  const rows = lines.map((line) => {
    const row = readinessFor(repoRoot, line, mail, captcha, sms);
    return { id: line.id, name: line.name, registrarType: line.registrarType ?? "protocol", ...row };
  });
  return {
    mail,
    captcha,
    sms,
    ready: rows.filter((row) => row.ready).length,
    total: rows.length,
    lines: rows,
  };
}

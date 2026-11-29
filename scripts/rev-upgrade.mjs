// 逆向升级看板：每条线"逆向是否跟上了"，并给出下一步动作。
//
// 与 rev-scan 的分工：
//   rev-scan  → 去抓、去写快照/overlay（有网络、慢）
//   rev-upgrade → 只读本地状态，回答"哪条线该升级了、worker 有没有接"（快，适合 cron/CI）
//
// 用法：
//   node scripts/rev-upgrade.mjs            # 表格
//   node scripts/rev-upgrade.mjs --json     # 机器可读
//   node scripts/rev-upgrade.mjs --strict   # 有缺口就 exit 1（CI 用）
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { join, resolve } from "node:path";

import { REGISTRAR_TARGETS, readOverlay, readSnapshot } from "../src/introspect.mjs";

const args = process.argv.slice(2);
const pick = (name, fallback = "") => {
  const index = args.indexOf(name);
  return index >= 0 ? (args[index + 1] ?? "") : fallback;
};
const has = (name) => args.includes(name);

const dataDir = resolve(pick("--data", "data"));
const JSON_OUT = has("--json");
const STRICT = has("--strict");
const STALE_DAYS = Number(pick("--stale-days", "7"));

// ---- 终端美化：尊重 NO_COLOR / --no-color / 非 TTY ----
const NO_COLOR = process.env.NO_COLOR !== undefined || has("--no-color") || !process.stdout.isTTY;
const paint = (code) => (text) => (NO_COLOR ? String(text) : `\u001b[${code}m${text}\u001b[0m`);
const dim = paint("2");
const bold = paint("1");
const green = paint("32");
const red = paint("31");
const yellow = paint("33");
const cyan = paint("36");
const rule = (width = 92) => dim("─".repeat(width));

/** worker 目录里有没有"读 overlay / 用统一层"的痕迹。 */
function workerConsumers(line) {
  const tools = existsSync("tools") ? readdirSync("tools", { withFileTypes: true }).filter((e) => e.isDirectory()).map((e) => e.name) : [];
  const head = line.split("-")[0];
  // 目录名不一定等于线 id（如 opencode → opencode-zen-reg），按前缀匹配
  const candidates = [
    `tools/${line}-reg`,
    `tools/${line}`,
    ...tools.filter((name) => name === `${head}-reg` || name.startsWith(`${head}-`)).map((name) => `tools/${name}`),
  ];
  const dir = candidates.find((path) => existsSync(path));
  if (!dir) return { dir: "", consumes: false, hints: [] };
  const hints = [];
  const walk = (path, depth = 0) => {
    if (depth > 3) return;
    for (const entry of readdirSync(path, { withFileTypes: true })) {
      const full = join(path, entry.name);
      if (entry.isDirectory()) {
        if (["__pycache__", "node_modules", "tests"].includes(entry.name)) continue;
        walk(full, depth + 1);
        continue;
      }
      if (!entry.name.endsWith(".py")) continue;
      const text = readFileSync(full, "utf8");
      for (const marker of ["revcache", "Overlay(", "captchahub", "mailhub", "overlay", "linekit"]) {
        if (text.includes(marker)) hints.push(`${entry.name}:${marker}`);
      }
    }
  };
  walk(dir);
  const files = existsSync(dir) ? readdirSync(dir, { recursive: true }).map(String) : [];
  const hasBrowser = files.some((name) => name.endsWith("browser.py"));
  const hasProtocol = files.some((name) => name.endsWith("protocol.py"));
  return {
    dir,
    consumes: hints.length > 0,
    hints: [...new Set(hints)].slice(0, 4),
    mode: hasBrowser && !hasProtocol ? "browser" : "protocol",
  };
}

/** 这条线到底适不适用 overlay：session/router/匿名线不适用。 */
function applicability(line, spec, consumer) {
  if (spec.blockedBy) {
    return { applicable: false, reason: `被 ${spec.blockedBy} 拦截：需住宅 IP / clearance cookie` };
  }
  if (!spec.home) return { applicable: false, reason: "没有可抓的站点" };
  if (line === "quickwork") return { applicable: false, reason: "本地 Electron 会话，无站点" };
  if (line === "providers") return { applicable: false, reason: "多 provider 路由线" };
  if (line === "kilo") return { applicable: false, reason: "免费模型匿名，注册只在付费时偶发" };
  if (consumer.mode === "browser") {
    return { applicable: true, mode: "selectors", reason: "浏览器线：能吃 overlay 的 selectors（待接）" };
  }
  // cleverai 是 Firebase 固定路径、poe 是 GraphQL 模板哈希：overlay 无对应信号
  const fixed = ["cleverai", "poe"];
  if (fixed.includes(line) && !consumer.consumes) {
    return { applicable: false, reason: "固定端点 + 内联选择器，需重构后才可接" };
  }
  return { applicable: true, mode: "endpoints", reason: "协议线：能吃 overlay 的 endpoints" };
}

const ageDays = (iso) => {
  if (!iso) return null;
  const time = Date.parse(iso);
  if (Number.isNaN(time)) return null;
  return (Date.now() - time) / 86400000;
};

const rows = [];
const lines = Object.keys(REGISTRAR_TARGETS).sort();

for (const line of lines) {
  const spec = REGISTRAR_TARGETS[line];
  const snapshot = readSnapshot(dataDir, line);
  const overlay = readOverlay(dataDir, line);
  const consumer = workerConsumers(line);

  const snapAge = ageDays(snapshot?.at);
  const overlayAge = ageDays(overlay?.updatedAt);
  const fields = overlay?.fields ?? [];
  const selectors = overlay?.selectors ?? [];
  const missingFields = overlay?.missing?.fields ?? [];
  const missingSelectors = overlay?.missing?.selectors ?? [];

  const absentRequired = (spec.requiredFields ?? []).filter(
    (field) => !fields.includes(field) && !missingFields.includes(field),
  );
  const goneRequired = (spec.requiredFields ?? []).filter((field) => missingFields.includes(field));
  const goneSelectors = (spec.requiredSelectors ?? []).filter((sel) => missingSelectors.includes(sel));

  const scope = applicability(line, spec, consumer);
  const issues = [];
  if (!spec.home && spec.autoRegistry !== false) issues.push("没有 home，无法抓取");
  if (spec.home && !snapshot) issues.push("从没扫过（缺快照）");
  if (spec.home && snapshot && snapAge !== null && snapAge > STALE_DAYS) issues.push(`快照 ${snapAge.toFixed(0)} 天未更新`);
  if (spec.home && !overlay) issues.push("没有 overlay（worker 拿不到锚点）");
  if (goneRequired.length) issues.push(`契约字段消失：${goneRequired.join(", ")}`);
  if (goneSelectors.length) issues.push(`契约锚点消失：${goneSelectors.length} 个`);
  if (!consumer.dir) issues.push("找不到 worker 目录");
  else if (!consumer.consumes && scope.applicable) issues.push(`worker 未接 overlay（${scope.mode}）`);

  let action = "保持";
  if (!snapshot && spec.home) action = `node scripts/rev-scan.mjs --line ${line} --write --init`;
  else if (goneRequired.length || goneSelectors.length) action = `人工核对 ${spec.docs ?? ""}`;
  else if (!consumer.consumes) action = `给 ${consumer.dir || "worker"} 接 revcache.Overlay`;
  else if (snapAge !== null && snapAge > STALE_DAYS) action = "等下一轮 rev-watch";

  rows.push({
    line,
    kind: spec.kind ?? "",
    scope: scope.applicable ? scope.mode : "n/a",
    scopeReason: scope.reason,
    home: spec.home ?? "",
    snapshotAge: snapAge === null ? null : Number(snapAge.toFixed(1)),
    overlayAge: overlayAge === null ? null : Number(overlayAge.toFixed(1)),
    fields: fields.length,
    selectors: selectors.length,
    absentRequired: absentRequired.length,
    goneRequired: goneRequired.length,
    goneSelectors: goneSelectors.length,
    consumes: consumer.consumes,
    consumerDir: consumer.dir,
    hints: consumer.hints,
    issues,
    action,
    ok: scope.applicable ? issues.length === 0 : true,
  });
}

const summary = {
  total: rows.length,
  applicable: rows.filter((row) => row.scope !== "n/a").length,
  notApplicable: rows.filter((row) => row.scope === "n/a").length,
  ok: rows.filter((row) => row.ok).length,
  // 注意：snapshotAge 为 0（今天刚扫过）不算待首扫，只有 null 才算
  needsScan: rows.filter((row) => row.snapshotAge === null && row.home && row.scope !== "n/a").length,
  contractBroken: rows.filter((row) => row.goneRequired > 0 || row.goneSelectors > 0).length,
  noConsumer: rows.filter((row) => !row.consumes && row.scope !== "n/a").length,
};

if (JSON_OUT) {
  process.stdout.write(JSON.stringify({ summary, rows }, null, 2) + "\n");
} else {
  const pad = (value, width) => String(value ?? "").padEnd(width);
  const padL = (value, width) => String(value ?? "").padStart(width);

  process.stdout.write("\n" + bold(cyan("逆向升级看板")) + dim(`　${new Date().toISOString().slice(0, 16)}　data=${dataDir}`) + "\n");
  process.stdout.write(rule(96) + "\n");
  process.stdout.write(
    dim(
      pad("线", 14) + pad("kind", 10) + pad("范围", 11) + padL("快照天", 8) + padL("字段", 6) + padL("锚点", 6) + pad("  接 overlay", 13),
    ) + dim("状态") + "\n",
  );
  process.stdout.write(rule(96) + "\n");

  for (const row of rows) {
    const scope =
      row.scope === "n/a" ? dim(pad(row.scopeReason?.startsWith("被 ") ? "⚠ 被拦" : row.scope, 11)) : pad(row.scope, 11);
    const age = row.snapshotAge === null ? dim(padL("—", 8)) : padL(row.snapshotAge.toFixed(0), 8);
    const overlayMark = row.scope === "n/a" ? dim(pad("  —", 13)) : row.consumes ? green(pad("  ✓ 已接", 13)) : red(pad("  ✗ 未接", 13));
    const status = row.ok ? green("✓ 达标") : yellow("! " + row.issues[0]?.slice(0, 40));
    process.stdout.write(
      pad(row.line, 14) + dim(pad(row.kind, 10)) + scope + age + padL(row.fields, 6) + padL(row.selectors, 6) + overlayMark + status + "\n",
    );
  }

  process.stdout.write(rule(96) + "\n");
  const rate = summary.applicable ? Math.round((summary.ok / summary.total) * 100) : 100;
  const headline = summary.ok === summary.total ? green("全部达标") : yellow(`${summary.total - summary.ok} 条待处理`);
  process.stdout.write(
    `\n${bold("合计")} ${bold(summary.total)} 条　` +
      `适用 ${cyan(summary.applicable)}　不适用 ${dim(summary.notApplicable)}　` +
      `达标 ${green(summary.ok)}　待首扫 ${summary.needsScan ? yellow(summary.needsScan) : "0"}　` +
      `契约破坏 ${summary.contractBroken ? red(summary.contractBroken) : "0"}　` +
      `未接 ${summary.noConsumer ? red(summary.noConsumer) : "0"}　` +
      dim(`(${rate}%)`) +
      "\n" +
      `状态　${headline}\n`,
  );

  const todo = rows.filter((row) => !row.ok);
  if (todo.length) {
    process.stdout.write("\n" + bold("下一步") + "\n");
    for (const row of todo.slice(0, 12)) {
      process.stdout.write(`  ${yellow("·")} ${bold(pad(row.line, 14))} ${row.action}\n`);
    }
  } else {
    process.stdout.write(dim("  没有待处理项：所有注册机都跟上了上游。\n"));
  }
  process.stdout.write("\n");
}

if (STRICT && rows.some((row) => !row.ok)) process.exit(1);
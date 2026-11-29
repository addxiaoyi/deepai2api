// 注册机全景扫描：对 REGISTRAR_TARGETS 里的每条线抓一次，落快照 + overlay + 汇总登记表。
//
// 和 rev-watch 的区别：
//   * rev-watch 盯"反代是否断了"（接口/sitekey/header + 探针）
//   * rev-scan 盯"注册向导是否还能自动化"（DOM 锚点 + 协议字段），并且**自动发现**契约
//
// 用法：
//   node scripts/rev-scan.mjs                 # 全扫，打印汇总
//   node scripts/rev-scan.mjs --line jevai    # 只扫一条
//   node scripts/rev-scan.mjs --write         # 落盘 data/introspect/*.json
//   node scripts/rev-scan.mjs --init          # 用观察结果生成 suggested 契约（不写代码）
import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";

import {
  REGISTRAR_TARGETS,
  applyActions,
  assessSnapshot,
  diffSnapshots,
  extractSignals,
  makeSnapshot,
  mergeSignals,
  planRegistrarActions,
  readSnapshot,
  writeDrift,
  writeSnapshot,
} from "../src/introspect.mjs";

const UA =
  "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";

const args = process.argv.slice(2);
const pick = (name, fallback = "") => {
  const index = args.indexOf(name);
  return index >= 0 ? (args[index + 1] ?? "") : fallback;
};
const has = (name) => args.includes(name);

const dataDir = resolve(pick("--data", "data"));
const only = pick("--line", "");
const WRITE = has("--write");
const INIT = has("--init");
const MAX_BUNDLES = Number(pick("--bundles", "40"));
const USE_BROWSER = has("--browser");
const JSON_OUT = has("--json");

async function fetchText(url, timeoutMs = 20000) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(url, {
      headers: { "User-Agent": UA, Accept: "text/html,application/javascript,*/*" },
      signal: controller.signal,
      redirect: "follow",
    });
    const text = await response.text();
    return { url, status: response.status, text };
  } catch (error) {
    return { url, status: 0, text: "", error: String(error?.message ?? error).slice(0, 120) };
  } finally {
    clearTimeout(timer);
  }
}

function bundleUrls(html, base, spec) {
  const raw = spec?.bundleHint
    ? [...String(html ?? "").matchAll(spec.bundleHint)].map((m) => m[0])
    : [...String(html ?? "").matchAll(/(?:src|href)="([^"]+\.js[^"]*)"/g)].map((m) => m[1]);
  const filtered = spec?.bundleFilter ? raw.filter((url) => spec.bundleFilter.test(url)) : raw;
  const resolved = filtered.map((url) => {
    try {
      return url.startsWith("http") ? url : new URL(url, base).href;
    } catch {
      return url;
    }
  });
  return [...new Set(resolved)].slice(0, MAX_BUNDLES);
}

/**
 * 浏览器腿：poe 这类站点对纯 HTTP 返回 403，且内容全在客户端渲染。
 * 用系统 Chrome 打开页面，收集 `<script src>` 再用 context.request 拉取源码。
 */
async function observeWithBrowser(spec) {
  // Node 侧没有 playwright：调 Python 助手（仓库里已装 playwright）
  const { execFileSync } = await import("node:child_process");
  const helper = resolve("tools/revscan-browser/scan.py");
  const args = [
    helper,
    "--url",
    spec.home,
    "--bundles",
    String(MAX_BUNDLES),
    "--max-bytes",
    "400000",
  ];
  if (spec.bundleFilter) args.push("--filter", String(spec.bundleFilter.source ?? spec.bundleFilter));
  const raw = execFileSync(process.env.PYTHON || "python", args, {
    encoding: "utf8",
    maxBuffer: 64 * 1024 * 1024,
    timeout: 180000,
  });
  const payload = JSON.parse(raw);
  if (payload.error) throw new Error(payload.error);

  const sources = [{ url: spec.home, status: Number(payload.status) || 200 }];
  const texts = [String(payload.html ?? "")];
  for (const chunk of payload.chunks ?? []) {
    sources.push({ url: chunk.url, status: chunk.text ? 200 : 0 });
    if (chunk.text) texts.push(chunk.text);
  }
  return { signals: mergeSignals(texts.map((text) => extractSignals(text))), sources, browser: true };
}

async function observe(line, spec) {
  if (!spec.home) return { signals: mergeSignals([]), sources: [], skipped: "no home" };
  if (spec.blockedBy) {
    return { signals: mergeSignals([]), sources: [], skipped: `blocked:${spec.blockedBy}` };
  }
  if (spec.requiresBrowser || USE_BROWSER) {
    try {
      return await observeWithBrowser(spec);
    } catch (error) {
      process.stderr.write(`  ! ${line}: 浏览器腿失败（${String(error.message).slice(0, 80)}），回退 HTTP\n`);
    }
  }
  const home = await fetchText(spec.home);
  const sources = [{ url: spec.home, status: home.status }];
  const texts = [home.text];
  for (const bundle of bundleUrls(home.text, spec.home, spec)) {
    const got = await fetchText(bundle);
    sources.push({ url: bundle, status: got.status });
    if (got.status < 400 && got.text) texts.push(got.text);
  }
  return { signals: mergeSignals(texts.map((text) => extractSignals(text))), sources };
}

/** 从观察结果里给"建议契约"：字段取出现过的、锚点取很像提交键的。 */
function suggestContract(signals) {
  const submitLike = signals.selectors.filter((selector) =>
    /submit|captcha|continue|verify|sign-?in|password|email|otp/i.test(selector),
  );
  return {
    requiredFields: [...signals.fields].sort(),
    requiredSelectors: submitLike.slice(0, 8),
  };
}

const lines = only ? [only] : Object.keys(REGISTRAR_TARGETS);
const rows = [];
const registry = { schema: "dcg.registrar-registry@1", at: new Date().toISOString(), lines: {} };

for (const line of lines) {
  const spec = REGISTRAR_TARGETS[line];
  if (!spec) {
    process.stderr.write(`未知线：${line}\n`);
    continue;
  }
  process.stderr.write(`· ${line} 扫描中…\n`);
  const { signals, sources, skipped } = await observe(line, spec);
  const next = makeSnapshot(line, signals, { sources });
  const prev = readSnapshot(dataDir, line);
  const trust = prev ? assessSnapshot(prev, next) : { trusted: true, reason: "" };
  const diff = prev && trust.trusted ? diffSnapshots(prev, next) : null;
  const report = diff ? planRegistrarActions(diff, { line, spec }) : { healthy: true, actions: [] };

  let applied = null;
  if (WRITE && trust.trusted) {
    writeSnapshot(dataDir, next);
    if (diff) writeDrift(dataDir, { schema: "dcg.introspect-drift@1", line, at: next.at, diff, actions: report.actions });
    applied = applyActions(dataDir, line, report.actions, { signals });
  }

  if (skipped?.startsWith("blocked:")) {
    process.stderr.write(`  ⚠ ${line}: 被 ${skipped.slice(8)} 拦截（需住宅 IP 或 clearance cookie），本轮跳过\n`);
  }
  const suggested = INIT ? suggestContract(signals) : null;
  registry.lines[line] = {
    home: spec.home || "",
    skipped: skipped ?? null,
    trusted: trust.trusted,
    counts: next.counts,
    selectors: signals.selectors.slice(0, 24),
    fields: signals.fields,
    healthy: report.healthy,
    actions: report.actions.map((action) => ({ kind: action.kind, auto: action.auto, reason: action.reason })),
    suggested,
    docs: spec.docs ?? "",
  };

  rows.push({ line, counts: next.counts, trusted: trust.trusted, healthy: report.healthy, actions: report.actions.length, applied });
}

if (WRITE) {
  const target = join(dataDir, "introspect", "registry.json");
  mkdirSync(dirname(target), { recursive: true });
  writeFileSync(target, JSON.stringify(registry, null, 2), "utf8");
  process.stderr.write(`\n登记表：${target}\n`);
}

if (JSON_OUT) {
  process.stdout.write(JSON.stringify(registry, null, 2));
} else {
  const pad = (value, width) => String(value).padEnd(width);
  process.stdout.write("\n" + pad("线", 14) + pad("锚点", 7) + pad("字段", 7) + pad("可信", 7) + pad("契约", 7) + "动作\n");
  for (const row of rows) {
    process.stdout.write(
      pad(row.line, 14) +
        pad(row.counts.selectors ?? 0, 7) +
        pad(row.counts.fields ?? 0, 7) +
        pad(row.trusted ? "✓" : "✗", 7) +
        pad(row.healthy ? "✓" : "改版", 7) +
        `${row.actions}\n`,
    );
  }
  const totalSelectors = rows.reduce((sum, row) => sum + (row.counts.selectors ?? 0), 0);
  const totalFields = rows.reduce((sum, row) => sum + (row.counts.fields ?? 0), 0);
  process.stdout.write(`\n合计：${rows.length} 条线，${totalSelectors} 个锚点，${totalFields} 个字段\n`);
}

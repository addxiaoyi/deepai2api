#!/usr/bin/env node
// 定时升级 / 自动逆向：抓上游 bundle → 抽信号 → 和上次快照 diff → 规划动作 → 落盘。
//
//   node scripts/rev-watch.mjs                     # 全部线，dry（只报告）
//   node scripts/rev-watch.mjs --apply             # 把"安全动作"写进 overlay（worker 会读）
//   node scripts/rev-watch.mjs --line jevai --json
//   node scripts/rev-watch.mjs --probe-relay       # 顺带打一次网关反代，确认还通
//   node scripts/rev-watch.mjs --write             # 写 docs/DRIFT.md
//
// 退出码：0 = 无漂移；1 = 有漂移（cron 可据此告警）；2 = 参数/环境错误。
import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";

import {
  applyActions,
  assessSnapshot,
  diffSnapshots,
  extractSignals,
  introspectDir,
  judgeRelay,
  makeSnapshot,
  mergeSignals,
  planActions,
  readSnapshot,
  writeDrift,
  writeSnapshot,
  REGISTRAR_TARGETS,
  planRegistrarActions,
} from "../src/introspect.mjs";

const UA =
  "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";

/**
 * 每条线要盯的入口页 + 反代前缀。
 * entry 里能直接拿到的 bundle 会一起抓（Next/Vite 的 chunk 列表）。
 */
export const LINE_TARGETS = {
  // ---- 注册机（kind: registrar）：除了接口，还盯 DOM 锚点与协议字段 ---
  aws: {
    name: "AWS 账号注册机",
    kind: "registrar",
    home: REGISTRAR_TARGETS.aws.home,
    relayPrefix: "",
    relayProbe: "",
    registrar: REGISTRAR_TARGETS.aws,
  },
  apple: {
    name: "Apple ID / iCloud",
    kind: "registrar",
    home: REGISTRAR_TARGETS.apple.home,
    relayPrefix: "",
    relayProbe: "",
    registrar: REGISTRAR_TARGETS.apple,
  },

  jevai: {
    name: "JEV AI",
    home: "https://jev-ai.org/settings/apikeys",
    extra: ["https://jev-ai.org/api/auth/ok"],
    relayPrefix: "/jevai/v1/",
    relayProbe: "/jevai/v1/models",
  },
  agnes: {
    name: "Agnes AI",
    home: "https://platform.agnes-ai.cn/login",
    relayPrefix: "/agnes/v1/",
    relayProbe: "/agnes/v1/models",
  },
  amd: {
    name: "AMD 开发者云",
    home: "https://developer.amd.com.cn/",
    relayPrefix: "",
    // GPU 线没有 /v1 反代，探针打管理面
    relayProbe: "/api/admin/amd/status",
  },
  cleverai: {
    name: "Clever AI",
    home: "https://cleverai.app/",
    relayPrefix: "/cleverai/v1/",
    relayProbe: "/cleverai/v1/models",
  },
  gabai: {
    name: "Gab AI",
    home: "https://gab.ai/",
    relayPrefix: "/gab/v1/",
    relayProbe: "/gab/v1/models",
  },
  opencode: {
    name: "OpenCode Zen",
    home: "https://opencode.ai/zen",
    relayPrefix: "/opencode-zen/v1/",
    relayProbe: "/opencode-zen/v1/models",
  },
  requesty: {
    name: "Requesty",
    home: "https://app.requesty.ai/",
    relayPrefix: "/requesty/v1/",
    relayProbe: "/requesty/v1/models",
  },
  unorouter: {
    name: "UnoRouter",
    home: "https://unorouter.com/token",
    relayPrefix: "/unorouter/v1/",
    relayProbe: "/unorouter/v1/models",
  },
  proxyscrape: {
    name: "ProxyScrape",
    home: "https://dashboard.proxyscrape.com/v2/sign-up",
    relayPrefix: "",
    relayProbe: "/api/admin/proxyscrape/status",
  },
};

const args = process.argv.slice(2);
const flag = (name, fallback = "") => (args.includes(name) ? args[args.indexOf(name) + 1] ?? fallback : fallback);
const has = (name) => args.includes(name);

const dataDir = resolve(flag("--data", process.env.DEEPAI_GATEWAY_DATA || "data"));
const only = flag("--line");
const asJson = has("--json");
const apply = has("--apply");
const probeRelay = has("--probe-relay") || has("--probe");
const writeDoc = has("--write");
const gateway = flag("--gateway", process.env.DEEPAI_GATEWAY_URL || "http://127.0.0.1:8787");
const adminToken = flag("--token", process.env.DEEPAI_GATEWAY_TOKEN || "");

async function fetchText(url, timeoutMs = 20000) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(url, { headers: { "User-Agent": UA }, signal: controller.signal });
    const text = await response.text();
    return { url, status: response.status, text };
  } catch (error) {
    return { url, status: 0, text: "", error: error.message.slice(0, 120) };
  } finally {
    clearTimeout(timer);
  }
}

function bundleUrls(html, base) {
  const urls = new Set();
  for (const match of String(html ?? "").matchAll(/(?:src|href)="([^"]+\.js[^"]*)"/g)) {
    const value = match[1];
    urls.add(value.startsWith("http") ? value : new URL(value, base).href);
  }
  return [...urls].slice(0, 24);
}

async function observe(target) {
  const home = await fetchText(target.home);
  const sources = [{ url: target.home, status: home.status }];
  const texts = [home.text];
  const spec = target.registrar;

  // 注册机：只抓"注册相关"的 chunk，别把整站 MB 级资源拖下来
  const candidates = spec?.bundleHint
    ? [...new Set([...String(home.text ?? "").matchAll(spec.bundleHint)].map((m) => m[0]))]
        .filter((url) => !spec.bundleFilter || spec.bundleFilter.test(url))
        .map((url) => (url.startsWith("http") ? url : new URL(url, target.home).href))
        .slice(0, 6)
    : bundleUrls(home.text, target.home);

  for (const bundle of candidates) {
    const got = await fetchText(bundle);
    sources.push({ url: bundle, status: got.status });
    if (got.status < 400 && got.text) texts.push(got.text);
  }
  for (const extra of target.extra ?? []) {
    const got = await fetchText(extra);
    sources.push({ url: extra, status: got.status });
    if (got.status < 400) texts.push(got.text);
  }

  const signals = mergeSignals(texts.map((text) => extractSignals(text)));
  return { signals, sources };
}

async function relayCheck(target, line) {
  if (!target.relayProbe) return null;
  const url = `${gateway.replace(/\/+$/, "")}${target.relayProbe}`;
  const headers = adminToken ? { Authorization: `Bearer ${adminToken}` } : {};
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 12000);
  try {
    const response = await fetch(url, { method: "GET", headers, signal: controller.signal });
    const text = await response.text().catch(() => "");
    return { url, status: response.status, ...judgeRelay({ status: response.status, hadKey: Boolean(adminToken), text }) };
  } catch (error) {
    return { url, status: 0, ...judgeRelay({ status: 0, text: "" }), error: error.message.slice(0, 100) };
  } finally {
    clearTimeout(timer);
    void line;
  }
}

function toMarkdown(rows) {
  const head = [
    "# 上游漂移报告（自动生成）",
    "",
    `> ${new Date().toISOString()}　命令：\`node scripts/rev-watch.mjs --write\``,
    "> 判定：新增接口=可自动应用；删除接口 / sitekey 变化 / 头变化 / 版本变化 = 需要人工确认。",
    "",
    "| 线 | 接口 +/− | sitekey | 头 | 版本 | 反代 | 结论 |",
    "| --- | --- | --- | --- | --- | --- | --- |",
  ];
  const body = rows.map((row) => {
    const d = row.diff;
    const relay = row.relay ? row.relay.level : "—";
    const verdict = !row.hasPrev ? "首次快照" : d?.changed ? "有漂移" : "稳定";
    return `| ${row.name}（${row.line}） | +${d.apis.added.length}/-${d.apis.removed.length} | +${d.sitekeys.added.length}/-${d.sitekeys.removed.length} | +${d.headers.added.length}/-${d.headers.removed.length} | ${d.versions.changed ? "变" : "—"} | ${relay} | ${verdict} |`;
  });
  const details = ["", "## 逐条动作", ""];
  for (const row of rows) {
    details.push(`### ${row.name}（${row.line}）`);
    if (!row.hasPrev) {
      details.push("- 首次采集：只写快照，不判定漂移。");
    }
    for (const action of row.actions ?? []) {
      details.push(`- **${action.kind}**${action.auto ? "（可自动）" : "（需人工）"}：${action.reason}`);
      const items = action.endpoints ?? [...(action.added ?? []), ...(action.removed ?? [])];
      if (items?.length) details.push(`  - ${items.slice(0, 10).join(", ")}${items.length > 10 ? " …" : ""}`);
    }
    if (row.relay) details.push(`- 反代探针：\`${row.relay.url}\` → ${row.relay.status} ${row.relay.note}`);
    details.push("");
  }
  return [...head, ...body, ...details].join("\n");
}

async function main() {
  const lines = only ? [only] : Object.keys(LINE_TARGETS);
  for (const line of lines) {
    if (!LINE_TARGETS[line]) {
      process.stderr.write(`未知线：${line}（可选：${Object.keys(LINE_TARGETS).join(", ")}）\n`);
      return 2;
    }
  }

  mkdirSync(introspectDir(dataDir), { recursive: true });
  const rows = [];
  let drifted = 0;

  for (const line of lines) {
    const target = LINE_TARGETS[line];
    const { signals, sources } = await observe(target);
    const next = makeSnapshot(line, signals, { sources });
    const prev = readSnapshot(dataDir, line);
    // 采集不可信时（网络抖动/抓不全）不当作漂移，也不覆盖上一份好快照
    const trust = prev ? assessSnapshot(prev, next) : { trusted: true, reason: "" };
    const diff = prev && trust.trusted ? diffSnapshots(prev, next) : null;
    const actions = diff ? planActions(diff, { line }) : [];
    // 注册机：额外比对"契约字段 / DOM 锚点"，并产出人可执行的修法
    let registrarReport = null;
    if (target.kind === "registrar" && target.registrar && diff) {
      registrarReport = planRegistrarActions(diff, { line, spec: target.registrar });
      for (const action of registrarReport.actions) {
        if (!actions.some((a) => a.kind === action.kind)) actions.push(action);
      }
    }

    let applied = null;
    // 即使没有动作也要落 overlay：worker 靠它拿"最新已知锚点/字段"
    if (apply && trust.trusted) applied = applyActions(dataDir, line, actions, { signals });
    if (trust.trusted) writeSnapshot(dataDir, next);
    if (diff) writeDrift(dataDir, { schema: "dcg.introspect-drift@1", line, at: next.at, diff, actions, applied });
    if (!trust.trusted) {
      process.stderr.write(`  ! ${line}: 采集不可信（${trust.reason}），跳过漂移判定\n`);
    }

    const relay = probeRelay ? await relayCheck(target, line) : null;
    if (diff?.changed) drifted++;

    rows.push({
      line,
      name: target.name,
      at: next.at,
      counts: next.counts,
      hasPrev: Boolean(prev),
      trusted: trust.trusted,
      trustReason: trust.reason,
      diff,
      actions,
      applied,
      relay,
    });
    if (!asJson) {
      const mark = !prev ? "·" : !trust.trusted ? "❔" : diff.changed ? "⚠️" : "✅";
      const relayText = relay ? ` relay=${relay.status}(${relay.level})` : "";
      process.stdout.write(
        `${mark} ${line.padEnd(12)} apis=${next.counts.apis} headers=${next.counts.headers} sitekeys=${next.counts.sitekeys}` +
          `${diff ? ` (+${diff.apis.added.length}/-${diff.apis.removed.length})` : " (首次)"}${relayText}\n`,
      );
      for (const action of actions) {
        process.stdout.write(`     ${action.auto ? "auto" : "manual"} ${action.kind}: ${action.reason}\n`);
      }
    }
  }

  if (asJson) {
    process.stdout.write(JSON.stringify({ at: new Date().toISOString(), dataDir, lines: rows }, null, 2) + "\n");
  }
  if (writeDoc) {
    const doc = resolve("docs/DRIFT.md");
    mkdirSync(dirname(doc), { recursive: true });
    writeFileSync(doc, toMarkdown(rows) + "\n", "utf8");
    if (!asJson) process.stdout.write(`\n已写入 ${doc}\n`);
  }
  return drifted ? 1 : 0;
}

process.exitCode = await main();

// 本地视觉模型（给 OhMyCaptcha 的图片任务用）。
//
// 为什么是 Ollama 而不是 SGLang/vLLM：
//   · 这台机器是 Windows —— SGLang 和 vLLM 都没有官方 Windows 支持
//   · Ollama 有原生 Windows 安装包，装完就是一个 OpenAI 兼容端点（/v1）
//   · 显存 8GB，跑 3B 的 Q4 量化刚好
//
// 它只服务一件事：让 OhMyCaptcha 的 ImageToTextTask / *Classification 有模型可用。
//
//   node scripts/local-vlm.mjs status
//   node scripts/local-vlm.mjs install
//   node scripts/local-vlm.mjs pull
//   node scripts/local-vlm.mjs start
//   node scripts/local-vlm.mjs use          # 把 OhMyCaptcha 指到这里

import { spawn, spawnSync } from "node:child_process";
import { existsSync, mkdirSync, openSync, closeSync } from "node:fs";
import { join } from "node:path";

import { readConfig, writeConfig } from "../src/ohmycaptcha.mjs";

const DEFAULT_MODEL = process.env.LOCAL_VLM_MODEL || "qwen2.5vl:3b";
const BASE = "http://127.0.0.1:11434";
const args = process.argv.slice(2);
const command = args[0] ?? "status";
const log = (message) => console.log(`[${new Date().toISOString().slice(11, 19)}] ${message}`);

function ollamaPath() {
  const fromPath = spawnSync(process.platform === "win32" ? "where" : "which", ["ollama"], { encoding: "utf8" });
  if (fromPath.status === 0) {
    return String(fromPath.stdout ?? "").split(/\r?\n/)[0].trim();
  }
  // 默认安装位置（OllamaSetup.exe 装完不一定会刷新当前进程的 PATH）
  const fallback = join(process.env.LOCALAPPDATA ?? "", "Programs", "Ollama", "ollama.exe");
  return existsSync(fallback) ? fallback : "";
}

async function probe() {
  try {
    const response = await fetch(`${BASE}/api/tags`, { signal: AbortSignal.timeout(3000) });
    if (!response.ok) return { ok: false, status: response.status };
    const payload = await response.json();
    return { ok: true, models: (payload.models ?? []).map((row) => row.name) };
  } catch (error) {
    return { ok: false, error: error.message };
  }
}

function hasModel(models, model) {
  const want = model.replace(/:latest$/, "");
  return models.some((name) => name === model || name.replace(/:latest$/, "") === want);
}

async function status() {
  const binary = ollamaPath();
  const health = await probe();
  const model = DEFAULT_MODEL;
  return {
    installed: Boolean(binary),
    binary,
    serving: health.ok,
    base: `${BASE}/v1`,
    model,
    hasModel: health.ok ? hasModel(health.models ?? [], model) : false,
    models: health.ok ? health.models : [],
    error: health.error ?? null,
  };
}

if (command === "status") {
  console.log(JSON.stringify(await status(), null, 2));
} else if (command === "install") {
  const setup = join(process.env.TEMP ?? ".", "OllamaSetup.exe");
  if (!existsSync(setup)) {
    console.error(`找不到安装包：${setup}\n先跑：Invoke-WebRequest https://ollama.com/download/OllamaSetup.exe -OutFile $env:TEMP\\OllamaSetup.exe`);
    process.exit(1);
  }
  log("静默安装（可能要 1-2 分钟）");
  const result = spawnSync(setup, ["/VERYSILENT", "/NORESTART"], { stdio: "ignore", timeout: 900_000 });
  if (result.status !== 0) {
    console.error(`安装失败，退出码 ${result.status}`);
    process.exit(1);
  }
  log("安装完成");
  console.log(JSON.stringify(await status(), null, 2));
} else if (command === "start") {
  const binary = ollamaPath();
  if (!binary) {
    console.error("还没装 ollama");
    process.exit(1);
  }
  const health = await probe();
  if (health.ok) {
    log("已经在跑");
    process.exit(0);
  }
  mkdirSync("data", { recursive: true });
  const fd = openSync(join("data", "ollama.log"), "a");
  const child = spawn(binary, ["serve"], { detached: true, stdio: ["ignore", fd, fd], windowsHide: true });
  child.unref();
  closeSync(fd);
  await new Promise((resolve) => setTimeout(resolve, 5000));
  console.log(JSON.stringify(await status(), null, 2));
} else if (command === "pull") {
  const binary = ollamaPath();
  if (!binary) {
    console.error("还没装 ollama");
    process.exit(1);
  }
  log(`拉模型 ${DEFAULT_MODEL}（约 3.2GB）`);
  const result = spawnSync(binary, ["pull", DEFAULT_MODEL], { stdio: "inherit", timeout: 3_600_000 });
  process.exit(result.status ?? 1);
} else if (command === "use") {
  // 把 OhMyCaptcha 的 local 后端指到 Ollama
  const saved = writeConfig(process.cwd(), {
    localBaseUrl: `${BASE}/v1`,
    localApiKey: "ollama",
    localModel: DEFAULT_MODEL,
  });
  log(`OhMyCaptcha 已指向 ${saved.localBaseUrl}（模型 ${saved.localModel}）`);
  console.log("重启 OhMyCaptcha 生效：npm run ohmy -- stop && npm run ohmy -- start");
  console.log(JSON.stringify(readConfig(process.cwd()), null, 2));
} else {
  console.error(`未知命令：${command}（可用：status / install / start / pull / use）`);
  process.exit(2);
}

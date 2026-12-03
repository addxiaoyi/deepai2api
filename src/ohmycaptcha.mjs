// OhMyCaptcha 本地服务管理：装、起、停、看状态。
//
// 为什么不用 Docker：这套东西的依赖就是 python + playwright，本机 venv 最省事，
// 也不用用户装 Docker Desktop。
//
// 目录约定：
//   vendor/ohmycaptcha/        上游仓库（gitignore）
//   vendor/ohmycaptcha/.venv   独立 venv
//   data/ohmycaptcha.json      配置（端口 / 模型后端）
//   data/ohmycaptcha.log       运行日志
//
// 模型后端两种：
//   local  —— SGLang / vLLM 起的 Qwen-VL（真本地，无外网）
//   cloud  —— 任意 OpenAI 兼容端点（可以指本网关自己）
// 只做点图题时 local 就够；文字/复杂推理走 cloud。

import { spawn, spawnSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { closeSync, openSync } from "node:fs";
import { randomUUID } from "node:crypto";
import { dirname, join } from "node:path";

const REPO_URL = "https://github.com/shenhao-stu/ohmycaptcha.git";

export const DEFAULT_CONFIG = {
  port: 8901,
  host: "127.0.0.1",
  clientKey: "dcg-ohmy-local",
  // 1 次就够：模型端点不可达时每次重试要等满 timeout，启动会被拖到 100 秒
  captchaRetries: 1,
  captchaTimeout: 30,
  browserHeadless: true,
  browserTimeout: 30,
  // 图片类任务用哪个模型后端
  localBaseUrl: "http://127.0.0.1:30000/v1",
  localApiKey: "EMPTY",
  localModel: "Qwen/Qwen3.5-2B",
  cloudBaseUrl: "",
  cloudApiKey: "",
  cloudModel: "",
};

export function configPath(repoRoot) {
  return join(repoRoot, "data", "ohmycaptcha.json");
}

export function vendorDir(repoRoot) {
  return join(repoRoot, "vendor", "ohmycaptcha");
}

export function venvPython(repoRoot) {
  const base = vendorDir(repoRoot);
  return process.platform === "win32"
    ? join(base, ".venv", "Scripts", "python.exe")
    : join(base, ".venv", "bin", "python");
}

export function readConfig(repoRoot) {
  const path = configPath(repoRoot);
  try {
    if (!existsSync(path)) return { ...DEFAULT_CONFIG };
    const raw = JSON.parse(readFileSync(path, "utf8"));
    return { ...DEFAULT_CONFIG, ...raw };
  } catch {
    return { ...DEFAULT_CONFIG };
  }
}

export function writeConfig(repoRoot, patch) {
  const path = configPath(repoRoot);
  mkdirSync(dirname(path), { recursive: true });
  const next = { ...readConfig(repoRoot), ...patch };
  const tmp = `${path}.${randomUUID()}.tmp`;
  writeFileSync(tmp, JSON.stringify(next, null, 2), { mode: 0o600 });
  renameSync(tmp, path);
  return next;
}

/** 仓库是否已经拉下来。 */
export function isCloned(repoRoot) {
  return existsSync(join(vendorDir(repoRoot), "main.py"));
}

/** venv 是否装好（有 python 且有 playwright）。 */
export function isInstalled(repoRoot) {
  const python = venvPython(repoRoot);
  if (!existsSync(python)) return false;
  try {
    const result = spawnSync(python, ["-c", "import fastapi, playwright; print('ok')"], {
      encoding: "utf8",
      timeout: 60_000,
    });
    return result.status === 0;
  } catch {
    return false;
  }
}

function run(command, args, options = {}) {
  const result = spawnSync(command, args, { encoding: "utf8", timeout: 900_000, ...options });
  return {
    ok: result.status === 0,
    status: result.status,
    out: String(result.stdout ?? "").trim(),
    err: String(result.stderr ?? "").trim(),
  };
}

/** 拉仓库（浅克隆，只要最新一版）。 */
export function clone(repoRoot, { log = () => {} } = {}) {
  const dir = vendorDir(repoRoot);
  if (isCloned(repoRoot)) return { ok: true, skipped: true };
  mkdirSync(dirname(dir), { recursive: true });
  log(`克隆 ${REPO_URL} → ${dir}`);
  const result = run("git", ["clone", "--depth", "1", REPO_URL, dir]);
  if (!result.ok) throw new Error(`克隆失败：${result.err || result.out}`);
  return { ok: true, dir };
}

/** 建 venv + 装依赖 + 装 chromium。第一次跑要几分钟。 */
export function install(repoRoot, { log = () => {} } = {}) {
  clone(repoRoot, { log });

  const dir = vendorDir(repoRoot);
  const python = venvPython(repoRoot);

  if (!existsSync(python)) {
    log("创建 venv");
    const created = run(process.platform === "win32" ? "python" : "python3", ["-m", "venv", join(dir, ".venv")]);
    if (!created.ok) throw new Error(`创建 venv 失败：${created.err || created.out}`);
  }

  log("安装 requirements（可能要几分钟）");
  const pip = run(python, ["-m", "pip", "install", "--quiet", "--upgrade", "pip"]);
  if (!pip.ok) log(`pip 升级失败（继续）：${pip.err.slice(-200)}`);

  const deps = run(python, ["-m", "pip", "install", "--quiet", "-r", join(dir, "requirements.txt")]);
  if (!deps.ok) throw new Error(`装依赖失败：${deps.err.slice(-800)}`);

  log("安装 Playwright Chromium");
  const browser = run(python, ["-m", "playwright", "install", "chromium"]);
  if (!browser.ok) throw new Error(`装 Chromium 失败：${browser.err.slice(-800)}`);

  return { ok: true };
}

/** 把配置翻译成 OhMyCaptcha 认的环境变量。 */
export function envFor(config) {
  const env = {
    SERVER_HOST: config.host,
    SERVER_PORT: String(config.port),
    CLIENT_KEY: config.clientKey,
    CAPTCHA_RETRIES: String(config.captchaRetries),
    CAPTCHA_TIMEOUT: String(config.captchaTimeout),
    BROWSER_HEADLESS: config.browserHeadless ? "true" : "false",
    BROWSER_TIMEOUT: String(config.browserTimeout),
    LOCAL_BASE_URL: config.localBaseUrl,
    LOCAL_API_KEY: config.localApiKey,
    LOCAL_MODEL: config.localModel,
    // 关键：系统里的 NO_PROXY 带 "[::1]"，httpx 解析端口时会炸
    // （invalid literal for int() with base 10: ':1]'），启动直接失败。
    // 这里覆盖成干净值 —— 本地服务本来也不该走代理。
    NO_PROXY: "localhost,127.0.0.1,.local,::1",
    no_proxy: "localhost,127.0.0.1,.local,::1",
  };
  if (config.cloudBaseUrl) {
    env.CLOUD_BASE_URL = config.cloudBaseUrl;
    env.CLOUD_API_KEY = config.cloudApiKey || "";
    env.CLOUD_MODEL = config.cloudModel || "";
  }
  return env;
}

/** 探活：/api/v1/health。 */
export async function health(config, { timeoutMs = 3000 } = {}) {
  const url = `http://${config.host === "0.0.0.0" ? "127.0.0.1" : config.host}:${config.port}/api/v1/health`;
  try {
    const response = await fetch(url, { signal: AbortSignal.timeout(timeoutMs) });
    const body = await response.json().catch(() => ({}));
    return { ok: response.ok, status: response.status, url, detail: body };
  } catch (error) {
    return { ok: false, url, error: error.message };
  }
}

/** 端口上是不是已经有我们的服务。 */
export async function isRunning(repoRoot) {
  const config = readConfig(repoRoot);
  const probe = await health(config);
  return probe.ok;
}

/**
 * 后台启动。日志写 data/ohmycaptcha.log。
 *
 * 刻意 detach + unref：网关重启不该把打码服务带走，
 * 它自己跑着就行（每次冷启动要几秒，重启网关时不想付这个成本）。
 */
export function start(repoRoot, { log = () => {}, waitMs = 0 } = {}) {
  const config = readConfig(repoRoot);
  const python = venvPython(repoRoot);
  if (!existsSync(python)) throw new Error("还没装。先跑 install。");

  const dir = vendorDir(repoRoot);
  const logPath = join(repoRoot, "data", "ohmycaptcha.log");
  mkdirSync(dirname(logPath), { recursive: true });
  // 必须用 fd 而不是 WriteStream：WriteStream 是异步打开的，fd 还是 null 时
  // spawn 会直接报 ERR_INVALID_ARG_VALUE
  const fd = openSync(logPath, "a");

  const child = spawn(python, ["main.py"], {
    cwd: dir,
    env: { ...process.env, ...envFor(config) },
    detached: true,
    stdio: ["ignore", fd, fd],
    windowsHide: true,
  });
  child.unref();
  // 父进程关掉自己的副本；子进程已经拿到 fd 了
  try {
    closeSync(fd);
  } catch {
    /* ignore */
  }

  log(`OhMyCaptcha 已启动 pid=${child.pid}，端口 ${config.port}`);
  return { ok: true, pid: child.pid, port: config.port, logPath, waitMs };
}

/**
 * 等它起来。
 *
 * 不要用固定 sleep：OhMyCaptcha 启动时要初始化 4 个 Playwright 浏览器 +
 * 两个模型客户端。模型端点连不上时会重试 3×30s —— 启动能从 8 秒拖到 100 秒。
 * 所以按健康检查轮询，而不是猜一个秒数。
 */
export async function waitUntilHealthy(repoRoot, { timeoutMs = 180_000, intervalMs = 2000 } = {}) {
  const config = readConfig(repoRoot);
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const probe = await health(config, { timeoutMs: 2000 });
    if (probe.ok) return { ok: true, waitedMs: timeoutMs - (deadline - Date.now()) };
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
  }
  return { ok: false, waitedMs: timeoutMs };
}

/** 停：按端口找进程。Windows / POSIX 各一套。 */
export function stop(repoRoot) {
  const config = readConfig(repoRoot);
  if (process.platform === "win32") {
    const script = `
$conns = Get-NetTCPConnection -LocalPort ${Number(config.port)} -State Listen -ErrorAction SilentlyContinue
foreach ($c in $conns) { Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue }
`;
    const result = spawnSync("pwsh", ["-NoProfile", "-Command", script], { encoding: "utf8", timeout: 60_000 });
    return { ok: result.status === 0, out: String(result.stdout ?? "").trim() };
  }
  const result = spawnSync("sh", ["-c", `lsof -ti tcp:${Number(config.port)} | xargs -r kill -9`], {
    encoding: "utf8",
    timeout: 60_000,
  });
  return { ok: true, out: String(result.stdout ?? "").trim() };
}

/** 综合状态：给面板和 autopilot 用。 */
export async function status(repoRoot) {
  const config = readConfig(repoRoot);
  const probe = await health(config);
  return {
    cloned: isCloned(repoRoot),
    installed: isInstalled(repoRoot),
    running: probe.ok,
    port: config.port,
    host: config.host,
    base: `http://${config.host === "0.0.0.0" ? "127.0.0.1" : config.host}:${config.port}`,
    clientKey: config.clientKey ? `${String(config.clientKey).slice(0, 4)}…` : "",
    detail: probe.detail ?? null,
    error: probe.error ?? null,
  };
}

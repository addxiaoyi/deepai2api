// 服务看门狗：网关或 WebUI 挂了就拉起来。
//
//   node scripts/watchdog.mjs            # 检查一次
//   node scripts/watchdog.mjs --once     # 同上（给计划任务）
//
// 由 dcg-services 计划任务每 5 分钟调用一次。
//
// 判断"挂了"的标准是端口有没有响应，不是进程在不在——进程卡死时端口也不通，
// 这种情况重启才是对的。
//
// 环境变量沿用启动脚本里那套（DEEPAI_GATEWAY_TOKEN 等），没设就用 data/ 里的默认值。

import { spawn } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const repoRoot = resolve(here, "..");
const dataDir = join(repoRoot, "data");
const logPath = join(dataDir, "watchdog.log");

const GATEWAY = process.env.DEEPAI_GATEWAY_URL || "http://127.0.0.1:8787";
const WEBUI = process.env.WEBUI_URL || "http://127.0.0.1:3000";
// token 必须和网关一致，否则 watchdog 拉起来的实例会换一把新口令，
// 面板和 autopilot 全都 401。优先级：环境变量 > data/autopilot.json > userdata/admin-token
function resolveToken() {
  const fromEnv = String(process.env.DEEPAI_GATEWAY_TOKEN || "").trim();
  if (fromEnv) return fromEnv;
  // 口令落盘位置：data/secrets/autopilot.token（0600），不再放 autopilot.json
  for (const candidate of [
    join(dataDir, "secrets", "autopilot.token"),
    join(dataDir, "userdata", "admin-token"),
  ]) {
    try {
      if (!existsSync(candidate)) continue;
      const stored = readFileSync(candidate, "utf8").trim();
      if (stored) return stored;
    } catch {
      /* ignore */
    }
  }
  return "";
}

const TOKEN = resolveToken();

function log(message) {
  const line = `${new Date().toISOString()} ${message}`;
  console.log(line);
  try {
    mkdirSync(dataDir, { recursive: true });
    const previous = existsSync(logPath) ? readFileSync(logPath, "utf8") : "";
    const lines = previous.split("\n").filter(Boolean).slice(-500);
    lines.push(line);
    writeFileSync(logPath, `${lines.join("\n")}\n`);
  } catch {
    /* ignore */
  }
}

async function alive(url, timeoutMs = 5000) {
  try {
    const res = await fetch(url, { signal: AbortSignal.timeout(timeoutMs) });
    return res.status < 500;
  } catch {
    return false;
  }
}

function startGateway() {
  const args = ["src/index.mjs", "--port", "8787"];
  // 一定要带 --token，否则会重新生成一把，面板和 autopilot 全 401
  if (TOKEN) args.push("--token", TOKEN);
  else log("警告：没找到管理口令，网关会自己生成一把新的");
  const child = spawn(process.execPath, args, {
    cwd: repoRoot,
    detached: true,
    stdio: "ignore",
    windowsHide: true,
  });
  child.unref();
  log(`已拉起网关 pid=${child.pid}`);
}

function startWebUI() {
  const python = join(repoRoot, "vendor", "open-webui", ".venv", "Scripts", "python.exe");
  if (!existsSync(python)) {
    log("WebUI 没装（找不到 .venv），跳过");
    return;
  }
  const child = spawn(
    python,
    ["-m", "uvicorn", "open_webui.main:app", "--host", "127.0.0.1", "--port", "3000"],
    {
      cwd: join(repoRoot, "vendor", "open-webui"),
      detached: true,
      stdio: "ignore",
      windowsHide: true,
      env: {
        ...process.env,
        PYTHONPATH: join(repoRoot, "vendor", "open-webui", "backend"),
        WEBUI_SECRET_KEY: process.env.WEBUI_SECRET_KEY || "dcg-local-dev",
        DATA_DIR: process.env.WEBUI_DATA_DIR || join(repoRoot, "out", "webui-data"),
        VECTOR_DB: "chroma",
        OPENAI_API_BASE_URL: `${GATEWAY}/v1`,
        OPENAI_API_KEY: TOKEN,
        DEEPAI_GATEWAY_URL: GATEWAY,
        DEEPAI_GATEWAY_TOKEN: TOKEN,
      },
    },
  );
  child.unref();
  log(`已拉起 WebUI pid=${child.pid}`);
}

const gatewayOk = await alive(`${GATEWAY}/healthz`);
if (!gatewayOk) {
  log("网关不通，重启");
  startGateway();
} else {
  log("网关正常");
}

// WebUI 慢，给它更长的时间；只在明确不通时重启
await new Promise((resolveWait) => setTimeout(resolveWait, 2000));
const webuiOk = await alive(WEBUI, 15000);
if (!webuiOk) {
  log("WebUI 不通，重启");
  startWebUI();
} else {
  log("WebUI 正常");
}

process.exit(0);

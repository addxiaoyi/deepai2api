// OhMyCaptcha 命令行：status / install / start / stop / solve
//
//   node scripts/ohmy.mjs status
//   node scripts/ohmy.mjs install
//   node scripts/ohmy.mjs start
//   node scripts/ohmy.mjs stop
//   node scripts/ohmy.mjs solve --kind turnstile --url https://x --sitekey 0xAAA

import { install, readConfig, start, status, stop, waitUntilHealthy } from "../src/ohmycaptcha.mjs";

const root = process.cwd();
const args = process.argv.slice(2);
const command = args[0] ?? "status";
const flag = (name, fallback = "") => {
  const index = args.indexOf(name);
  return index >= 0 ? (args[index + 1] ?? fallback) : fallback;
};
const log = (message) => console.log(`[${new Date().toISOString().slice(11, 19)}] ${message}`);

if (command === "status") {
  console.log(JSON.stringify(await status(root), null, 2));
} else if (command === "install") {
  console.log(JSON.stringify(install(root, { log }), null, 2));
} else if (command === "start") {
  console.log(JSON.stringify(start(root, { log }), null, 2));
  console.log("等它起来（模型端点不可达时可能要 100 秒）…");
  const waited = await waitUntilHealthy(root, { timeoutMs: 180_000 });
  console.log(JSON.stringify({ ...(await status(root)), waitedMs: waited.waitedMs }, null, 2));
  process.exit(waited.ok ? 0 : 1);
} else if (command === "stop") {
  console.log(JSON.stringify(stop(root), null, 2));
} else if (command === "config") {
  console.log(JSON.stringify(readConfig(root), null, 2));
} else if (command === "solve") {
  const config = readConfig(root);
  const base = `http://${config.host === "0.0.0.0" ? "127.0.0.1" : config.host}:${config.port}`;
  const task = {
    type: flag("--type", "TurnstileTaskProxyless"),
    websiteURL: flag("--url"),
    websiteKey: flag("--sitekey"),
  };
  const created = await fetch(`${base}/createTask`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ clientKey: config.clientKey, task }),
  }).then((response) => response.json());
  console.log("createTask:", JSON.stringify(created));
  if (!created.taskId) process.exit(1);

  const deadline = Date.now() + Number(flag("--timeout", "120")) * 1000;
  while (Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, 1500));
    const data = await fetch(`${base}/getTaskResult`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ clientKey: config.clientKey, taskId: created.taskId }),
    }).then((response) => response.json());
    if (String(data.status).toLowerCase() === "ready" || data.errorId) {
      console.log(JSON.stringify(data, null, 2));
      process.exit(data.errorId ? 1 : 0);
    }
  }
  console.error("超时");
  process.exit(1);
} else {
  console.error(`未知命令：${command}（可用：status / install / start / stop / config / solve）`);
  process.exit(2);
}

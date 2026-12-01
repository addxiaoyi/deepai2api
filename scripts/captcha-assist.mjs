// 验证码辅助：把"只能人工过"的那一步压缩成一次点击。
//
//   node scripts/captcha-assist.mjs --line agnes --url https://agnes-ai.cn/register
//   node scripts/captcha-assist.mjs --line amd  --url https://developer.amd.com/developer-program
//
// 干什么：
//   1. 开一个**可见**的浏览器窗口到目标页
//   2. 你在里面正常操作（点验证码、填邮箱）
//   3. 脚本旁路监听网络，一旦看到 `ticket` / `randstr` / `captchaVerifyParam`
//      这类参数，立刻存到 data/captcha-tickets/<line>.json
//   4. 注册机可以读这个文件，把参数带进去
//
// 为什么要这样：腾讯云验证码和阿里云智能验证都是"人机交互 + 设备指纹"，
// 纯协议伪造无效。与其让用户自己去 DevTools 里翻请求，不如自动抓。
//
// 退出：关掉浏览器窗口，或者 Ctrl+C。

import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const here = dirname(fileURLToPath(import.meta.url));
const repoRoot = resolve(here, "..");

const args = process.argv.slice(2);
const flag = (name, fallback) => (args.includes(name) ? args[args.indexOf(name) + 1] ?? fallback : fallback);

const line = String(flag("--line", "")).trim();
const url = String(flag("--url", "")).trim();
const timeoutSec = Number(flag("--timeout", "600"));

if (!line || !url) {
  console.error("用法：node scripts/captcha-assist.mjs --line <agnes|amd> --url <注册页地址>");
  process.exit(2);
}

const outPath = join(repoRoot, "data", "captcha-tickets", `${line}.json`);
mkdirSync(dirname(outPath), { recursive: true });

/** 腾讯云验证码：ticket + randstr；阿里云：captchaVerifyParam */
const KEYS = ["ticket", "randstr", "captchaVerifyParam", "captcha_verify_param", "verifyParam"];

function extractFromText(text) {
  if (!text) return null;
  const found = {};
  // 1) JSON 体
  try {
    const data = JSON.parse(text);
    for (const key of KEYS) {
      if (typeof data?.[key] === "string" && data[key]) found[key] = data[key];
    }
    if (Object.keys(found).length) return found;
  } catch {
    /* 不是 JSON，继续用正则 */
  }
  // 2) 表单 / 查询串
  for (const key of KEYS) {
    const match = new RegExp(`${key}=([^&\\s"']+)`).exec(text);
    if (match) found[key] = decodeURIComponent(match[1]);
  }
  return Object.keys(found).length ? found : null;
}

const browser = await chromium.launch({ headless: false, args: ["--disable-blink-features=AutomationControlled"] });
const context = await browser.newContext({ viewport: null, locale: "zh-CN" });
const page = await context.newPage();

let saved = false;
function save(payload, source) {
  if (saved) return;
  saved = true;
  const record = { line, url, at: new Date().toISOString(), source, ...payload };
  writeFileSync(outPath, JSON.stringify(record, null, 2), { mode: 0o600 });
  console.log("");
  console.log("✅ 抓到了：");
  console.log(JSON.stringify(record, null, 2));
  console.log("");
  console.log(`已写入 ${outPath}`);
  console.log("注册机可以直接用这些参数（--ticket / --randstr 或配置文件）。");
  console.log("窗口会在 5 秒后关闭。");
  setTimeout(() => browser.close().then(() => process.exit(0)), 5000);
}

page.on("request", (request) => {
  const body = request.postData() ?? "";
  const fromUrl = extractFromText(request.url());
  const fromBody = extractFromText(body);
  const merged = { ...(fromUrl ?? {}), ...(fromBody ?? {}) };
  if (Object.keys(merged).length) save(merged, "request");
});

page.on("response", async (response) => {
  try {
    const type = response.headers()["content-type"] ?? "";
    if (!type.includes("json")) return;
    const text = await response.text();
    const found = extractFromText(text);
    if (found) save(found, "response");
  } catch {
    /* 响应体读不到就算了 */
  }
});

console.log(`打开 ${url}`);
console.log("请在里面完成人机验证（该点就点，该填就填）。抓到参数会自动保存。");
console.log(`最多等 ${timeoutSec} 秒。`);

await page.goto(url, { waitUntil: "domcontentloaded", timeout: 120_000 });

setTimeout(async () => {
  if (saved) return;
  console.log("超时没抓到参数。可以把 DevTools 里看到的 ticket/randstr 手工写到：", outPath);
  await browser.close();
  process.exit(1);
}, Math.max(30, timeoutSec) * 1000);

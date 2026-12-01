// 占位验证码服务：Turnstile 兼容的本地 mock。
//
//   node scripts/mock-captcha-solver.mjs --port 8792
//
// 实现 src/captcha.mjs 需要的那两个端点：
//
//   GET /turnstile?url=&sitekey=  → 202 {"task_id":"..."}
//   GET /result?id=<task_id>      → 200 {"value":"<token>"}
//                                   200 {"value":"CAPTCHA_NOT_READY"}
//                                   422 {"value":"CAPTCHA_FAIL"}
//
// 把 data/captchahub.json 设成：
//   {"solverUrl":"http://127.0.0.1:8792"}
// readiness 里「验证码」就会变成已配置。
//
// 注意：这是**占位服务**，它返回的 token 上游一定不认。只用于打通链路、
// 验证"求解 → 提交 → 失败重试"这套逻辑，不能过真实验证码。

import { createServer } from "node:http";
import { randomUUID } from "node:crypto";

const argv = process.argv.slice(2);
const argOf = (name, fallback) => {
  const index = argv.indexOf(name);
  return index >= 0 && argv[index + 1] ? argv[index + 1] : fallback;
};
const PORT = Number(argOf("--port", "8792"));
// 故意要错一次再成功，用来验证客户端的轮询/重试逻辑
const FAIL_FIRST = !argv.includes("--always-ready");
const DELAY_MS = Number(argOf("--delay", "600"));

/** taskId → { createdAt, polls } */
const tasks = new Map();

const json = (res, status, value) => {
  const body = Buffer.from(JSON.stringify(value));
  res.writeHead(status, { "Content-Type": "application/json", "Content-Length": String(body.length) });
  res.end(body);
};

const server = createServer((req, res) => {
  const url = new URL(req.url, `http://127.0.0.1:${PORT}`);
  const path = url.pathname;

  if (path === "/" || path === "/health") {
    return json(res, 200, { ok: true, service: "mock-captcha-solver", tasks: tasks.size, failFirst: FAIL_FIRST });
  }

  if (path === "/turnstile" && req.method === "GET") {
    const sitekey = url.searchParams.get("sitekey") ?? "";
    if (!sitekey) return json(res, 400, { error: "sitekey required" });
    const id = randomUUID();
    tasks.set(id, { createdAt: Date.now(), polls: 0, sitekey });
    return json(res, 202, { task_id: id });
  }

  if (path === "/result" && req.method === "GET") {
    const id = url.searchParams.get("id") ?? "";
    const task = tasks.get(id);
    if (!task) return json(res, 404, { value: "CAPTCHA_FAIL" });

    const age = Date.now() - task.createdAt;
    task.polls += 1;

    if (age < DELAY_MS) return json(res, 200, { value: "CAPTCHA_NOT_READY" });
    if (FAIL_FIRST && task.polls === 1) {
      tasks.delete(id);
      return json(res, 200, { value: "CAPTCHA_FAIL" });
    }
    tasks.delete(id);
    return json(res, 200, { value: `mock-turnstile-${randomUUID()}` });
  }

  return json(res, 404, { error: "not found", path });
});

server.listen(PORT, "127.0.0.1", () => {
  console.log(`mock-captcha 已启动：http://127.0.0.1:${PORT}`);
  console.log(`  首轮失败  ${FAIL_FIRST ? "是（验证重试逻辑）" : "否"}`);
  console.log(`  出票延迟  ${DELAY_MS}ms`);
  console.log("");
  console.log("把 data/captchahub.json 配成：");
  console.log(JSON.stringify({ solverUrl: `http://127.0.0.1:${PORT}` }, null, 2));
});

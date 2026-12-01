// 占位邮箱服务：DuckMail 兼容的本地 mock。
//
//   node scripts/mock-mail-service.mjs --port 8791
//
// 用途：没有真实 catch-all 域名时，也能把「注册 → 收验证码」这条路走完。
// 它实现 DuckMailProvider 需要的那四个端点：
//
//   GET  /domains              → {"hydra:member":[{"domain":"mock.local"}]}
//   POST /accounts             → 建一个地址
//   POST /token                → 发 token
//   GET  /messages             → 收件箱（自带一封验证码邮件）
//   GET  /messages/<id>        → 邮件正文
//
// 把 data/mailhub.json 设成：
//   {"provider":"duckmail","base":"http://127.0.0.1:8791","domain":"mock.local"}
// 就能在 readiness 里看到「邮箱通道：已配置」。
//
// 注意：这是**占位服务**，只用于打通链路，不能收真实邮件。

import { createServer } from "node:http";
import { randomUUID } from "node:crypto";

const argv = process.argv.slice(2);
const argOf = (name, fallback) => {
  const index = argv.indexOf(name);
  return index >= 0 && argv[index + 1] ? argv[index + 1] : fallback;
};
const PORT = Number(argOf("--port", "8791"));
const DOMAIN = argOf("--domain", "mock.local");
const CODE = argOf("--code", "123456");

/** address → { id, password, token } */
const boxes = new Map();
/** address → [{ id, subject, text }] */
const inbox = new Map();

const json = (res, status, value) => {
  const body = Buffer.from(JSON.stringify(value));
  res.writeHead(status, { "Content-Type": "application/json", "Content-Length": String(body.length) });
  res.end(body);
};

const readBody = (req) =>
  new Promise((resolve) => {
    let raw = "";
    req.on("data", (chunk) => (raw += chunk));
    req.on("end", () => {
      try {
        resolve(raw ? JSON.parse(raw) : {});
      } catch {
        resolve({});
      }
    });
  });

const server = createServer(async (req, res) => {
  const url = new URL(req.url, `http://127.0.0.1:${PORT}`);
  const path = url.pathname;

  if (path === "/" || path === "/health") {
    return json(res, 200, { ok: true, service: "mock-mail", domain: DOMAIN, boxes: boxes.size });
  }

  if (path === "/domains" && req.method === "GET") {
    return json(res, 200, { "hydra:member": [{ domain: DOMAIN, isVerified: true }] });
  }

  if (path === "/accounts" && req.method === "POST") {
    const body = await readBody(req);
    const address = String(body.address ?? "").toLowerCase();
    if (!address) return json(res, 400, { error: "address required" });
    if (boxes.has(address)) return json(res, 409, { error: "address taken" });

    const box = { id: randomUUID(), password: String(body.password ?? ""), token: randomUUID() };
    boxes.set(address, box);
    // 注册流程会来取验证码；这里先塞一封，省得等
    inbox.set(address, [
      {
        id: randomUUID(),
        subject: "Verify your email",
        text: `Your verification code is ${CODE}. It expires in 10 minutes.`,
      },
    ]);
    return json(res, 201, { id: box.id, address });
  }

  if (path === "/token" && req.method === "POST") {
    const body = await readBody(req);
    const address = String(body.address ?? "").toLowerCase();
    const box = boxes.get(address);
    if (!box) return json(res, 401, { error: "unknown address" });
    return json(res, 200, { token: box.token, id: box.id });
  }

  if (path === "/messages" && req.method === "GET") {
    const address = String(url.searchParams.get("to") ?? "").toLowerCase();
    // DuckMail 用 token 定位收件箱；这里两种都认
    const auth = (req.headers.authorization ?? "").replace(/^Bearer\s+/i, "");
    const owner = address || [...boxes.entries()].find(([, box]) => box.token === auth)?.[0] || "";
    const rows = (inbox.get(owner) ?? []).map((item) => ({
      id: item.id,
      subject: item.subject,
      from: { address: "noreply@mock.local" },
    }));
    return json(res, 200, { "hydra:member": rows });
  }

  const messageMatch = /^\/messages\/([^/]+)$/.exec(path);
  if (messageMatch && req.method === "GET") {
    for (const rows of inbox.values()) {
      const found = rows.find((item) => item.id === messageMatch[1]);
      if (found) return json(res, 200, { id: found.id, subject: found.subject, text: found.text, html: "" });
    }
    return json(res, 404, { error: "not found" });
  }

  // 手工投递：测试用，往某个地址塞一封带指定验证码的信
  if (path === "/inject" && req.method === "POST") {
    const body = await readBody(req);
    const address = String(body.address ?? "").toLowerCase();
    const rows = inbox.get(address) ?? [];
    rows.push({
      id: randomUUID(),
      subject: String(body.subject ?? "Verify your email"),
      text: String(body.text ?? `Your verification code is ${CODE}.`),
    });
    inbox.set(address, rows);
    return json(res, 200, { ok: true, messages: rows.length });
  }

  return json(res, 404, { error: "not found", path });
});

server.listen(PORT, "127.0.0.1", () => {
  console.log(`mock-mail 已启动：http://127.0.0.1:${PORT}`);
  console.log(`  域名   ${DOMAIN}`);
  console.log(`  验证码 ${CODE}`);
  console.log("");
  console.log("把 data/mailhub.json 配成：");
  console.log(JSON.stringify({ provider: "duckmail", base: `http://127.0.0.1:${PORT}`, domain: DOMAIN }, null, 2));
});

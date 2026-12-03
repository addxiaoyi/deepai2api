// Croli 设备签名与反代的离线测试。
// 用自己生成的 P-256 密钥走完整签名/验签闭环，不读真实设备凭据；
// CroliRelay 的转发用假 fetchImpl 断言实际发往上游的 URL 与头。
import { test } from "node:test";
import assert from "node:assert/strict";
import { createHash, generateKeyPairSync, verify } from "node:crypto";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { CroliRelay, deviceSignHeaders } from "../src/croli-proxy.mjs";
import { CROLI_LINE } from "../src/line-croli.mjs";

const { privateKey, publicKey } = generateKeyPairSync("ec", { namedCurve: "prime256v1" });

/** 与实现一致：device_id = sha256(0x04 || X || Y).hex。 */
function deviceIdOf(keyObject) {
  const jwk = keyObject.export({ format: "jwk" });
  const point = Buffer.concat([
    Buffer.from([0x04]),
    Buffer.from(jwk.x, "base64url"),
    Buffer.from(jwk.y, "base64url"),
  ]);
  return createHash("sha256").update(point).digest("hex");
}

const deviceId = deviceIdOf(publicKey);
const identity = { privateKey, deviceId };

/** 按文档的六行规则重建签名串。 */
function canonicalString({ method, url, body, sk, headers }) {
  const rawBody = body == null ? Buffer.alloc(0) : Buffer.from(body);
  return [
    String(method).toUpperCase(),
    new URL(url).pathname,
    headers["x-croli-timestamp"],
    headers["x-croli-nonce"],
    createHash("sha256").update(rawBody).digest("hex"),
    createHash("sha256").update(Buffer.from(String(sk), "utf8")).digest("hex"),
  ].join("\n");
}

function verifyHeaders({ method, url, body, sk, headers }) {
  return verify(
    "sha256",
    Buffer.from(canonicalString({ method, url, body, sk, headers }), "utf8"),
    { key: publicKey, dsaEncoding: "der" },
    Buffer.from(headers["x-croli-signature"], "base64url"),
  );
}

test("deviceSignHeaders 只用注入的 identity，返回 4 个名字精确匹配的头", () => {
  const saved = process.env.CROLI_DEVICE_KEY_FILE;
  // 若实现偷偷去读系统凭据，这个必不存在的路径会让它抛错。
  process.env.CROLI_DEVICE_KEY_FILE = join(tmpdir(), "croli-missing-key-do-not-read.pem");

  try {
    const headers = deviceSignHeaders({
      sk: "csk_test_injected_001",
      method: "POST",
      url: "https://ds.croli.net/v1/chat/completions",
      body: '{"model":"gpt-6-luna"}',
      identity,
    });

    assert.deepEqual(Object.keys(headers).sort(), [
      "x-croli-device-id",
      "x-croli-nonce",
      "x-croli-signature",
      "x-croli-timestamp",
    ]);
    assert.equal(headers["x-croli-device-id"], deviceId);
  } finally {
    if (saved === undefined) delete process.env.CROLI_DEVICE_KEY_FILE;
    else process.env.CROLI_DEVICE_KEY_FILE = saved;
  }
});

test("同一 body 两次签名：nonce 不同、签名不同", () => {
  const args = {
    sk: "csk_test_replay_002",
    method: "POST",
    url: "https://ds.croli.net/v1/chat/completions",
    body: '{"model":"gpt-6-luna","messages":[]}',
    identity,
  };

  const first = deviceSignHeaders(args);
  const second = deviceSignHeaders(args);

  assert.notEqual(first["x-croli-nonce"], second["x-croli-nonce"]);
  assert.notEqual(first["x-croli-signature"], second["x-croli-signature"]);
});

test("timestamp 是 10 位数字字符串，device-id 是 64 位 hex", () => {
  const headers = deviceSignHeaders({
    sk: "csk_test_format_003",
    method: "POST",
    url: "https://ds.croli.net/v1/chat/completions",
    body: "{}",
    identity: { privateKey },
  });

  assert.match(headers["x-croli-timestamp"], /^\d{10}$/);
  assert.match(headers["x-croli-device-id"], /^[0-9a-f]{64}$/);
  assert.equal(headers["x-croli-device-id"], deviceId, "只给私钥时应现算出同一 deviceId");
  assert.doesNotMatch(headers["x-croli-signature"], /=/, "签名应为无 padding 的 base64url");
});

test("按六行规则重建签名串，ECDSA DER 验签必须通过", () => {
  const sk = "csk_test_verify_004";
  const method = "POST";
  const url = "https://ds.croli.net/v1/chat/completions";
  const body = '{"model":"gpt-6-luna","messages":[{"role":"user","content":"hi"}]}';

  const headers = deviceSignHeaders({ sk, method, url, body, identity });

  assert.equal(verifyHeaders({ method, url, body, sk, headers }), true);
});

test("pathname 不含 query：带 ?x=1 的 URL 按纯路径重建能验签通过", () => {
  const sk = "csk_test_query_005";
  const method = "POST";
  const url = "https://ds.croli.net/v1/chat/completions?x=1";
  const body = '{"model":"gpt-6-luna"}';

  const headers = deviceSignHeaders({ sk, method, url, body, identity });

  // 按 pathname 重建 → 通过。
  assert.equal(verifyHeaders({ method, url, body, sk, headers }), true);

  // 若把 query 也签进去，同一签名必须验不过，证明签名串里没有 query。
  const withQuery = [
    method,
    "/v1/chat/completions?x=1",
    headers["x-croli-timestamp"],
    headers["x-croli-nonce"],
    createHash("sha256").update(Buffer.from(body)).digest("hex"),
    createHash("sha256").update(Buffer.from(sk, "utf8")).digest("hex"),
  ].join("\n");
  assert.equal(
    verify(
      "sha256",
      Buffer.from(withQuery, "utf8"),
      { key: publicKey, dsaEncoding: "der" },
      Buffer.from(headers["x-croli-signature"], "base64url"),
    ),
    false,
  );
});

test("CroliRelay.acquire：池空时抛 status=503、code=no_account", () => {
  const relay = new CroliRelay({
    line: CROLI_LINE,
    pool: { pick: () => null },
  });

  assert.throws(
    () => relay.acquire(),
    (error) => {
      assert.equal(error.status, 503);
      assert.equal(error.code, "no_account");
      return true;
    },
  );
});

test("CroliRelay.forward：使用账号 Bearer、注入 4 个设备头、不透传调用方 authorization", async () => {
  const account = {
    id: "acc-1",
    email: "one@example.com",
    apiKey: "csk_test_account_key_006",
  };
  const results = [];
  const pool = {
    pick: ({ exclude = [] } = {}) => (exclude.includes(account.id) ? null : account),
    recordResult: (...args) => results.push(args),
  };

  const calls = [];
  const fetchImpl = async (url, options) => {
    calls.push({ url, options });
    return new Response(JSON.stringify({ id: "chatcmpl-test" }), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  };

  const relay = new CroliRelay({ line: CROLI_LINE, pool, fetchImpl, identity });
  const body = '{"model":"gpt-6-luna","messages":[{"role":"user","content":"ping"}]}';
  const callerHeaders = {
    authorization: "Bearer caller-token-should-not-pass",
    "x-api-key": "caller-extra-key",
    cookie: "caller-cookie",
    "content-type": "application/json",
    accept: "text/event-stream",
    "x-croli-device-id": "f".repeat(64),
  };

  const result = await relay.forward(
    { method: "POST", headers: callerHeaders },
    "/v1/chat/completions",
    { body, headers: callerHeaders },
  );

  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "https://ds.croli.net/v1/chat/completions");
  assert.equal(calls[0].options.method, "POST");
  assert.equal(calls[0].options.body, body, "原始字节应原样发给上游");

  const sent = calls[0].options.headers;
  assert.equal(sent.authorization, `Bearer ${account.apiKey}`);
  assert.notEqual(sent.authorization, callerHeaders.authorization);
  assert.equal(sent["x-api-key"], undefined, "调用方 x-api-key 不应透传");
  assert.equal(sent.cookie, undefined, "调用方 cookie 不应透传");
  assert.equal(sent.accept, "text/event-stream", "功能性头 accept 应保留");

  for (const name of [
    "x-croli-device-id",
    "x-croli-timestamp",
    "x-croli-nonce",
    "x-croli-signature",
  ]) {
    assert.equal(typeof sent[name], "string", `缺少设备头 ${name}`);
  }
  assert.equal(sent["x-croli-device-id"], deviceId, "设备头应由本次 identity 重新生成");
  assert.equal(
    verifyHeaders({
      method: "POST",
      url: calls[0].url,
      body: calls[0].options.body,
      sk: account.apiKey,
      headers: sent,
    }),
    true,
    "实际发往上游的请求应能用账号 apiKey 验签通过",
  );

  assert.equal(result.account, account);
  assert.equal(result.path, "/chat/completions");
  assert.equal(result.response.status, 200);
  assert.equal(results.length, 1, "成功请求应记录一次账号结果");
});

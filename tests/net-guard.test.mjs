// net-guard 的回归测试：重点覆盖「同一串字符在不同解析器里可能指向不同主机」的绕过写法，
// 以及 guardedFetch 的 DNS / 重定向二次校验。所有网络访问都打桩，绝不真连外网。
import test from "node:test";
import assert from "node:assert/strict";

import {
  PRIVATE_V4,
  PRIVATE_V6,
  NetGuardError,
  assertSafe,
  guardedFetch,
  inCidr,
  inspectUrl,
  isPrivateAddress,
  parseCidr,
} from "../src/net-guard.mjs";

// 公网 DNS 打桩：任何域名都返回一个真实公网地址（example.com 的旧 A 记录）
const PUBLIC_LOOKUP = async () => [{ address: "93.184.216.34", family: 4 }];

function expectCode(result, code) {
  assert.equal(result.ok, false, "应当被拒绝");
  assert.equal(result.reason, code);
}

async function expectReject(promise, code) {
  await assert.rejects(promise, (error) => {
    assert.ok(error instanceof NetGuardError, `期望 NetGuardError，实际 ${error?.name}: ${error?.message}`);
    assert.equal(error.code, code);
    return true;
  });
}

// ---------------------------------------------------------------------------
// 每种绕过写法各一条
// ---------------------------------------------------------------------------

test("绕过写法：http://127.0.0.1 点分四段回环被拒", () => {
  expectCode(inspectUrl("http://127.0.0.1/admin"), "PRIVATE_ADDRESS");
});

test("绕过写法：http://[::1] IPv6 回环被拒", () => {
  const result = inspectUrl("http://[::1]/");
  expectCode(result, "PRIVATE_ADDRESS");
});

test("绕过写法：http://2130706433 十进制整数 IP 被拒", () => {
  expectCode(inspectUrl("http://2130706433/"), "PRIVATE_ADDRESS");
});

test("绕过写法：http://0x7f000001 十六进制 IP 被拒", () => {
  expectCode(inspectUrl("http://0x7f000001/"), "PRIVATE_ADDRESS");
});

test("绕过写法：http://127.1 短写 IP 被拒", () => {
  expectCode(inspectUrl("http://127.1/"), "PRIVATE_ADDRESS");
});

test("绕过写法：http://0177.0.0.1 八进制 IP 被拒", () => {
  expectCode(inspectUrl("http://0177.0.0.1/"), "PRIVATE_ADDRESS");
});

test("绕过写法：http://[::ffff:127.0.0.1] IPv4 映射地址被拆出再判", () => {
  // WHATWG URL 会把它序列化成 [::ffff:7f00:1]，两种写法都必须被识别
  expectCode(inspectUrl("http://[::ffff:127.0.0.1]/"), "PRIVATE_ADDRESS");
  expectCode(inspectUrl("http://[::ffff:7f00:1]/"), "PRIVATE_ADDRESS");
});

test("绕过写法：云元数据地址 169.254.169.254 被拒", () => {
  expectCode(inspectUrl("http://169.254.169.254/latest/meta-data/"), "PRIVATE_ADDRESS");
});

test("绕过写法：localhost / metadata.google.internal / 单标签主机名被拒", () => {
  expectCode(inspectUrl("http://localhost:8080/"), "PRIVATE_ADDRESS");
  expectCode(inspectUrl("http://metadata.google.internal/computeMetadata/v1/"), "PRIVATE_ADDRESS");
  expectCode(inspectUrl("http://intranet/"), "PRIVATE_ADDRESS");
});

test("非 http(s) 协议：file:///etc/passwd 被拒（BAD_SCHEME）", () => {
  expectCode(inspectUrl("file:///etc/passwd"), "BAD_SCHEME");
  expectCode(inspectUrl("ftp://example.com/x"), "BAD_SCHEME");
  expectCode(inspectUrl("javascript:alert(1)"), "BAD_SCHEME");
});

test("URL 内嵌凭据被拒（BAD_SCHEME）", () => {
  expectCode(inspectUrl("http://user:pass@example.com/"), "BAD_SCHEME");
});

test("解析器差异：authority 里的反斜杠被拒（http://example.com\\@127.0.0.1/）", () => {
  // WHATWG 把 \ 当 /，Python urlsplit 会把 @ 后面的 127.0.0.1 当主机 —— 不允许这种歧义
  expectCode(inspectUrl("http://example.com\\@127.0.0.1/"), "BAD_SCHEME");
  expectCode(inspectUrl("http://127.0.0.1\\.evil.com/"), "BAD_SCHEME");
});

// ---------------------------------------------------------------------------
// 地址段 / CIDR 边界
// ---------------------------------------------------------------------------

test("isPrivateAddress 覆盖必选 IPv4 段与公网反例", () => {
  const privates = [
    "0.1.2.3", "10.1.2.3", "100.64.0.1", "127.0.0.1", "169.254.169.254",
    "172.16.5.4", "172.31.255.255", "192.0.0.9", "192.0.2.1", "192.168.1.1",
    "198.18.0.1", "198.19.255.255", "198.51.100.7", "203.0.113.9",
    "224.0.0.1", "240.0.0.1", "255.255.255.255",
  ];
  for (const ip of privates) assert.equal(isPrivateAddress(ip), true, ip);

  const publics = [
    "8.8.8.8", "1.1.1.1", "93.184.216.34",
    "100.63.255.255", "172.32.0.1", "198.20.0.1", "223.255.255.254",
  ];
  for (const ip of publics) assert.equal(isPrivateAddress(ip), false, ip);
});

test("isPrivateAddress 覆盖必选 IPv6 段、映射地址与公网反例", () => {
  const privates = [
    "::", "::1", "fc00::1", "fdff:ffff::1", "fe80::1", "febf::1", "ff02::1",
    "::ffff:127.0.0.1", "::ffff:192.168.0.1", "::127.0.0.1",
  ];
  for (const ip of privates) assert.equal(isPrivateAddress(ip), true, ip);

  const publics = ["2606:4700:4700::1111", "2001:4860:4860::8888", "::ffff:8.8.8.8"];
  for (const ip of publics) assert.equal(isPrivateAddress(ip), false, ip);
});

test("isPrivateAddress 对无法解析的输入 fail-closed（按私网处理）", () => {
  assert.equal(isPrivateAddress("not-an-ip"), true);
  assert.equal(isPrivateAddress(""), true);
  assert.equal(isPrivateAddress(undefined), true);
});

test("parseCidr：base 掩掉主机位，family/bits 正确", () => {
  const net = parseCidr("192.168.1.77/24");
  assert.equal(net.family, 4);
  assert.equal(net.bits, 24);
  assert.equal(net.base, 3232235776n); // 192.168.1.0
  assert.equal(parseCidr("10.0.0.1").bits, 32); // 不写前缀默认主机位
  assert.equal(parseCidr("::/0").bits, 0);
  assert.equal(parseCidr("fc00::/7").family, 6);
  assert.equal(parseCidr("::1/128").base, 1n);
  assert.throws(() => parseCidr("10.0.0.0/33"), TypeError);
  assert.throws(() => parseCidr("not-a-cidr/8"), TypeError);
});

test("inCidr：/32、/0、IPv6 边界与跨族映射", () => {
  assert.equal(inCidr("10.0.0.1", "10.0.0.0/8"), true);
  assert.equal(inCidr("11.0.0.1", "10.0.0.0/8"), false);
  // /32 只匹配唯一地址
  assert.equal(inCidr("10.0.0.1", "10.0.0.0/32"), false);
  assert.equal(inCidr("10.0.0.0", "10.0.0.0/32"), true);
  // /0 匹配一切
  assert.equal(inCidr("255.255.255.255", "0.0.0.0/0"), true);
  assert.equal(inCidr("::1", "::/0"), true);
  assert.equal(inCidr("::1", "::1/128"), true);
  assert.equal(inCidr("2001:db8::1", "::1/128"), false);
  // 映射地址按低 32 位参与 IPv4 前缀比较
  assert.equal(inCidr("::ffff:192.168.1.9", "192.168.0.0/16"), true);
  assert.equal(inCidr("::ffff:8.8.8.8", "192.168.0.0/16"), false);
  // 外部脏数据不抛，直接 false
  assert.equal(inCidr("not-an-ip", "10.0.0.0/8"), false);
});

test("导出的地址段清单包含任务要求的全部条目", () => {
  const needV4 = [
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
    "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24", "192.168.0.0/16",
    "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
  ];
  for (const cidr of needV4) assert.ok(PRIVATE_V4.includes(cidr), `缺少 ${cidr}`);
  const needV6 = ["::1/128", "::/128", "fc00::/7", "fe80::/10", "ff00::/8", "::ffff:0:0/96"];
  for (const cidr of needV6) assert.ok(PRIVATE_V6.includes(cidr), `缺少 ${cidr}`);
});

// ---------------------------------------------------------------------------
// 开关 / 端口
// ---------------------------------------------------------------------------

test("allowPrivate 开关：默认拒回环，打开后放行", () => {
  expectCode(inspectUrl("http://127.0.0.1:8080/x"), "PRIVATE_ADDRESS");
  const allowed = inspectUrl("http://127.0.0.1:8080/x", { allowPrivate: true });
  assert.equal(allowed.ok, true);
  assert.equal(allowed.host, "127.0.0.1");
  assert.equal(allowed.port, 8080);
  assert.equal(allowed.isIpLiteral, true);
});

test("allowHosts 只精确放行列出的主机，不放开其它私网地址", () => {
  const allowed = inspectUrl("http://127.0.0.1:9000/", { allowHosts: ["127.0.0.1"] });
  assert.equal(allowed.ok, true);
  expectCode(inspectUrl("http://10.0.0.1/", { allowHosts: ["127.0.0.1"] }), "PRIVATE_ADDRESS");
});

test("端口白名单：默认端口参与比较，非白名单端口 BAD_PORT", () => {
  expectCode(inspectUrl("http://example.com:8080/x", { allowPorts: [80, 443] }), "BAD_PORT");
  assert.equal(inspectUrl("https://example.com/x", { allowPorts: [443] }).ok, true); // 缺省 443
  expectCode(inspectUrl("https://example.com/x", { allowPorts: [8443] }), "BAD_PORT");
  expectCode(inspectUrl("http://example.com:99999/"), "BAD_PORT"); // URL 构造器会抛，先映射成 BAD_PORT
});

// ---------------------------------------------------------------------------
// guardedFetch
// ---------------------------------------------------------------------------

test("公网 URL 正常通过，且强制 redirect: manual", async () => {
  const calls = [];
  const fetchImpl = async (url, init) => {
    calls.push({ url, init });
    return new Response("ok", { status: 200, headers: { "content-type": "text/plain" } });
  };

  const response = await guardedFetch(
    "https://example.com/api",
    { headers: { authorization: "Bearer t" } },
    { lookup: PUBLIC_LOOKUP, fetchImpl },
  );

  assert.equal(response.status, 200);
  assert.equal(await response.text(), "ok");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "https://example.com/api");
  assert.equal(calls[0].init.redirect, "manual");
});

test("DNS 解析到私网被拒（注入 lookup，发出请求前就拦下）", async () => {
  let fetched = false;
  const lookup = async () => [{ address: "10.0.0.7", family: 4 }];
  const fetchImpl = async () => {
    fetched = true;
    return new Response("leak");
  };

  await expectReject(
    guardedFetch("https://rebind.example/x", {}, { lookup, fetchImpl }),
    "PRIVATE_ADDRESS",
  );
  assert.equal(fetched, false, "DNS 已判定私网，绝不能发出请求");
});

test("DNS 多地址里混入一条私网也整体拒绝", async () => {
  const lookup = async () => [
    { address: "93.184.216.34", family: 4 },
    { address: "127.0.0.1", family: 4 },
  ];
  await expectReject(
    guardedFetch("https://mixed.example/x", {}, {
      lookup,
      fetchImpl: async () => new Response("leak"),
    }),
    "PRIVATE_ADDRESS",
  );
});

test("DNS 解析失败映射为 DNS_FAILED", async () => {
  const lookup = (host, options, callback) => {
    callback(Object.assign(new Error("getaddrinfo ENOTFOUND"), { code: "ENOTFOUND" }));
  };
  await expectReject(
    guardedFetch("https://missing.example/x", {}, {
      lookup,
      fetchImpl: async () => new Response("unreachable"),
    }),
    "DNS_FAILED",
  );
});

test("lookup 同步返回数组的桩也能识别（不会误把句柄当结果）", async () => {
  const lookup = () => [{ address: "10.0.0.9", family: 4 }];
  await expectReject(
    guardedFetch("https://sync.example/x", {}, {
      lookup,
      fetchImpl: async () => new Response("leak"),
    }),
    "PRIVATE_ADDRESS",
  );
});

test("重定向到私网被拒：Location 重新走 URL + DNS 校验", async () => {
  let calls = 0;
  const fetchImpl = async () => {
    calls += 1;
    return new Response(null, {
      status: 302,
      headers: { location: "http://169.254.169.254/latest/meta-data/" },
    });
  };

  await expectReject(
    guardedFetch("https://example.com/start", {}, { lookup: PUBLIC_LOOKUP, fetchImpl }),
    "PRIVATE_ADDRESS",
  );
  assert.equal(calls, 1, "落地地址未通过校验，不能发起第二跳");
});

test("重定向到解析为私网的域名同样被拒（每一跳都做 DNS 校验）", async () => {
  let calls = 0;
  const lookup = async (host) => (host === "rebind.example"
    ? [{ address: "192.168.1.50", family: 4 }]
    : [{ address: "93.184.216.34", family: 4 }]);
  const fetchImpl = async () => {
    calls += 1;
    return new Response(null, {
      status: 302,
      headers: { location: "https://rebind.example/x" },
    });
  };

  await expectReject(
    guardedFetch("https://example.com/start", {}, { lookup, fetchImpl }),
    "PRIVATE_ADDRESS",
  );
  assert.equal(calls, 1, "第二跳解析到私网，不能发出请求");
});

test("超过 3 次重定向抛 TOO_MANY_REDIRECTS（允许 3 跳）", async () => {
  let hits = 0;
  const fetchImpl = async () => {
    hits += 1;
    return new Response(null, {
      status: 302,
      headers: { location: "https://example.com/loop" },
    });
  };

  await expectReject(
    guardedFetch("https://example.com/loop", {}, { lookup: PUBLIC_LOOKUP, fetchImpl }),
    "TOO_MANY_REDIRECTS",
  );
  // 首次请求 + 3 次跟随，第 4 个 302 触发上限
  assert.equal(hits, 4);
});

test("相对 Location 正常跟随，且 302 把 POST 改写成 GET 并丢弃 body", async () => {
  const calls = [];
  const fetchImpl = async (url, init) => {
    calls.push({ url, init });
    if (calls.length === 1) {
      return new Response(null, { status: 302, headers: { location: "/next" } });
    }
    return new Response("done", { status: 200 });
  };

  const response = await guardedFetch(
    "https://example.com/start",
    { method: "POST", body: "payload", headers: { "content-type": "text/plain", authorization: "Bearer t" } },
    { lookup: PUBLIC_LOOKUP, fetchImpl },
  );

  assert.equal(await response.text(), "done");
  assert.equal(calls[1].url, "https://example.com/next");
  assert.equal(calls[1].init.method, "GET");
  assert.equal(calls[1].init.body, undefined);
  // 同源跳转保留凭据头
  assert.equal(new Headers(calls[1].init.headers).get("authorization"), "Bearer t");
});

test("跨源重定向剥离鉴权头，保留普通头", async () => {
  const seen = [];
  const fetchImpl = async (url, init) => {
    seen.push({ url, headers: new Headers(init.headers) });
    if (seen.length === 1) {
      return new Response(null, { status: 307, headers: { location: "https://other.example/next" } });
    }
    return new Response("ok", { status: 200 });
  };

  await guardedFetch(
    "https://example.com/start",
    { headers: { authorization: "Bearer secret", cookie: "sid=1", "x-trace": "abc" } },
    { lookup: PUBLIC_LOOKUP, fetchImpl },
  );

  assert.equal(seen.length, 2);
  assert.equal(seen[1].headers.get("authorization"), null);
  assert.equal(seen[1].headers.get("cookie"), null);
  assert.equal(seen[1].headers.get("x-trace"), "abc");
});

test("allowPrivate 下 guardedFetch 跳过 DNS 直接访问回环", async () => {
  let dnsCalls = 0;
  const response = await guardedFetch(
    "http://127.0.0.1:8080/health",
    {},
    {
      allowPrivate: true,
      lookup: async () => {
        dnsCalls += 1;
        return [];
      },
      fetchImpl: async (url) => new Response(`hit:${url}`, { status: 200 }),
    },
  );
  assert.equal(await response.text(), "hit:http://127.0.0.1:8080/health");
  assert.equal(dnsCalls, 0);
});

test("assertSafe 返回 URL，不安全时抛 NetGuardError 并带 code", () => {
  const url = assertSafe("https://example.com/x");
  assert.ok(url instanceof URL);
  assert.equal(url.hostname, "example.com");
  assert.throws(
    () => assertSafe("http://127.0.0.1/"),
    (error) => error instanceof NetGuardError && error.code === "PRIVATE_ADDRESS",
  );
});
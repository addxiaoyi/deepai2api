// 出口 IP 打分：验证等级硬规则、滥用分归一化、探针回退、代理脱敏和批量并发。
// 全部用假 fetchImpl，不联网、不打真实接口。

import { test } from "node:test";
import assert from "node:assert/strict";

import {
  IP_GRADES,
  gradeFromSignals,
  maskProxyUrl,
  parseAbuseScore,
  scoreBatch,
  scoreIp,
} from "../src/ip-score.mjs";

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

/** 一份典型的 api.ipapi.is 响应：日本住宅宽带、ASN 滥用率 0.3%。 */
function ipapiPayload(overrides = {}) {
  return {
    ip: "203.0.113.9",
    is_datacenter: false,
    is_proxy: false,
    is_tor: false,
    location: { country: "Japan", country_code: "JP" },
    asn: { asn: 2516, org: "KDDI", abuser_score: "0.3%" },
    company: { name: "KDDI", type: "isp", abuser_score: "0.3%" },
    ...overrides,
  };
}

test("IP_GRADES 从好到坏固定顺序", () => {
  assert.deepEqual(IP_GRADES, ["S", "A", "B", "C", "D"]);
});

test("parseAbuseScore 三种输入都归一到 0..1", () => {
  assert.equal(parseAbuseScore("42%"), 0.42);
  assert.equal(parseAbuseScore(0.42), 0.42);
  assert.equal(parseAbuseScore(42), 0.42);
  assert.equal(parseAbuseScore("0.42"), 0.42);
});

test("parseAbuseScore 边界与脏数据", () => {
  assert.equal(parseAbuseScore(null), 0);
  assert.equal(parseAbuseScore(""), 0);
  assert.equal(parseAbuseScore("n/a"), 0);
  assert.equal(parseAbuseScore(-3), 0);
  assert.equal(parseAbuseScore(100), 1);
  assert.equal(parseAbuseScore(1), 1);
  assert.equal(parseAbuseScore("0.5%"), 0.005);
});

test("住宅 + 低滥用 + 目标国匹配 → S/A", () => {
  const result = gradeFromSignals({ abuseScore: 0.01, country: "JP", targetCountry: "JP" });
  assert.ok(["S", "A"].includes(result.grade), `实际等级 ${result.grade}`);
  assert.ok(result.score >= 65);
  // 1% 滥用分也要如实写进 reasons，但扣分很轻，不影响 S。
  assert.deepEqual(result.reasons, ["滥用分 1%"]);

  // 完全干净时没有可展示的扣分项。
  assert.deepEqual(gradeFromSignals({ country: "JP", targetCountry: "JP" }).reasons, []);

  // 国家名和代码混用也要能匹配：ipapi.is 给 "Japan"，ip-api.com 给 "JP"。
  assert.equal(gradeFromSignals({ country: "Japan", targetCountry: "JP" }).grade, "S");
});

test("机房 IP 最高只能 B", () => {
  const result = gradeFromSignals({ isDatacenter: true });
  assert.equal(result.grade, "B");
  assert.ok(result.score <= 64, "等级压到 B 后分数也要落在 B 区间");
  assert.ok(result.reasons.includes("机房 IP"));
});

test("滥用分 0.9 → D", () => {
  const result = gradeFromSignals({ abuseScore: 0.9 });
  assert.equal(result.grade, "D");
  assert.ok(result.score <= 24);
  assert.ok(result.reasons.includes("滥用分 90%"));
});

test("Tor 出口 → D", () => {
  const result = gradeFromSignals({ isTor: true });
  assert.equal(result.grade, "D");
  assert.ok(result.reasons.includes("Tor 出口"));
});

test("公共代理 / VPN 最高 C", () => {
  const result = gradeFromSignals({ isProxy: true });
  assert.equal(result.grade, "C");
  assert.ok(result.score <= 44);
});

test("滥用分分档：0.3 → B，0.6 → C", () => {
  assert.equal(gradeFromSignals({ abuseScore: 0.3 }).grade, "B");
  assert.equal(gradeFromSignals({ abuseScore: 0.6 }).grade, "C");
});

test("出口国与目标国不一致 → 最高 B 且写明原因", () => {
  const result = gradeFromSignals({ country: "US", targetCountry: "JP" });
  assert.equal(result.grade, "B");
  assert.ok(result.reasons.some((reason) => reason.includes("不一致")));
});

test("reasons 直接给面板展示：机房 + 滥用分", () => {
  const result = gradeFromSignals({ isDatacenter: true, abuseScore: 0.62 });
  assert.equal(result.grade, "C", "滥用 >0.5 的档位比机房上限更差，最终是 C");
  assert.deepEqual(result.reasons, ["机房 IP", "滥用分 62%"]);
});

test("未知风控标签按 -5 处理，原型链上的键也不能把分数算成 NaN", () => {
  const result = gradeFromSignals({ riskTags: ["__proto__", "unknown-thing"] });
  assert.ok(Number.isFinite(result.score), `分数不能是 ${result.score}`);
  assert.equal(result.score, 90);
  assert.ok(result.reasons.some((reason) => reason.includes("unknown-thing")));
});

test("scoreIp：住宅出口拿到完整信号并给出 S/A", async () => {
  const fetchImpl = async (url) => {
    if (String(url).includes("api.ipapi.is")) return jsonResponse(ipapiPayload());
    return jsonResponse({ status: "fail" }, 500);
  };

  const result = await scoreIp({
    proxyUrl: "http://user:pass@127.0.0.1:8080",
    fetchImpl,
    targetCountry: "JP",
  });

  assert.equal(result.ok, true);
  assert.equal(result.ip, "203.0.113.9");
  assert.equal(result.country, "JP");
  assert.equal(result.asn, "AS2516");
  assert.ok(Math.abs(result.abuseScore - 0.003) < 1e-12);
  assert.ok(["S", "A"].includes(result.grade), `实际等级 ${result.grade}`);
  assert.equal(result.proxyUrl, "http://user:***@127.0.0.1:8080");
  assert.ok(!JSON.stringify(result).includes("pass@"));
});

test("第一个探针挂了，第二个成功也算数", async () => {
  const calls = [];
  const fetchImpl = async (url) => {
    calls.push(String(url));
    if (String(url).includes("ipapi.is")) return new Response("upstream down", { status: 503 });
    if (String(url).includes("ip-api.com")) {
      return jsonResponse({
        status: "success",
        query: "198.51.100.7",
        country: "United States",
        countryCode: "US",
        as: "AS7922 Comcast",
        isp: "Comcast",
        hosting: false,
        proxy: false,
      });
    }
    return jsonResponse({ ip: "198.51.100.7" });
  };

  const result = await scoreIp({ fetchImpl });
  assert.equal(result.ok, true);
  assert.equal(result.ip, "198.51.100.7");
  assert.equal(result.asn, "AS7922");
  assert.equal(result.source, "ip-api.com");
  assert.ok(calls.length >= 2);
});

test("所有探针失败 → ok:false、等级 D，不抛异常", async () => {
  const fetchImpl = async () => {
    throw new Error("connect ECONNREFUSED");
  };

  const result = await scoreIp({
    proxyUrl: "http://u:s3cr3t@127.0.0.1:9",
    fetchImpl,
    timeoutMs: 200,
  });

  assert.equal(result.ok, false);
  assert.equal(result.grade, "D");
  assert.equal(result.score, 0);
  assert.match(result.error, /ECONNREFUSED|探测/);
  assert.ok(!JSON.stringify(result).includes("s3cr3t@"));
});

test("每个探针都带 AbortSignal 超时，超时后继续下一个", async () => {
  let seen = 0;
  const fetchImpl = (url, init) => {
    assert.ok(init?.signal instanceof AbortSignal, "fetch 必须拿到 AbortSignal");
    seen += 1;
    return new Promise((resolve, reject) => {
      init.signal.addEventListener("abort", () => reject(init.signal.reason), { once: true });
    });
  };

  const started = Date.now();
  const result = await scoreIp({
    fetchImpl,
    timeoutMs: 30,
    probes: ["https://probe-one.example/", "https://probe-two.example/"],
  });

  assert.equal(result.ok, false);
  assert.equal(seen, 2, "两个探针都要试过");
  assert.ok(Date.now() - started < 1500, "超时应该很快返回");
  assert.match(result.error, /超时/);
});

test("maskProxyUrl 不泄露密码，空代理显示 direct", () => {
  assert.equal(
    maskProxyUrl("http://alice:s3cr3t@proxy.example.com:8080"),
    "http://alice:***@proxy.example.com:8080",
  );
  assert.equal(maskProxyUrl("socks5://bob:hunter2@10.0.0.2:1080"), "socks5://bob:***@10.0.0.2:1080");
  assert.equal(maskProxyUrl(""), "direct");
  assert.equal(maskProxyUrl("http://proxy.example.com:3128"), "http://proxy.example.com:3128");
});

test("scoreBatch 并发不超过 concurrency，结果按输入顺序且脱敏", async () => {
  let inflight = 0;
  let peak = 0;
  const fetchImpl = async () => {
    inflight += 1;
    peak = Math.max(peak, inflight);
    await new Promise((resolve) => setTimeout(resolve, 15));
    inflight -= 1;
    return jsonResponse(ipapiPayload({ ip: "203.0.113.1" }));
  };

  const urls = Array.from(
    { length: 9 },
    (_, index) => `http://user:pass@10.0.0.${index + 1}:8080`,
  );
  const rows = await scoreBatch(urls, { concurrency: 3, fetchImpl, timeoutMs: 2000 });

  assert.equal(rows.length, urls.length);
  assert.ok(peak <= 3, `并发峰值 ${peak} 超过上限`);
  assert.deepEqual(
    rows.map((row) => row.proxyUrl),
    urls.map((url) => url.replace(":pass@", ":***@")),
  );
  assert.ok(rows.every((row) => row.ok && row.grade === "S"));
});

test("scoreBatch 单条失败不会拖垮整批", async () => {
  const fetchImpl = async () => {
    throw new Error("boom");
  };

  const rows = await scoreBatch(
    ["http://a:b@1.1.1.1:1", "http://a:b@2.2.2.2:2"],
    { concurrency: 2, fetchImpl, timeoutMs: 100 },
  );

  assert.equal(rows.length, 2);
  assert.ok(rows.every((row) => row.ok === false && row.grade === "D"));
  assert.ok(rows.every((row) => !JSON.stringify(row).includes(":b@")));
});

test("探测目标可配置，且仍然任一成功即可", async () => {
  const calls = [];
  const fetchImpl = async (url) => {
    calls.push(String(url));
    if (String(url).includes("one.example")) return new Response("nope", { status: 500 });
    return jsonResponse({
      ip: "198.51.100.10",
      country_code: "US",
      is_datacenter: false,
      abuser_score: 0,
    });
  };

  const result = await scoreIp({
    fetchImpl,
    probes: ["https://one.example/", "https://two.example/"],
  });

  assert.equal(result.ok, true);
  assert.equal(result.ip, "198.51.100.10");
  assert.equal(result.country, "US");
  assert.equal(result.source, "two.example");
  assert.equal(calls.length, 2);
});

test("只剩 ipify 时按 IP 补查情报", async () => {
  const fetchImpl = async (url) => {
    const text = String(url);
    if (text.includes("api.ipify.org")) return jsonResponse({ ip: "198.51.100.20" });
    if (text.includes("json/198.51.100.20")) {
      return jsonResponse({
        status: "success",
        query: "198.51.100.20",
        countryCode: "DE",
        as: "AS3320 Deutsche Telekom",
        isp: "Deutsche Telekom",
        hosting: false,
        proxy: false,
      });
    }
    return new Response("down", { status: 500 });
  };

  const result = await scoreIp({ fetchImpl });
  assert.equal(result.ok, true);
  assert.equal(result.ip, "198.51.100.20");
  assert.equal(result.country, "DE");
  assert.equal(result.source, "ip-api.com(补查)");
});

test("只拿到 IP 且补查失败时封顶 B", async () => {
  const fetchImpl = async (url) => {
    if (String(url).includes("api.ipify.org")) return jsonResponse({ ip: "198.51.100.30" });
    return new Response("down", { status: 500 });
  };

  const result = await scoreIp({ fetchImpl });
  assert.equal(result.ok, true);
  assert.equal(result.grade, "B");
  assert.ok(result.score <= 64);
  assert.ok(result.reasons.includes("情报缺失（仅探到出口 IP）"));
});

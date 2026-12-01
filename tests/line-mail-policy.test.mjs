// 邮箱策略的回归：这张表是"哪条线能用什么邮箱"的唯一来源，写错了会误导配置。

import { test } from "node:test";
import assert from "node:assert/strict";

import { LINE_MAIL_POLICY, mailFitsLine, mailPolicySummary, MAIL_KINDS } from "../src/line-mail.mjs";

const IDS = [
  "agnes", "kilo", "oneai", "quadcode", "cerebras", "opencode-zen",
  "requesty", "unorouter", "giteeai", "pollinations", "cleverai",
  "gabai", "jevai", "allmodels", "poe", "proxyscrape", "deepai",
  "amd", "quickwork", "aws", "apple",
];

test("21 条线都有邮箱策略", () => {
  const missing = IDS.filter((id) => !LINE_MAIL_POLICY[id]);
  assert.deepEqual(missing, []);
});

test("每条策略的 accepts 只用合法取值", () => {
  const allowed = new Set(["ok", "blocked", "unknown", "n/a"]);
  const bad = [];
  for (const id of IDS) {
    const policy = LINE_MAIL_POLICY[id];
    for (const kind of ["domain", "gmail", "icloud", "outlook"]) {
      if (!allowed.has(policy.accepts[kind])) bad.push(`${id}.${kind}=${policy.accepts[kind]}`);
    }
  }
  assert.deepEqual(bad, []);
});

test("每条策略都有 note 和 docs", () => {
  const bad = IDS.filter((id) => !LINE_MAIL_POLICY[id].note || !LINE_MAIL_POLICY[id].docs);
  assert.deepEqual(bad, []);
});

test("allmodels 明确拒绝 Gmail（这是实测结论，不能丢）", () => {
  assert.equal(LINE_MAIL_POLICY.allmodels.accepts.gmail, "blocked");
  assert.equal(LINE_MAIL_POLICY.allmodels.accepts.domain, "ok");
});

test("deepai 只认社交登录，域名邮箱不行", () => {
  assert.equal(LINE_MAIL_POLICY.deepai.accepts.domain, "blocked");
  assert.equal(LINE_MAIL_POLICY.deepai.accepts.gmail, "ok");
  assert.equal(LINE_MAIL_POLICY.deepai.accepts.icloud, "ok");
});

test("匿名线标记为不需要邮箱", () => {
  for (const id of ["pollinations", "quickwork"]) {
    assert.equal(LINE_MAIL_POLICY[id].accepts.domain, "n/a");
  }
});

test("mailFitsLine：域名邮箱配 allmodels 是适配的（它拒的是 Gmail，不是自有域）", () => {
  const verdict = mailFitsLine("allmodels", "imap");
  assert.equal(verdict.fits, true);
  // Gmail 被拒这件事由策略表表达
  assert.equal(LINE_MAIL_POLICY.allmodels.accepts.gmail, "blocked");
});

test("mailFitsLine：域名邮箱配 agnes 判为适配", () => {
  assert.equal(mailFitsLine("agnes", "imap").fits, true);
});

test("mailFitsLine：Outlook provider 按 outlook 判断", () => {
  // deepai 不接受 outlook 邮箱做注册（只认社交）
  assert.equal(mailFitsLine("deepai", "outlook").fits, false);
});

test("summary 正确分组", () => {
  const summary = mailPolicySummary();
  assert.equal(summary.total, 21);
  assert.deepEqual(summary.domainOnly, ["allmodels"]);
  assert.deepEqual(summary.socialOnly, ["deepai"]);
  assert.ok(summary.needsPhone.includes("aws"));
  assert.ok(summary.needsPhone.includes("apple"));
  assert.deepEqual(summary.noMail.sort(), ["pollinations", "quickwork"]);
});

test("MAIL_KINDS 覆盖四种邮箱 + none", () => {
  for (const key of ["domain", "gmail", "icloud", "outlook", "none"]) {
    assert.ok(MAIL_KINDS[key], `缺 ${key}`);
  }
});

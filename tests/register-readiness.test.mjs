// 注册前置检查的回归。
//
// 这一层的价值就是「不骗人」：没配邮箱就必须报没配，不能因为文件不存在就崩，
// 也不能把密码回显到响应里。

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import {
  checkRegistrarTool,
  readCaptchaConfig,
  readMailConfig,
  readinessFor,
  readinessReport,
} from "../src/register-readiness.mjs";

function sandbox() {
  const root = mkdtempSync(join(tmpdir(), "readiness-"));
  mkdirSync(join(root, "data"), { recursive: true });
  return root;
}

test("没有 mailhub.json 时报告未配置，而不是抛错", () => {
  const root = sandbox();
  const mail = readMailConfig(root);
  assert.equal(mail.present, false);
  assert.equal(mail.configured, false);
  assert.equal(mail.provider, null);
});

test("IMAP 三要素齐全才算配置好", () => {
  const root = sandbox();
  writeFileSync(
    join(root, "data", "mailhub.json"),
    JSON.stringify({ provider: "imap", host: "imap.example.com", user: "box@example.com", password: "secret" }),
  );
  const mail = readMailConfig(root);
  assert.equal(mail.configured, true);
  assert.equal(mail.provider, "imap");
  // 密码绝不能出现在返回值里
  assert.equal(JSON.stringify(mail).includes("secret"), false);
  assert.equal(mail.detail.hasPassword, true);
});

test("IMAP 缺密码就是没配好", () => {
  const root = sandbox();
  writeFileSync(
    join(root, "data", "mailhub.json"),
    JSON.stringify({ provider: "imap", host: "imap.example.com", user: "box@example.com" }),
  );
  assert.equal(readMailConfig(root).configured, false);
});

test("验证码：没有 captchahub.json 就是没配", () => {
  const root = sandbox();
  const captcha = readCaptchaConfig(root);
  assert.equal(captcha.configured, false);
  assert.deepEqual(captcha.cloudProviders, []);
});

test("验证码：有云端 key 就算能解", () => {
  const root = sandbox();
  writeFileSync(
    join(root, "data", "captchahub.json"),
    JSON.stringify({ providers: { capsolver: { key: "abc" }, nocaptcha: { key: "" } } }),
  );
  const captcha = readCaptchaConfig(root);
  assert.equal(captcha.configured, true);
  assert.deepEqual(captcha.cloudProviders, ["capsolver"]);
});

test("注册机工具存在性按 tools/<id>-reg/<module>/cli.py 判断", () => {
  const root = sandbox();
  const line = { id: "demo-line", envPrefix: "DEMO_" };
  assert.equal(checkRegistrarTool(root, line).present, false);

  mkdirSync(join(root, "tools", "demo-line-reg", "demo_line_reg"), { recursive: true });
  writeFileSync(join(root, "tools", "demo-line-reg", "demo_line_reg", "cli.py"), "");
  assert.equal(checkRegistrarTool(root, line).present, true);
});

test("匿名/无需注册的线直接算就绪", () => {
  const root = sandbox();
  const mail = readMailConfig(root);
  const captcha = readCaptchaConfig(root);
  for (const type of ["none", "external"]) {
    const result = readinessFor(root, { id: "kilo", envPrefix: "KILO_", registrarType: type }, mail, captcha);
    assert.equal(result.ready, true, `${type} 不该要求邮箱和验证码`);
    assert.deepEqual(result.blockers, []);
  }
});

test("浏览器注册线缺三样就报三条", () => {
  const root = sandbox();
  const mail = readMailConfig(root);
  const captcha = readCaptchaConfig(root);
  const result = readinessFor(root, { id: "demo", envPrefix: "DEMO_", registrarType: "browser" }, mail, captcha);
  assert.equal(result.ready, false);
  assert.equal(result.blockers.length, 3);
  assert.ok(result.blockers.some((text) => text.includes("注册机未安装")));
  assert.ok(result.blockers.some((text) => text.includes("邮箱")));
  assert.ok(result.blockers.some((text) => text.includes("验证码")));
});

test("全量报告给出 ready/total 和每条线的 blockers", () => {
  const root = sandbox();
  const report = readinessReport(root, [
    { id: "kilo", name: "Kilo", envPrefix: "KILO_", registrarType: "none" },
    { id: "x", name: "X", envPrefix: "X_", registrarType: "browser" },
  ]);
  assert.equal(report.total, 2);
  assert.equal(report.ready, 1);
  assert.equal(report.lines.length, 2);
  assert.equal(report.lines[0].ready, true);
  assert.equal(report.lines[1].ready, false);
});
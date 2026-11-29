import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import {
  PATTERNS,
  REGISTRAR_TARGETS,
  applyActions,
  assessSnapshot,
  diffSnapshots,
  extractSignals,
  makeSnapshot,
  planActions,
  planRegistrarActions,
  readOverlay,
} from "../src/introspect.mjs";

const AWS_HTML = `
  <script src="/v2/assets/_next/static/chunks/pages/signup-980a3d0f43e40474.js"></script>
  <div data-testid="collect-email-submit-button">Verify email address</div>
  <div data-testid="create-password-submit-button">Create</div>
  <input id="emailAddress" name="emailAddress" />
`;

const AWS_JS = `
  let r = { ...e, csrf: rm(), metadata1: await D$() };
  fetch("/signup", { method: "POST", body: JSON.stringify({ emailAddress, accountName, password,
    captchaStatusToken, amsAccessCode, otp, fullName, countryCode, step, timeSpentOnPage }) });
  document.querySelector("#emailAddress");
  document.querySelector("[data-testid='ams-captcha']");
`;

test("extractSignals captures registrar selectors and fields", () => {
  const signals = extractSignals(`${AWS_HTML}\n${AWS_JS}`);
  assert.ok(signals.selectors.some((s) => s.includes("collect-email-submit-button")), "要抓到 testid 锚点");
  assert.ok(signals.selectors.some((s) => s.includes("create-password-submit-button")), "要抓到密码提交键");
  assert.ok(signals.selectors.some((s) => s.startsWith("#")), "要抓到 querySelector 的 id 选择器");
  for (const field of ["emailAddress", "accountName", "password", "metadata1", "captchaStatusToken", "otp"]) {
    assert.ok(signals.fields.includes(field), `缺少协议字段 ${field}`);
  }
});

test("PATTERNS exposes registrar patterns", () => {
  assert.ok(PATTERNS.testid instanceof RegExp);
  assert.ok(PATTERNS.selector instanceof RegExp);
  assert.ok(PATTERNS.knownField instanceof RegExp);
});

test("diffSnapshots reports selector and field drift", () => {
  const before = makeSnapshot("aws", extractSignals(`${AWS_HTML}\n${AWS_JS}`));
  const next = makeSnapshot("aws", extractSignals(`<div data-testid="brand-new-button"></div>`));
  const diff = diffSnapshots(before, next);
  assert.equal(diff.changed, true);
  assert.ok(diff.selectors.removed.length > 0, "应有消失的锚点");
  assert.ok(diff.selectors.added.includes("[data-testid='brand-new-button']"));
  assert.ok(diff.fields.removed.includes("metadata1"), "metadata1 消失要报出来");
});

test("planRegistrarActions flags broken contract as non-auto", () => {
  const before = makeSnapshot("aws", extractSignals(`${AWS_HTML}\n${AWS_JS}`));
  const next = makeSnapshot("aws", extractSignals(`<div data-testid="other"></div>`));
  const diff = diffSnapshots(before, next);
  const report = planRegistrarActions(diff, { line: "aws", spec: REGISTRAR_TARGETS.aws });
  assert.equal(report.healthy, false);
  const fieldGone = report.actions.find((a) => a.kind === "registrar-field-gone");
  assert.ok(fieldGone);
  assert.equal(fieldGone.auto, false);
  assert.ok(fieldGone.docs.includes("AWS-SIGNUP"));
  assert.ok(report.actions.some((a) => a.kind === "registrar-selector-gone"));
});

test("planRegistrarActions stays healthy when nothing broke", () => {
  const signals = extractSignals(`${AWS_HTML}\n${AWS_JS}`);
  const snap = makeSnapshot("aws", signals);
  const diff = diffSnapshots(snap, snap);
  const report = planRegistrarActions(diff, { line: "aws", spec: REGISTRAR_TARGETS.aws });
  assert.equal(report.healthy, true);
  assert.equal(report.actions.length, 0);
});

test("applyActions persists selectors and fields even without endpoint changes", () => {
  const dir = mkdtempSync(join(tmpdir(), "overlay-"));
  const signals = extractSignals(`${AWS_HTML}\n${AWS_JS}`);
  const result = applyActions(dir, "aws", [], { signals });
  assert.ok(result.selectors > 0);
  assert.ok(result.fields > 0);
  const overlay = readOverlay(dir, "aws");
  assert.equal(overlay.schema, "dcg.introspect-overlay@1");
  assert.ok(overlay.selectors.some((s) => s.includes("collect-email-submit-button")));
  assert.ok(overlay.fields.includes("metadata1"));
  assert.deepEqual(overlay.missing.fields, []);
});

test("applyActions records disappearances without deleting known values", () => {
  const dir = mkdtempSync(join(tmpdir(), "overlay2-"));
  applyActions(dir, "aws", [], { signals: extractSignals(`${AWS_HTML}\n${AWS_JS}`) });

  // 上游改版：删掉 collect-email-submit-button
  const shrunk = extractSignals(`<div data-testid="verify-email-submit-button"></div>`);
  applyActions(dir, "aws", [], { signals: shrunk });
  const overlay = readOverlay(dir, "aws");
  // 已知锚点保留（worker 还能当备用），但 missing 里要标出消失
  assert.ok(overlay.selectors.some((s) => s.includes("collect-email-submit-button")));
});

test("trusted capture guard still blocks garbage", () => {
  const prev = makeSnapshot("aws", extractSignals(`${AWS_HTML}\n${AWS_JS}`));
  const junk = makeSnapshot("aws", { apis: [], sitekeys: [], headers: [], versions: [], hosts: [], selectors: [], fields: [] }, {
    sources: [{ url: "x", status: 0 }],
  });
  const trust = assessSnapshot(prev, junk);
  assert.equal(trust.trusted, false);
});

test("planActions surfaces selector drift as actions", () => {
  const before = makeSnapshot("l", extractSignals(`${AWS_HTML}`));
  const next = makeSnapshot("l", extractSignals(`<div data-testid="zzz-new"></div>`));
  const actions = planActions(diffSnapshots(before, next), { line: "l" });
  assert.ok(actions.some((a) => a.kind === "selector-removed"));
  const added = actions.find((a) => a.kind === "selector-added");
  assert.ok(added && added.auto === true);
});

// ------------------------------------------------ Firebase key / GraphQL 指纹

const CLEVERAI_JS = `
  const WEB_API_KEY = "AIzaSyAdbIs_1isauoMViqf4rmpGUH5UFb3z_JQ";
  fetch("/accounts:signUp?key=" + WEB_API_KEY);
`;

const POE_GQL = `
  query PoemsIndexQuery($limit: Int) { poems }
  mutation SendMessageMutation($id: String!) { send }
  const op = { operationName: "ChatListQuery" };
  const persisted = { sha256Hash: "9f2c1ab34d5e6f7082b1c4d9e8f7a6b5" };
`;

test("extractSignals captures firebase api keys", () => {
  const signals = extractSignals(CLEVERAI_JS);
  assert.ok(signals.apikeys.includes("AIzaSyAdbIs_1isauoMViqf4rmpGUH5UFb3z_JQ"), "要抓到 Firebase key");
  assert.equal(signals.apikeys.length, 1);
});

test("extractSignals captures graphql operations and hashes", () => {
  const signals = extractSignals(POE_GQL);
  for (const op of ["PoemsIndexQuery", "SendMessageMutation", "ChatListQuery"]) {
    assert.ok(signals.gqlops.includes(op), `缺少 operation ${op}`);
  }
  assert.ok(signals.gqlhashes.includes("9f2c1ab34d5e6f7082b1c4d9e8f7a6b5"), "要抓到持久化查询哈希");
});

test("firebase key rotation produces a non-auto action", () => {
  const before = makeSnapshot("cleverai", extractSignals(CLEVERAI_JS));
  const rotated = makeSnapshot(
    "cleverai",
    extractSignals(`const WEB_API_KEY = "AIzaSyBxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx";`),
  );
  const diff = diffSnapshots(before, rotated);
  assert.equal(diff.changed, true);
  assert.ok(diff.apikeys.removed.length === 1);

  const actions = planActions(diff, { line: "cleverai" });
  const rotatedAction = actions.find((a) => a.kind === "apikey-rotated");
  assert.ok(rotatedAction, "应报 apikey-rotated");
  assert.equal(rotatedAction.auto, false, "key 轮换不能自动应用");
  assert.match(rotatedAction.reason, /Firebase/);
});

test("graphql op removal and hash change are reported", () => {
  const before = makeSnapshot("poe", extractSignals(POE_GQL));
  const after = makeSnapshot("poe", extractSignals(`query OtherQuery { x }`));
  const diff = diffSnapshots(before, after);
  assert.ok(diff.gqlops.removed.length >= 2);
  assert.ok(diff.gqlhashes.removed.length === 1);

  const actions = planActions(diff, { line: "poe" });
  assert.ok(actions.some((a) => a.kind === "gql-op-removed" && a.auto === false));
  assert.ok(actions.some((a) => a.kind === "gql-hash-changed" && a.auto === false));
});

test("stable graphql surface produces no gql actions", () => {
  const snap = makeSnapshot("poe", extractSignals(POE_GQL));
  const actions = planActions(diffSnapshots(snap, snap), { line: "poe" });
  assert.equal(actions.some((a) => a.kind.startsWith("gql-")), false);
});

// ---------------------------------------------- 目标修正（实测驱动）

test("cleverai target points at /login (firebase key lives there)", () => {
  assert.match(REGISTRAR_TARGETS.cleverai.home, /\/login$/, "首页 marketing 包不含 Firebase key");
});

test("poe is marked blocked by cloudflare instead of pretending zero signals", () => {
  assert.equal(REGISTRAR_TARGETS.poe.blockedBy, "cloudflare");
  assert.equal(REGISTRAR_TARGETS.poe.requiresBrowser, true);
});

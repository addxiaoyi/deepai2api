// 上游"自动逆向"的纯逻辑测试：信号抽取、快照 diff、动作规划、overlay、反代判定。
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import {
  applyActions,
  assessSnapshot,
  diffSnapshots,
  extractSignals,
  judgeRelay,
  makeSnapshot,
  mergeSignals,
  overlayPath,
  planActions,
  readOverlay,
  readSnapshot,
  writeSnapshot,
} from "../src/introspect.mjs";

const HTML = `<script src="/_next/static/chunks/a.js"></script><script src="/b.js"></script>`;
const JS = `
fetch("/api/user/login");
x = { url: "/api/keys", method: "POST" };
sitekey = "0x4AAAAAAAFWUVCKyusT9T8r";
headers = { "x-functions-key": "k", "X-Firebase-AppCheck": "c" };
version = "12.2.0";
host = "https://api.example.com/v1";
sheet = "/static/logo.png";
`;

test("extractSignals pulls paths, sitekeys, headers, versions, hosts", () => {
  const s = extractSignals(HTML + JS);
  assert.deepEqual(s.apis, ["/api/keys", "/api/user/login"]);
  assert.deepEqual(s.sitekeys, ["0x4AAAAAAAFWUVCKyusT9T8r"]);
  assert.deepEqual(s.headers, ["x-firebase-appcheck", "x-functions-key"]);
  assert.deepEqual(s.versions, ["12.2.0"]);
  assert.ok(s.hosts.includes("api.example.com"));
});

test("extractSignals ignores static assets and templates", () => {
  const s = extractSignals('"/_next/static/chunks/a.js" "/api/x/${id}" "/api/real"');
  assert.deepEqual(s.apis, ["/api/real"]);
});

test("mergeSignals de-dupes across documents", () => {
  const merged = mergeSignals([extractSignals(HTML), extractSignals(JS), extractSignals(JS)]);
  assert.equal(merged.apis.filter((p) => p === "/api/keys").length, 1);
  assert.equal(merged.headers.length, 2);
});

test("diffSnapshots reports added AND removed endpoints", () => {
  const before = makeSnapshot("demo", extractSignals(JS));
  // 新版本：/api/keys 换成 /api/keys/v2，并新增 /api/new
  const after = makeSnapshot(
    "demo",
    extractSignals(JS.replace('"/api/keys"', '"/api/keys/v2"') + 'fetch("/api/new")'),
  );
  const diff = diffSnapshots(before, after);
  assert.ok(diff.apis.added.includes("/api/new"));
  assert.equal(diff.changed, true);
  assert.ok(diff.apis.removed.includes("/api/keys"), JSON.stringify(diff.apis));
});

test("diffSnapshots: no change means changed=false", () => {
  const a = makeSnapshot("demo", extractSignals(JS));
  const b = makeSnapshot("demo", extractSignals(JS));
  const diff = diffSnapshots(a, b);
  assert.equal(diff.changed, false);
});

test("diffSnapshots flags version and sitekey drift", () => {
  const a = makeSnapshot("demo", extractSignals(JS));
  const b = makeSnapshot("demo", extractSignals(JS.replace("12.2.0", "13.0.0").replace("0x4AAAAAAAFWUVC", "0x4AAAAAABBBBB")));
  const diff = diffSnapshots(a, b);
  assert.equal(diff.versions.changed, true);
  assert.equal(diff.sitekeys.added.length, 1);
  assert.equal(diff.sitekeys.removed.length, 1);
  assert.equal(diff.changed, true);
});

test("planActions: only additive endpoints are auto", () => {
  const before = makeSnapshot("demo", extractSignals(JS));
  const after = makeSnapshot("demo", extractSignals(JS + 'fetch("/api/new")'));
  const actions = planActions(diffSnapshots(before, after), { line: "demo" });
  const added = actions.find((a) => a.kind === "add-candidates");
  assert.equal(added.auto, true);
  assert.deepEqual(added.endpoints, ["/api/new"]);
  // 没有删除，就不该出现端点消失的告警
  assert.ok(!actions.some((a) => a.kind === "endpoint-removed"));
});

test("planActions: removals / sitekey / headers / version are manual", () => {
  const before = makeSnapshot("demo", extractSignals(JS));
  const after = makeSnapshot(
    "demo",
    extractSignals(
      JS.replace('"/api/keys"', '"/api/keys/v2"')
        .replace("0x4AAAAAAAFWUVC", "0x4AAAAAABBBBB")
        .replace("12.2.0", "13.0.0"),
    ),
  );
  const actions = planActions(diffSnapshots(before, after), { line: "demo" });
  const kinds = actions.map((a) => `${a.kind}:${a.auto}`);
  assert.ok(kinds.includes("endpoint-removed:false"));
  assert.ok(kinds.includes("sitekey-changed:false"));
  assert.ok(kinds.includes("version-changed:false"));
  // 改路径必然带来"新增 /api/keys/v2"，这条仍可自动；删除与签名变化必须人工
  const auto = actions.find((a) => a.kind === "add-candidates");
  assert.equal(auto.auto, true);
  assert.deepEqual(auto.endpoints, ["/api/keys/v2"]);
});

test("applyActions writes an additive overlay that accumulates", () => {
  const dir = mkdtempSync(join(tmpdir(), "intr-"));
  const first = applyActions(dir, "demo", [
    { kind: "add-candidates", auto: true, line: "demo", endpoints: ["/api/a", "/api/b"] },
  ]);
  assert.equal(first.candidates, 2);
  const second = applyActions(dir, "demo", [
    { kind: "add-candidates", auto: true, line: "demo", endpoints: ["/api/b", "/api/c"] },
    { kind: "sitekey-changed", auto: false, line: "demo" },
  ]);
  assert.equal(second.candidates, 3, "去重后累计");
  assert.equal(second.applied, 1, "只应用可自动的动作");

  const overlay = readOverlay(dir, "demo");
  assert.deepEqual(overlay.candidates, ["/api/a", "/api/b", "/api/c"]);
  assert.equal(overlay.schema, "dcg.introspect-overlay@1");
  assert.ok(overlay.history.length >= 2, "留历史，方便回看是哪天漂的");
  assert.ok(JSON.parse(readFileSync(overlayPath(dir, "demo"), "utf8")).candidates.includes("/api/c"));
});

test("snapshot roundtrip through disk", () => {
  const dir = mkdtempSync(join(tmpdir(), "intr-"));
  const snap = makeSnapshot("demo", extractSignals(JS), { sources: [{ url: "https://x.test", status: 200 }] });
  writeSnapshot(dir, snap);
  const back = readSnapshot(dir, "demo");
  assert.equal(back.line, "demo");
  assert.equal(back.schema, "dcg.introspect@1");
  assert.deepEqual(back.signals.apis, snap.signals.apis);
  assert.equal(back.counts.apis, snap.signals.apis.length);
  assert.equal(readSnapshot(dir, "nope"), null);
});

test("judgeRelay distinguishes gated vs broken vs key-rejected", () => {
  assert.equal(judgeRelay({ status: 200 }).level, "ok");
  assert.equal(judgeRelay({ status: 401, hadKey: false }).level, "ok-gated");
  assert.equal(judgeRelay({ status: 401, hadKey: true }).level, "auth-rejected");
  assert.equal(judgeRelay({ status: 404 }).level, "broken");
  assert.equal(judgeRelay({ status: 502 }).level, "upstream-error");
  assert.equal(judgeRelay({ status: 400 }).level, "ok");
  assert.equal(judgeRelay({ status: 0 }).level, "unreachable");
});

test("assessSnapshot rejects empty or shrunken captures", () => {
  const full = makeSnapshot("demo", extractSignals(JS), { sources: [{ url: "a", status: 200 }, { url: "b", status: 200 }] });
  const empty = makeSnapshot("demo", extractSignals(""), { sources: [{ url: "a", status: 0 }, { url: "b", status: 0 }] });

  assert.equal(assessSnapshot(full, full).trusted, true);
  const denied = assessSnapshot(full, empty);
  assert.equal(denied.trusted, false);
  assert.match(denied.reason, /没抽到任何信号|失败率|跌幅/);
});

test("assessSnapshot tolerates a partial drop while fetches mostly succeed", () => {
  const prev = makeSnapshot("demo", {
    apis: ["/a", "/b", "/c", "/d"],
    sitekeys: [],
    headers: [],
    versions: [],
    hosts: [],
  }, { sources: [{ url: "x", status: 200 }] });
  const next = makeSnapshot("demo", {
    apis: ["/a", "/b", "/c"],
    sitekeys: [],
    headers: [],
    versions: [],
    hosts: [],
  }, { sources: [{ url: "x", status: 200 }] });
  assert.equal(assessSnapshot(prev, next).trusted, true, "小幅变化是正常漂移");
});

test("assessSnapshot flags a high failure rate even with some signals", () => {
  const prev = makeSnapshot("demo", extractSignals(JS), {
    sources: [{ url: "a", status: 200 }, { url: "b", status: 200 }],
  });
  const next = makeSnapshot("demo", extractSignals(JS), {
    sources: [
      { url: "a", status: 200 },
      { url: "b", status: 0 },
      { url: "c", status: 403 },
      { url: "d", status: 0 },
    ],
  });
  const verdict = assessSnapshot(prev, next);
  assert.equal(verdict.trusted, false);
  assert.match(verdict.reason, /失败率/);
});

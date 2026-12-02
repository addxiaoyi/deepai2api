// 路由清单：拆模块时最容易犯的错是「搬丢了」或「搬重了」。
//
// 这个测试把 server.mjs + src/routes/*.mjs 里的路由全抓出来：
//   · 不能有重复（同一个 path 注册两次，先命中的赢，后面那个永远不生效）
//   · 总数不能少（拆模块时漏搬一个分支）
//   · 已抽出的组必须真的在模块里

import { test } from "node:test";
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

const ROOT = process.cwd();

/**
 * 从源码里抓 `if (path === "…"`) / `if (path.startsWith("…"` 的路由。
 *
 * method 也要抓：同一个 path 分 GET（查）和 POST（改）是正常的，
 * 只有「path + method 都一样」才算真重复。
 */
function routesOf(file) {
  const text = readFileSync(file, "utf8");
  const out = [];
  for (const line of text.split(/\r?\n/)) {
    const exact = /^\s*if \(path === "([^"]+)"/.exec(line);
    const prefix = /^\s*if \(path\.startsWith\("([^"]+)"/.exec(line);
    if (!exact && !prefix) continue;
    const method = /req\.method === "([A-Z]+)"/.exec(line);
    out.push({
      kind: exact ? "exact" : "prefix",
      path: (exact ?? prefix)[1],
      method: method ? method[1] : "*",
      file,
    });
  }
  return out;
}

function moduleFiles() {
  const dir = join(ROOT, "src", "routes");
  try {
    return readdirSync(dir)
      .filter((name) => name.endsWith(".mjs"))
      .map((name) => join(dir, name));
  } catch {
    return [];
  }
}

const serverRoutes = routesOf(join(ROOT, "src", "server.mjs"));
const moduleRoutes = moduleFiles().flatMap((file) => routesOf(file));
const all = [...serverRoutes, ...moduleRoutes];

test("路由总数没有回退", () => {
  // 2026-12 的基线是 120 个。拆模块只应该搬家，不应该减少。
  assert.ok(all.length >= 120, `只有 ${all.length} 个路由，基线是 120`);
});

test("没有重复注册的路由", () => {
  const seen = new Map();
  const dups = [];
  for (const route of all) {
    const key = `${route.kind}:${route.method}:${route.path}`;
    if (seen.has(key)) {
      dups.push(`${key}（${seen.get(key)} 与 ${route.file}）`);
    } else {
      seen.set(key, route.file);
    }
  }
  assert.deepEqual(dups, [], "同一个路由被注册了两次，后面那个永远不会生效");
});

test("已抽出的组确实在模块里", () => {
  const byFile = new Map();
  for (const route of moduleRoutes) {
    const name = route.file.split(/[\\/]/).pop();
    if (!byFile.has(name)) byFile.set(name, []);
    byFile.get(name).push(route.path);
  }

  assert.ok(byFile.has("jevai.mjs"), "jevai 模块不见了");
  assert.ok(byFile.get("jevai.mjs").some((path) => path.startsWith("/api/admin/jevai")), "jevai 管理面没搬过去");
  assert.ok(byFile.get("jevai.mjs").some((path) => path.startsWith("/jevai")), "jevai 反代面没搬过去");

  assert.ok(byFile.has("cleverai.mjs"), "cleverai 模块不见了");
  assert.ok(byFile.get("cleverai.mjs").includes("/cleverai/v1/models"));
  assert.ok(byFile.get("cleverai.mjs").includes("/cleverai/v1/messages"));

  assert.ok(byFile.has("quickwork.mjs"), "quickwork 模块不见了");
  assert.ok(byFile.get("quickwork.mjs").some((path) => path.startsWith("/api/admin/quickwork")));
  assert.ok(byFile.get("quickwork.mjs").some((path) => path.startsWith("/quickwork/v1/")));

  assert.ok(byFile.has("poe.mjs"), "poe 模块不见了");
  assert.ok(byFile.get("poe.mjs").some((path) => path.startsWith("/api/poe/")));

  assert.ok(byFile.has("proxies.mjs"), "proxies 模块不见了");
  assert.ok(byFile.get("proxies.mjs").some((path) => path.startsWith("/api/admin/proxies")));
});

test("搬走的路由不再留在 server.mjs", () => {
  const serverPaths = new Set(serverRoutes.map((route) => route.path));
  for (const path of [
    "/cleverai/v1/models",
    "/cleverai/v1/messages",
    "/api/admin/jevai/status",
    "/api/admin/quickwork/status",
    "/api/admin/proxies/formats",
    "/api/poe/health",
  ]) {
    assert.ok(!serverPaths.has(path), `${path} 还在 server.mjs 里（搬重了）`);
  }
});

test("模块文件自己能通过语法检查（import 不出错）", async () => {
  for (const file of moduleFiles()) {
    const mod = await import(`file://${file.replace(/\\/g, "/")}`);
    assert.equal(typeof mod, "object");
    const factories = Object.keys(mod).filter((name) => name.startsWith("create"));
    assert.ok(factories.length > 0, `${file} 没有导出 create* 工厂函数`);
    for (const name of factories) {
      assert.equal(typeof mod[name], "function", `${name} 不是函数`);
    }
  }
});

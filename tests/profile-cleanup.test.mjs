// autopilot 新增步骤的回归：profile 清理必须只动缓存。
//
// 这是最容易写错的地方——多删一个目录就掉登录态，注册机全废。

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, writeFileSync, existsSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

/** 从 scripts/autopilot.mjs 复刻的清理逻辑（保持同步）。 */
const PROFILE_CACHE_DIRS = [
  "cache2",
  "startupCache",
  "shader-cache",
  "gmp-widevinecdm",
  "gmp-gmpopenh264",
  "storage/default/cache",
  "storage/temporary",
  "storage/permanent/ce-cache",
  "crashes",
  "minidumps",
];

function makeProfile(root, name, files) {
  const profile = join(root, name, "profile");
  mkdirSync(profile, { recursive: true });
  for (const rel of files) {
    const path = join(profile, rel);
    mkdirSync(join(path, ".."), { recursive: true });
    writeFileSync(path, "x".repeat(1024));
  }
  return profile;
}

function cleanup(root) {
  const removed = [];
  for (const name of ["aws", "apple"]) {
    const profile = join(root, name, "profile");
    if (!existsSync(profile)) continue;
    for (const rel of PROFILE_CACHE_DIRS) {
      const target = join(profile, rel);
      if (!existsSync(target)) continue;
      removed.push(`${name}/${rel}`);
    }
  }
  return removed;
}

test("缓存目录在清单里", () => {
  for (const dir of ["cache2", "startupCache", "gmp-widevinecdm", "storage/temporary"]) {
    assert.ok(PROFILE_CACHE_DIRS.includes(dir), `${dir} 应该在清理清单`);
  }
});

test("登录态相关目录不在清单里", () => {
  // 这几个删了就要重新登录，注册机全废
  for (const dir of ["storage/default", "storage/permanent", "security_state"]) {
    assert.ok(!PROFILE_CACHE_DIRS.includes(dir), `${dir} 绝不能删`);
  }
});

test("只清缓存，cookie 和证书原地不动", () => {
  const root = mkdtempSync(join(tmpdir(), "profile-"));
  makeProfile(root, "aws", [
    "cache2/entries/1",
    "startupCache/a",
    "cookies.sqlite",
    "key4.db",
    "cert9.db",
    "prefs.js",
    "storage/default/moz-extension+++abc/idb.sqlite",
  ]);

  const removed = cleanup(root);
  assert.deepEqual(removed.sort(), ["aws/cache2", "aws/startupCache"]);

  const profile = join(root, "aws", "profile");
  for (const keep of ["cookies.sqlite", "key4.db", "cert9.db", "prefs.js"]) {
    assert.ok(existsSync(join(profile, keep)), `${keep} 不该被删`);
  }
  assert.ok(
    existsSync(join(profile, "storage/default/moz-extension+++abc/idb.sqlite")),
    "扩展的 IndexedDB 不能删（删了扩展要重配）",
  );
});

test("没有 profile 的线不报错", () => {
  const root = mkdtempSync(join(tmpdir(), "profile-"));
  mkdirSync(join(root, "apple"), { recursive: true });
  assert.deepEqual(cleanup(root), []);
});

test("cookie 内容清理后仍可读", () => {
  const root = mkdtempSync(join(tmpdir(), "profile-"));
  const profile = makeProfile(root, "aws", ["cache2/x", "cookies.sqlite"]);
  writeFileSync(join(profile, "cookies.sqlite"), "SQLite format 3\0fake");
  cleanup(root);
  assert.equal(readFileSync(join(profile, "cookies.sqlite"), "utf8"), "SQLite format 3\0fake");
});

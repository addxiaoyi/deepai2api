// vendor/open-webui 与 patches/files 一致性检查。
//
// patches/files 是「应该长什么样」的权威副本，vendor/open-webui 是实际构建用的。
// 两者靠 Copy-Item 单向同步，很容易漂。
//
// 这个脚本对每个 patches 里的文件算 hash，和 vendor 里的比。
// 不一致就报出来，退出码 1。
//
//   node scripts/verify-vendor.mjs        检查
//   node scripts/verify-vendor.mjs --fix  用 patches 覆盖 vendor

import { createHash } from "node:crypto";
import { copyFileSync, existsSync, mkdirSync, readFileSync, readdirSync, statSync } from "node:fs";
import { dirname, join, relative } from "node:path";

const ROOT = process.cwd();
const PATCHES = join(ROOT, "patches", "files");
const VENDOR = join(ROOT, "vendor", "open-webui");
const fix = process.argv.includes("--fix");

function walk(dir, base = dir) {
  const out = [];
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    const info = statSync(path);
    if (info.isDirectory()) out.push(...walk(path, base));
    else out.push(relative(base, path));
  }
  return out;
}

function hash(path) {
  return createHash("sha1").update(readFileSync(path)).digest("hex");
}

if (!existsSync(PATCHES)) {
  console.error(`没有 ${relative(ROOT, PATCHES)}，跳过`);
  process.exit(0);
}
if (!existsSync(VENDOR)) {
  console.error(`没有 ${relative(ROOT, VENDOR)}，跳过`);
  process.exit(0);
}

const rows = [];
for (const rel of walk(PATCHES)) {
  const from = join(PATCHES, rel);
  const to = join(VENDOR, rel);

  if (!existsSync(to)) {
    rows.push({ rel, status: "缺失" });
    if (fix) {
      mkdirSync(dirname(to), { recursive: true });
      copyFileSync(from, to);
    }
    continue;
  }

  if (hash(from) === hash(to)) continue;

  rows.push({ rel, status: "不一致" });
  if (fix) copyFileSync(from, to);
}

if (!rows.length) {
  console.log(`patches/files 与 vendor 一致（${walk(PATCHES).length} 个文件）✓`);
  process.exit(0);
}

const missing = rows.filter((row) => row.status === "缺失");
const drifted = rows.filter((row) => row.status === "不一致");

console.log(`patches/files → vendor 有 ${rows.length} 个文件对不上：`);
if (missing.length) {
  console.log(`  缺失 ${missing.length} 个：`);
  for (const row of missing) console.log(`    ${row.rel}`);
}
if (drifted.length) {
  console.log(`  内容不同 ${drifted.length} 个：`);
  for (const row of drifted) console.log(`    ${row.rel}`);
}

if (fix) {
  console.log("已用 patches/files 覆盖 vendor ✓");
  process.exit(0);
}

console.log("");
console.log("修法：node scripts/verify-vendor.mjs --fix");
console.log("（patches/files 是权威副本，vendor 是构建产物）");
process.exit(1);

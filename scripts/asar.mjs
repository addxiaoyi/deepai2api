// 最小 ASAR 读取器：只解析头部（JSON 目录），可按需读取单个文件，不必整包解压。
import { readFileSync, writeFileSync, mkdirSync } from "node:fs";
import { dirname, join, resolve } from "node:path";

const MODES = new Set(["list", "cat", "extract", "grep"]);
const argv = process.argv.slice(2);
const DEFAULT_ARCHIVE = String.raw`C:\Users\l\AppData\Local\Programs\quickwork\resources\app.asar`;
const ARCHIVE = MODES.has(argv[0]) ? DEFAULT_ARCHIVE : argv.shift() || DEFAULT_ARCHIVE;
const MODE = argv[0] || "list";
const ARG = argv[1] || "";

// ASAR: [u32=4][u32=pickleSize][u32=4][u32=jsonLen][json…][padding] 然后才是文件数据
const fd = readFileSync(ARCHIVE);
const pickleSize = fd.readUInt32LE(4);
const jsonLen = fd.readUInt32LE(12);
const jsonText = fd.toString("utf8", 16, 16 + jsonLen);
const tree = JSON.parse(jsonText);
const dataStart = 8 + pickleSize;

function walk(node, prefix = "", out = []) {
  for (const [name, value] of Object.entries(node.files || {})) {
    const path = prefix ? `${prefix}/${name}` : name;
    if (value.files) {
      walk(value, path, out);
    } else {
      out.push({
        path,
        size: Number(value.size || 0),
        offset: value.offset ? Number(value.offset) : null,
        unpacked: Boolean(value.unpacked),
      });
    }
  }
  return out;
}

const entries = walk(tree);
const readEntry = (entry) => {
  if (entry.unpacked) {
    const base = ARCHIVE.replace(/app\.asar$/, "app.asar.unpacked");
    return readFileSync(join(base, entry.path));
  }
  return fd.subarray(dataStart + entry.offset, dataStart + entry.offset + entry.size);
};

if (MODE === "list") {
  console.log("entries:", entries.length);
  const sorted = [...entries].sort((a, b) => b.size - a.size).slice(0, 40);
  for (const e of sorted) console.log(`${String(Math.round(e.size / 1024)).padStart(8)} KB  ${e.path}`);
} else if (MODE === "cat") {
  const entry = entries.find((e) => e.path === ARG);
  if (!entry) {
    console.error("not found:", ARG);
    process.exit(2);
  }
  process.stdout.write(readEntry(entry).toString("utf8"));
} else if (MODE === "extract") {
  // 只解指定的目录前缀，避免把 194MB 全铺开
  const prefix = ARG;
  const picked = entries.filter((e) => e.path.startsWith(prefix));
  const target = resolve("data/quickwork-asar");
  let written = 0;
  for (const entry of picked) {
    const out = join(target, entry.path);
    mkdirSync(dirname(out), { recursive: true });
    writeFileSync(out, readEntry(entry));
    written++;
  }
  console.log(`extracted ${written} files from "${prefix}" -> ${target}`);
} else if (MODE === "grep") {
  // 在文本文件里搜关键词，输出命中行
  const needle = new RegExp(ARG, "i");
  let hits = 0;
  for (const entry of entries) {
    if (entry.size > 6 * 1024 * 1024) continue;
    if (!/\.(js|mjs|cjs|ts|json|yml|yaml|txt|properties|xml)$/i.test(entry.path)) continue;
    let text;
    try {
      text = readEntry(entry).toString("utf8");
    } catch {
      continue;
    }
    if (!needle.test(text)) continue;
    hits++;
    const lines = text.split(/\r?\n/);
    for (let i = 0; i < lines.length; i++) {
      if (!needle.test(lines[i])) continue;
      console.log(`${entry.path}:${i + 1}: ${lines[i].trim().slice(0, 200)}`);
      if (++hits > 400) break;
    }
    if (hits > 400) break;
  }
  console.log("-- end --");
}

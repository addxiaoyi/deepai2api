// 原子写文件（Windows 友好）。
//
// 为什么单独一个模块：
//   Windows 上 `renameSync(tmp, dest)` 会偶发 EPERM —— 目标文件被杀软、
//   索引服务、或者另一个进程短暂打开着，重命名就会被拒。POSIX 上 rename
//   是原子的、几乎不会失败，所以这个坑只在 Windows 出现。
//
// 处理办法：失败就小睡几毫秒重试，最多 8 次（累计约 0.5 秒）。
// 真失败了再抛 —— 但至少不会因为一次杀软扫描就把整个写入丢掉。

import { closeSync, fsyncSync, mkdirSync, openSync, renameSync, unlinkSync, writeSync } from "node:fs";
import { dirname } from "node:path";
import { randomUUID } from "node:crypto";

const RETRYABLE = new Set(["EPERM", "EBUSY", "EACCES", "ENOENT"]);

function sleepSync(ms) {
  // 同步小睡：这段代码都在同步路径里，用 Atomics.wait 比 busy loop 省 CPU
  const shared = new Int32Array(new SharedArrayBuffer(4));
  Atomics.wait(shared, 0, 0, ms);
}

/**
 * 写入并 fsync，然后原子替换。
 *
 * @param {string} path
 * @param {string|Buffer} data
 * @param {{mode?:number, retries?:number}} options
 */
export function writeFileAtomicSync(path, data, { mode = 0o600, retries = 8 } = {}) {
  mkdirSync(dirname(path), { recursive: true });
  const tmp = `${path}.${randomUUID()}.tmp`;

  const fd = openSync(tmp, "w", mode);
  try {
    writeSync(fd, typeof data === "string" ? Buffer.from(data, "utf8") : data);
    // 先落盘再改名 —— 否则断电后可能留下一个空文件
    fsyncSync(fd);
  } finally {
    closeSync(fd);
  }

  let lastError = null;
  for (let attempt = 0; attempt < retries; attempt++) {
    try {
      renameSync(tmp, path);
      return { ok: true, attempts: attempt + 1 };
    } catch (error) {
      lastError = error;
      if (!RETRYABLE.has(String(error?.code ?? ""))) break;
      sleepSync(Math.min(80, 5 * 2 ** attempt));
    }
  }

  try {
    unlinkSync(tmp);
  } catch {
    // 临时文件清不掉也不该盖住真正的错误
  }
  throw lastError ?? new Error(`写入 ${path} 失败`);
}

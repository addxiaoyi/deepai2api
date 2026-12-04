// 邮箱池桥：让网关和 autopilot 能在不 import Python 的前提下读池、补货。
//
// 为什么走子进程而不是常驻服务：
//   mailhub 是 Python 包，池是 SQLite。起一个常驻 HTTP 服务只为读三个数
//   不值得 —— 每次跑一次 `python -m mailhub pool ...` 只要 200ms，
//   而且天然隔离：Python 崩了不会把网关带下去。
//
// 代价是延迟，所以读操作带 5 秒缓存：面板轮询不至于每次都起进程。

import { spawnSync } from "node:child_process";
import { join } from "node:path";

const CACHE_TTL_MS = 5_000;

// 解释器名字跨平台不一样：Windows 是 `python`，Debian/Ubuntu 通常只有 `python3`。
// 写死一个会在另一边直接 ENOENT（服务器上就踩到了，接口 503 但池是好的）。
// 需要时用 DCG_PYTHON 覆盖。
const PYTHON = String(process.env.DCG_PYTHON ?? "").trim() || (process.platform === "win32" ? "python" : "python3");

const DEFAULTS = {
  db: "data/mail-pool.db",
  target: 30,
  batch: 20,
  timeoutMs: 180_000,
};

function parseJsonLine(stdout) {
  const text = String(stdout ?? "").trim();
  if (!text) return null;
  // CLI 只打印一行 JSON；保险起见取最后一行非空
  const line = text.split(/\r?\n/).filter(Boolean).pop();
  try {
    return JSON.parse(line);
  } catch {
    return null;
  }
}

/**
 * @param {object} options
 * @param {(args: string[]) => {status: number, stdout: string, stderr: string}} [options.run]
 *        可注入的 runner，测试用它避免真起 Python。
 */
export function createMailPool({ repoRoot = process.cwd(), log = () => {}, run = null } = {}) {
  const root = repoRoot;
  let cache = null;
  let cachedAt = 0;

  const runner =
    run ??
    ((args) =>
      spawnSync(PYTHON, ["-m", "mailhub", ...args], {
        cwd: root,
        encoding: "utf8",
        timeout: DEFAULTS.timeoutMs,
        env: { ...process.env, PYTHONPATH: join(root, "tools", "mailhub"), PYTHONIOENCODING: "utf-8", DCG_REPO_ROOT: root },
      }));

  function call(args) {
    let result;
    try {
      result = runner(args);
    } catch (error) {
      return { ok: false, code: "SPAWN_FAILED", error: String(error?.message ?? error) };
    }
    const parsed = parseJsonLine(result?.stdout);
    if (parsed) return parsed;
    const detail = String(result?.stderr ?? "").trim().split("\n").slice(-1)[0] ?? "";
    return {
      ok: false,
      code: result?.status === 0 ? "NO_OUTPUT" : "CLI_FAILED",
      error: detail || `exit ${result?.status ?? "?"}`,
    };
  }

  return {
    /** 池状态（带 5 秒缓存）。 */
    stats({ fresh = false } = {}) {
      const now = Date.now();
      if (!fresh && cache && now - cachedAt < CACHE_TTL_MS) return { ...cache, cached: true };
      const result = call(["pool", "stats", "--db", DEFAULTS.db]);
      if (result?.ok) {
        cache = result;
        cachedAt = now;
      }
      return { ...result, cached: false };
    },

    /**
     * 低于阈值就补货。
     *
     * `available + leased` 才是「真正能用的量」—— leased 只是正在被用，
     * 用完会回来。只按 available 算会导致明明够用却一直补，把 provider 打爆。
     */
    replenish({ target = DEFAULTS.target, batch = DEFAULTS.batch, dryRun = false } = {}) {
      const stats = this.stats({ fresh: true });
      // 保留底层 code（CLI_FAILED/NO_OUTPUT/...），再加 stage 说明卡在哪一步
      if (!stats?.ok) return { ok: false, stage: "stats", code: stats?.code ?? "STATS_FAILED", error: stats?.error ?? "" };

      const usable = Number(stats.available ?? 0) + Number(stats.leased ?? 0);
      const needed = Math.max(0, Number(target) - usable);
      if (needed === 0) {
        return { ok: true, needed: 0, minted: 0, added: 0, skipped: 0, stats };
      }

      const args = ["pool", "replenish", "--db", DEFAULTS.db, "--target", String(target), "--batch", String(batch)];
      if (dryRun) args.push("--dry-run");
      const result = call(args);
      cache = null;
      // 必须重读：CLI 返回的 stats 是**补货前**的快照，
      // 拿它判断「补完还剩多少」会永远看到 0（踩过一次，导致误报告警）。
      const after = this.stats({ fresh: true });
      return { ...result, needed, stats: after.ok ? after : stats };
    },

    /** 只看阈值：够了返回 ok，不够返回 shortfall（不补货，给告警用）。 */
    check({ target = DEFAULTS.target } = {}) {
      const stats = this.stats({ fresh: true });
      if (!stats?.ok) return { ok: false, stage: "stats", code: stats?.code ?? "STATS_FAILED", error: stats?.error ?? "", target };
      const usable = Number(stats.available ?? 0) + Number(stats.leased ?? 0);
      return {
        ok: true,
        target,
        usable,
        shortfall: Math.max(0, Number(target) - usable),
        stats,
      };
    },
  };
}
// 日志：纯文本 或 JSON lines。
//
// 抽成独立模块是为了能测：日志格式写错了很难在集成里发现，
// 但 Loki / jq 一吃就崩。

export const LEVELS = { silent: 0, error: 1, warn: 2, info: 3, debug: 4 };

/**
 * 造一个 logger。
 *
 * @param {{ level?: string, format?: "text" | "json", write?: (chunk: string) => void }} options
 */
export function makeLogger({ level = "info", format = "text", write = (chunk) => process.stderr.write(chunk) } = {}) {
  const threshold = LEVELS[String(level).toLowerCase()] ?? LEVELS.info;
  const json = String(format).toLowerCase() === "json";

  return (levelName, message) => {
    // 未知 level 按 warn 处理：写错成 log("eror", ...) 也能看见，
    // 不会被当成"比 debug 还细"直接吞掉
    const severity = LEVELS[levelName] ?? LEVELS.warn;
    if (severity > threshold) return;

    if (json) {
      // 消息里常见的 `[requestId] ` 前缀拆成字段，省得每条日志都靠正则
      const match = /^\[([A-Za-z0-9._-]{4,64})\]\s*(.*)$/s.exec(String(message));
      const record = {
        ts: new Date().toISOString(),
        level: levelName,
        ...(match ? { requestId: match[1], msg: match[2] } : { msg: String(message) }),
      };
      // 换行必须转义：一条日志一行，分割器只认 \n
      write(`${JSON.stringify(record)}\n`);
      return;
    }
    write(`[${levelName}] ${message}\n`);
  };
}
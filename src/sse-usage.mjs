// SSE 里的 usage 抽取。
//
// 流式请求的 token 用量藏在一个 data 帧里（形如
//   data: {"id":"…","usage":{"prompt_tokens":12,"completion_tokens":34}}
// 或者最后单独一帧 `data: {"usage":{…}}`。
//
// 难点：
//   · 不能用 `await upstream.text()` —— 那会把流式变成非流式
//   · chunk 边界可能把一行 JSON 切成两半
//   · usage 帧可能很大，不能把整个流攒在内存里
//
// 做法：只维护一个**有上限**的缓冲区，按行切；每行只保留看起像 usage 的。

/** 单行最大保留长度。超过就当它不重要（usage 帧一般 < 2KB）。 */
const MAX_LINE = 64 * 1024;
/** 缓冲区上限，防止上游一直不换行把内存吃光。 */
const MAX_BUFFER = 256 * 1024;

export function createSseUsageParser() {
  let buffer = "";

  /** 从一行 SSE 里挖 usage。返回对象或 null。 */
  const parseLine = (line) => {
    const trimmed = line.trim();
    if (!trimmed.startsWith("data:")) return null;
    const payload = trimmed.slice(5).trim();
    if (!payload || payload === "[DONE]") return null;
    // 先做个廉价预筛，避免对每个 token 帧都 JSON.parse
    if (!payload.includes('"usage"')) return null;
    try {
      const parsed = JSON.parse(payload);
      const usage = parsed?.usage;
      if (usage && (usage.prompt_tokens != null || usage.completion_tokens != null || usage.total_tokens != null)) {
        return {
          promptTokens: Number(usage.prompt_tokens ?? 0) || 0,
          completionTokens: Number(usage.completion_tokens ?? 0) || 0,
          totalTokens: Number(usage.total_tokens ?? 0) || 0,
        };
      }
    } catch {
      // 半截 JSON：可能是被切开了，等下一个 chunk 补全
    }
    return null;
  };

  return {
    /**
     * 喂一块数据，返回这一块里解析到的 usage（没有就 null）。
     * @param {string | Buffer} chunk
     */
    push(chunk) {
      buffer += typeof chunk === "string" ? chunk : Buffer.from(chunk).toString("utf8");

      // 防爆：缓冲区太大时砍掉前面 —— usage 帧总在末尾附近
      if (buffer.length > MAX_BUFFER) buffer = buffer.slice(-MAX_BUFFER);

      let found = null;
      let index = buffer.indexOf("\n");
      while (index >= 0) {
        const line = buffer.slice(0, index);
        buffer = buffer.slice(index + 1);
        if (line.length > MAX_LINE) continue;
        const usage = parseLine(line);
        if (usage) found = usage;
        index = buffer.indexOf("\n");
      }
      return found;
    },

    /** 流结束时把残留的最后一行处理掉。 */
    flush() {
      const rest = buffer;
      buffer = "";
      if (!rest.trim()) return null;
      return parseLine(rest);
    },
  };
}

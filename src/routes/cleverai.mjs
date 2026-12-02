// cleverai 反代面：/cleverai/v1/*（OpenAI 兼容）+ /cleverai/v1/messages（Anthropic 兼容）。
//
// 从 server.mjs 抽出来的第二组。和 routes/jevai.mjs 不同，这块本来就是一个
// 完整函数，不是散在 if 链里的分支 —— 所以只是搬家 + 依赖注入，控制流没动。
//
// 三条反代面互相独立：/v1/* 走 DeepAI lane，/p/<provider>/v1/* 走 provider 运行时，
// /cleverai/v1/* 走 cleverai 号池。鉴权都是 sk-dcg- Key，但上游和池子完全不同。

export function createCleveraiRoutes(ctx) {
  const {
    sendJson,
    errorBody,
    fail,
    readJson,
    log,
    stats,
    randomBytes,
    cleveraiPool,
    cleveraiRelay,
    resolveCleveraiEngine,
    bump,
    safeStats,
    messagesToChat,
    chatToMessage,
    streamAsAnthropic,
  } = ctx;

  /**
   * `/cleverai/v1/*`：把号池账号包成 OpenAI 兼容面，给编程工具用。
   *
   * 与 `/v1/*`（DeepAI lane）和 `/p/<provider>/v1/*`（provider 运行时）是三条
   * 完全独立的路：鉴权都用 sk-dcg- Key，但落到不同的上游与不同的号池。
   * function calling 在 relay 里做了双向翻译，所以 Cline / Continue / Roo
   * 这类工具可以直接把它当 OpenAI 端点用。
   */
  return async function handleCleverai(req, res, path, url, auth) {
    if (path === "/cleverai/v1/models" && req.method === "GET") {
      const catalog = [
        { id: "cleverai/default", engine: cleveraiPool.engine },
        { id: "openai-gpt-6-luna", engine: "openai-gpt-6-luna" },
        { id: "antropic-calude-sonnet-5-5", engine: "antropic-calude-sonnet-5-5" },
        { id: "google-gemini-3-8-flash", engine: "google-gemini-3-8-flash" },
        { id: "xai-grok-4-7", engine: "xai-grok-4-7" },
      ];
      return sendJson(res, 200, {
        object: "list",
        data: catalog.map((row) => ({
          id: row.id,
          object: "model",
          created: Math.floor(stats.startedAt / 1000),
          owned_by: "cleverai",
          engine: row.engine,
        })),
      });
    }

    if ((path === "/cleverai/v1/chat/completions" || path === "/cleverai/v1/completions") && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const model = String(body.model ?? "");
      const tools = Array.isArray(body.tools) ? body.tools : null;
      const messages = Array.isArray(body.messages)
        ? body.messages
        : typeof body.prompt === "string"
          ? [{ role: "user", content: body.prompt }]
          : [];
      if (!messages.length) {
        return sendJson(res, 400, errorBody("messages 不能为空。", "invalid_request_error", "bad_request"));
      }
      const controller = new AbortController();
      res.on("close", () => controller.abort());
      const engine = resolveCleveraiEngine(model || cleveraiPool.engine);
      bump(`cleverai/${engine}`);

      if (body.stream === true) {
        stats.streams++;
        res.writeHead(200, {
          "Content-Type": "text/event-stream",
          "Cache-Control": "no-store",
          "X-Accel-Buffering": "no",
        });
        try {
          for await (const chunk of cleveraiRelay.streamOpenAI({
            messages,
            model,
            tools,
            signal: controller.signal,
          })) {
            if (res.writableEnded) break;
            if (!res.write(chunk)) {
              await new Promise((resolve) => {
                res.once("drain", resolve);
                res.once("close", resolve);
              });
            }
          }
        } catch (cause) {
          if (!controller.signal.aborted) {
            log("error", `cleverai stream failed: ${cause?.message ?? cause}`);
            // 头已经发了，只能补一个错误帧再收尾。
            if (!res.writableEnded) {
              res.write(
                `data: ${JSON.stringify({ error: { message: String(cause?.message ?? "upstream error"), type: "upstream_error" } })}\n\n`,
              );
            }
          }
        }
        if (!res.writableEnded) res.end();
        return;
      }

      try {
        const completion = await cleveraiRelay.complete({ messages, model, tools, signal: controller.signal });
        const notice = completion["x_cleverai_notice"];
        return sendJson(res, 200, completion, notice ? { "X-Cleverai-Notice": String(notice) } : {});
      } catch (cause) {
        return fail(res, cause);
      }
    }

    if (path === "/cleverai/v1/usage" && req.method === "GET") {
      return sendJson(res, 200, { ok: true, pool: safeStats(cleveraiPool), relay: cleveraiRelay.status() });
    }

    // Anthropic 面：Claude Code / 任何说 /v1/messages 的客户端。
    // 复用既有翻译层（messagesToChat / chatToMessage / streamAsAnthropic），
    // 中间只换成 cleverai 的号池与 tools 映射。
    if (path === "/cleverai/v1/messages" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const chat = messagesToChat(body, { model: String(body.model ?? cleveraiPool.engine) });
      if (!Array.isArray(chat.messages) || !chat.messages.length) {
        return sendJson(res, 400, errorBody("messages 不能为空。", "invalid_request_error", "bad_request"));
      }
      const controller = new AbortController();
      res.on("close", () => controller.abort());
      const engine = resolveCleveraiEngine(chat.model || cleveraiPool.engine);
      const requestId = `msg_${randomBytes(12).toString("hex")}`;
      bump(`cleverai/${engine}`);

      if (body.stream === true) {
        stats.streams++;
        res.writeHead(200, {
          "Content-Type": "text/event-stream",
          "Cache-Control": "no-store",
          "X-Accel-Buffering": "no",
        });
        const openAiChunks = (async function* () {
          const encoder = new TextEncoder();
          for await (const chunk of cleveraiRelay.streamOpenAI({
            messages: chat.messages,
            model: chat.model,
            tools: chat.tools,
            signal: controller.signal,
          })) {
            yield encoder.encode(chunk);
          }
        })();
        try {
          for await (const event of streamAsAnthropic(openAiChunks, { model: engine, requestId })) {
            if (res.writableEnded) break;
            if (!res.write(event)) {
              await new Promise((resolve) => {
                res.once("drain", resolve);
                res.once("close", resolve);
              });
            }
          }
        } catch (cause) {
          log("error", `cleverai anthropic stream failed: ${cause?.message ?? cause}`);
          if (!res.writableEnded) res.destroy();
          return;
        }
        if (!res.writableEnded) res.end();
        return;
      }

      try {
        const completion = await cleveraiRelay.complete({
          messages: chat.messages,
          model: chat.model,
          tools: chat.tools,
          signal: controller.signal,
        });
        const notice = completion["x_cleverai_notice"];
        return sendJson(
          res,
          200,
          chatToMessage(completion, { model: engine, requestId }),
          notice ? { "X-Cleverai-Notice": String(notice) } : {},
        );
      } catch (cause) {
        return fail(res, cause);
      }
    }

    return sendJson(
      res,
      404,
      errorBody(`No cleverai route for ${req.method} ${path}.`, "invalid_request_error", "not_found"),
    );
  };
}


---

# 7. 2026-11-29 追加实测：谁真的"匿名可用"

> 说明：本次 `web_search` 后端返回 402（余额不足），所以没有用搜索引擎。
> 改成**直接打各家 `/v1/models` 与 `/v1/chat/completions`**，用真实响应判断——
> 这比列表文章可靠：列表会过期，401/200 不会骗人。

## 7.1 实测矩阵

| 端点 | 列表（匿名） | 对话（匿名） | 结论 |
| --- | --- | --- | --- |
| `ai-gateway.kilo.ai/api/v1` | ✅ 464 | ✅ **200** | **唯一真正匿名可聊**（已接入 `kilo` 线） |
| `api-inference.modelscope.cn/v1` | ✅ 38 | ❌ 401 `valid ModelScope token` | 需免费账号 token；每日免费额度 |
| `api.deepinfra.com/v1/openai` | ✅ 176 | ❌ 401 `missing API key` | 需 key（注册送试用额度） |
| `integrate.api.nvidia.com/v1` | ✅ 30 | ❌ 404/需 key | 需 key（NIM 免费额度） |
| `api.siliconflow.cn/v1` | ❌ 401 | ❌ | 需 key（有免费模型额度） |
| `api.groq.com/openai/v1` | ❌ 401 | ❌ | 需 key（免费额度较大） |
| `api.mistral.ai/v1` | ❌ 401 | ❌ | 需 key（免费实验档） |
| `open.bigmodel.cn/api/paas/v4` | ❌ 401 | ❌ | 需 key（`glm-*-flash` 免费） |
| `dashscope.aliyuncs.com/compatible-mode/v1` | ❌ 401 | ❌ | 需 key（新用户百万 token） |
| `models.github.ai/catalog/models` | ❌ 只回 `OK`（4 字节） | ❌ | 需 GitHub token |
| `api.monica.im` | ❌ 403 | ❌ | WAF 直接拒 |
| `www.perplexity.ai/api` | ❌ 403 Cloudflare | ❌ | "Just a moment…"，需 clearance |

**结论**：`models.github.ai`、`modelscope`、`deepinfra`、`nvidia` 的**模型列表**是公开的，
但**对话一律要凭据**。想"完全匿名"白嫖，目前只有 Kilo 一家（已接）。

## 7.2 OpenRouter 免费层（实测 13 个模型，$0）

```
1048576  particle-ai/particle-1:free
1048576  google/lyria-3-pro-preview
1024000  baidu/ernie-5.5-flash-preview:free
1000000  nvidia/nemotron-3.5-super-vl:free
1000000  nvidia/nemotron-3.5-lightning:free
1000000  nvidia/nemotron-3-ultra-550b-a55b:free
 262144  liquid/lfm-3-1.7b:free
 262144  recursive/flint-v1.0:free
 262144  google/gemma-4-26b-a4b-it:free
 262144  google/gemma-4-31b-it:free
 256000  nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free
 200000  openrouter/free
```

特点：**要 key 但 $0**（限速）。实测不带 key 直接打 `chat/completions`：
`401 {"error":{"message":"No cookie auth credentials found"}}` —— 确认必须登录。
适合做"兜底线"：有 key 就能跑，不烧钱。

## 8. 官方免费额度（key 型）候选

| 服务 | 免费额度（大致） | OpenAI 兼容 | 建线难度 | 建议 |
| --- | --- | --- | --- | --- |
| ModelScope | 每日免费调用 | ✅ `/v1` | 低（注册即 key） | ⭐ 可加 |
| DeepInfra | 注册送试用额度 | ✅ | 低 | ⭐ 可加 |
| NVIDIA NIM | 免费额度（按模型） | ✅ | 低 | ⭐ 可加 |
| Groq | 免费 RPM/RPD 较大 | ✅ | 低 | ⭐ 可加 |
| Mistral | 免费实验档（限速） | ✅ | 低 | 可加 |
| 智谱 `glm-*-flash` | 免费模型 | ✅ | 低 | 可加 |
| 阿里 DashScope | 新用户百万 token | ✅ | 低 | 可加 |
| GitHub Models | 免费额度（按模型） | ❌ 需转换 | 中 | 观察 |
| Cloudflare Workers AI | 每日免费 neuron | ❌ 自有协议 | 中 | 观察 |
| OpenRouter | `:free` 模型 $0 | ✅ | 低 | ⭐ 可加（兜底） |
| Google AI Studio | 免费档（限速） | ❌ 原生 / ✅ 兼容端点 | 低 | 可加 |

> 这些都不是"逆向"——是**官方免费额度**，只要有 key 就能接，工程量最低。
> 真正的"逆向"在下一节。

## 9. 消费级应用逆向候选（真正需要逆向的）

判断标准：有免费额度、内部 API 只认会话态、且没有公开 key 体系。

| 应用 | 免费额度 | 内部 API 形态 | 逆难点 | 可行性 |
| --- | --- | --- | --- | --- |
| **Poe** | 每日免费积分 | GraphQL `/api/gql_POST` + `formkey` | Cloudflare Turnstile + 模板哈希 | 🟡 需住宅 IP（已实测 403） |
| **Perplexity** | 有限免费问答 | `/api/query` + SSE | Cloudflare + 设备指纹 | 🟡 同上 |
| **Monica** | 免费额度 | `api.monica.im` | WAF 403 + 登录态 | 🟠 较难 |
| **Suno** | 每日免费生成 | `/api/generate` + 轮询 | hCaptcha + 强指纹 | 🟠 较难 |
| **可灵 Kling** | 每日免费额度 | 内部 `/api/...` + 签名 | 设备签名 + 滑块 | 🔴 难 |
| **即梦 Jimeng** | 免费积分 | 字节内部 API + `a_bogus` 签名 | 强签名（需执行 JS） | 🔴 难 |
| **v0 / bolt / lovable** | 免费额度 | 自有 API + SSE | 需登录 + 指纹 | 🟠 中 |
| **Gamma** | 免费额度 | 内部 API | 需会话 | 🟠 中 |
| **Cursor / Windsurf** | 免费档 | 本地客户端 + gRPC/REST | 客户端校验、可能签名 | 🟠 中 |
| **豆包 Doubao** | 免费 | 字节签名体系 | 同即梦 | 🔴 难 |

**共性结论**：2026 年的消费级应用普遍上了
①Cloudflare/WAF ②设备指纹 ③JS 签名（`a_bogus`/`msToken`）④Turnstile/hCaptcha。
纯协议逆向基本不成立，必须"真浏览器 + 住宅 IP + 打码"，这三样缺一不可。

## 10. 建议优先级（按投入产出）

| 优先级 | 目标 | 理由 | 预计工作量 |
| --- | --- | --- | --- |
| 1 | **OpenRouter `:free`** 线 | 官方 $0、OpenAI 兼容、13 个模型、只需 key | 半天（有 `kilo` 模板） |
| 2 | **ModelScope / DeepInfra / NVIDIA** 三条 key 线 | 注册即 key、额度明确 | 各半天 |
| 3 | **Groq / Mistral / 智谱 flash** | 同上，免费档稳 | 各半天 |
| 4 | **Poe**（住宅 IP + Camoufox） | 唯一"消费级但可逆"的，GraphQL 契约已能抓 | 需住宅出口 |
| 5 | Suno / Kling / 即梦 | 强签名，投入大回报小 | 不建议近期做 |

## 11. 与现有 20 条线的关系

已接的 12 条反代里，`kilo` 是唯一"匿名免费"；其余 11 条都是 key 型或会话型。
按上面优先级补 3-5 条 key 型免费线，能把"零成本可用模型"从 1 条扩到 5-6 条，
而且**不需要任何逆向**——这是当前性价比最高的一步。

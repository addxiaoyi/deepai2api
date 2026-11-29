# Kilo Code 反代（`/kilo/v1/*`）——免费模型**不需要注册**

## 一、实测结论（2026-11-28）

| 项 | 结果 |
| --- | --- |
| 网关 | `https://ai-gateway.kilo.ai/api/v1`（OpenAI 兼容） |
| 镜像 | `https://kilo.ai/api/gateway/v1`（行为一致） |
| 模型列表 | `GET /models` → **464 个** |
| **匿名调用** | `POST /chat/completions {"model":"kilo-auto/free"}` → **200** |
| 无 Key 打付费模型 | 401 `PAID_MODEL_AUTH_REQUIRED` |
| 错 Key | 401 `INVALID_TOKEN` |
| 免费限制 | 约 **200 请求/小时/IP** |
| 注册入口 | `app.kilo.ai`：邮箱 / Google / GitHub / GitLab / Claude / ChatGPT / Apple / LinkedIn / Anaconda / 企业 SSO |

实测响应（匿名）：

```json
{"id":"gen-…","object":"chat.completion","model":"nvidia/nemotron-3-ultra-550b-a55b:free","provider":"Nvidia", …}
```

也就是说：**`kilo-auto/free` 会自动路由到别家的免费模型**，不需要登录、不需要 Key。
所以这条线先跑**匿名免费池**，付费模型再挂 JWT。

## 二、为什么这条线没有"注册机"

能匿名用免费模型 → 不需要批量开号。真正要号的只有付费模型，而付费号的价值全部绑在
**充值余额**上，注册机产不出余额。所以做了两件事：

1. **匿名免费反代**（默认，开箱可用）
2. **可选付费 Key 池**（`app.kilo.ai → Your Profile` 复制 JWT，支持组织头）

## 三、用法

```bash
# 反代（网关侧）
GET  /api/admin/kilo/status
POST /api/admin/kilo/pool/import   {"email":"me","apiKey":"<JWT 或留空>","orgId":""}
GET  /kilo/v1/models
POST /kilo/v1/chat/completions     {"model":"kilo-auto/free","messages":[…]}

# worker（tools/kilo-reg）
python -m kilo_reg probe                      # 模型数 + 匿名可用 + 镜像
python -m kilo_reg free -n 20                 # 列免费模型
python -m kilo_reg chat --model kilo-auto/free
python -m kilo_reg verify --key <JWT>         # 付费 Key 是否真能用
python -m kilo_reg import --keys-file k.txt   # 导入 Key（一行一个，可带 |orgId）
```

## 四、模型清单（免费子集，实测）

```
kilo-auto/free
baidu/ernie-5.5-flash-preview:free
liquid/lfm-3-1.7b:free
particle-ai/particle-1:free
recursive/flint-v1.0:free
nvidia/nemotron-3.5-lightning:free
nvidia/nemotron-3.5-super-vl:free
nvidia/nemotron-3-ultra-550b-a55b:free
nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free
```

`python -m kilo_reg free` 永远以线上为准（上游随时会加/减）。

## 五、错误分类（批量换号依据）

| kind | 含义 | 动作 |
| --- | --- | --- |
| `kilo_paid_requires_key` | 匿名打付费模型 | 提示补 Key，或退回 `:free` |
| `kilo_invalid_key` | JWT 失效/过期 | 换号 |
| `kilo_out_of_credits` | 402 余额不足 | 换号 |
| `kilo_org_blocked` | 403 组织策略禁模型 | 换组织或换号 |
| `kilo_rate_limited` | 429（免费层 200/h/IP） | 换出口 / 降速 |
| `kilo_payload_too_large` | 413（20MB 上限） | 截断请求 |
| `kilo_upstream_error` | 5xx（含上游 402 被转 503） | 重试/换号 |

## 六、验证

```bash
python -m pytest tools/kilo-reg/tests -q     # 16 项：免费判定/模型切分/匿名 chat/Bearer+Org/错误分类/Key 池
node --test tests/lines-routes.test.mjs      # /api/admin/kilo/* 与 /kilo/v1/ 注册齐全
python -m kilo_reg probe                     # 真机：464 模型、匿名 200
```
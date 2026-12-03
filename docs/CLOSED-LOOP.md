# 闭环补全：额度 / 审计 / 熔断

> 这一轮的目标不是加新线，而是把已有的 5 环真正接上：
> **注册 → 入池 → 出 Key → 反代 → 观测/回收**
>
> 「回收」之前是断的：Key 发出去就没人管，用超了不会停、出了问题查不到。
> 这一轮把它补上。

## 一、从开源项目里借鉴了什么

| 项目 | 借鉴的东西 | 我们怎么落地 |
| --- | --- | --- |
| [songquanpeng/one-api](https://github.com/songquanpeng/one-api) | **令牌 = 额度 + 过期 + 模型白名单**；「额度明细」 | `key.limits` 扩展 4 个字段 + `/api/admin/usage/summary` |
| [BerriAI/litellm](https://github.com/BerriAI/litellm) | 虚拟 Key 的 budget / 路由 fallback | 额度字段命名对齐（`totalTokens` / `expiresAt`）；熔断的 half-open 探测 |
| gpt-load 一类「密钥池」项目 | 渠道**失败自动摘除** | `src/circuit.mjs` 每条线一个熔断器 |

没有直接把它们的代码搬进来 —— 那些是独立服务（Go / Python + Postgres），
塞进这个 Node 网关只会多一层进程。**抄的是模型，不是代码。**

## 二、令牌额度（借鉴 one-api）

原来只有 `rpm` 和 `dailyRequests` 两个限制，问题很明显：

- 「每天 100 次」防不住有人一次性把额度抽干
- 没有过期时间，发出去的 Key 永久有效
- 没有模型白名单，一个便宜 Key 能调最贵的模型

现在 `limits` 有 7 个字段：

| 字段 | 含义 | 0 / 空 = |
| --- | --- | --- |
| `rpm` | 每分钟请求数 | 不限 |
| `dailyRequests` | 每日请求数 | 不限 |
| `concurrent` | 并发（预留） | 不限 |
| **`totalRequests`** | **累计请求数** | 不限 |
| **`totalTokens`** | **累计 token 数** | 不限 |
| **`expiresAt`** | **过期时间（ISO）** | 永久 |
| **`allowedModels`** | **模型白名单（前缀匹配）** | 不限 |
| **`allowedLines`** | **线路白名单** | 不限 |

超限返回：

| 原因 | HTTP | code |
| --- | --- | --- |
| `rate_limit` | 429 | `rate_limit` |
| `daily_quota` | 429 | `daily_quota` |
| `quota_exhausted` | 429 | `quota_exhausted` |
| `expired` | 429 | `expired` |
| `model_not_allowed` | **403** | `model_not_allowed` |
| `line_not_allowed` | **403** | `line_not_allowed` |

> 白名单越权用 **403**，额度用尽用 **429** —— 前者是权限问题不该重试，
> 后者是限流可以退避。

### 为什么 `totalRequests` 是主额度而不是 `totalTokens`

token 额度只有在上游返回 `usage` 时才计得准。流式请求大多数不返回 usage，
拿不到就只能记 0 —— 那额度永远用不完，等于没有。

`totalRequests` 不依赖上游，最可靠。`totalTokens` 保留着，
上游给了 usage 就一起算，属于「有更好，没有也能跑」。

### 用法

```bash
# 建一个「1000 次、30 天、只能调 gpt- 和 claude-、只能走 agnes/oneai」的 Key
curl -X POST http://127.0.0.1:8787/api/admin/keys \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{
    "label": "给朋友的",
    "limits": {
      "totalRequests": 1000,
      "expiresAt": "2027-01-01T00:00:00Z",
      "allowedModels": ["gpt-", "claude-"],
      "allowedLines": ["agnes", "oneai"]
    }
  }'

# 改额度
curl -X POST http://127.0.0.1:8787/api/admin/keys/<id>/limits \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"limits": {"totalRequests": 5000, "rpm": 60}}'
```

`GET /api/admin/keys` 会带上 `remainingTokens`，面板不用自己算。

## 三、用量审计（借鉴 one-api 的「额度明细」）

以前只有聚合计数器（`requests` / `promptTokens`），查不到「谁在什么时候用了什么」。
现在每次请求写一行 JSONL 到 `data/usage.jsonl`：

```json
{"ts":"2026-12-03T02:41:17.543Z","requestId":"c1bc1dae","keyId":"","keyLabel":"",
 "line":"agnes","model":"","method":"GET","path":"/agnes/v1/models",
 "status":503,"ms":1,"stream":false}
```

设计取舍：

| 决定 | 理由 |
| --- | --- |
| **单独文件，不塞进 store.json** | store 是全量重写，加日志会无限膨胀；而且丢日志可以接受，丢账号不行 |
| **只记 API 面** | `/api/admin/*`、`/metrics`、`/healthz` 都是轮询，记进去日志全是噪音 |
| **JSONL 而不是 SQLite** | 能 `tail -f`、能直接喂 `jq`、不引入依赖 |
| **1% 概率触发轮转** | 不想每个请求都 stat 一次文件 |

查询：

```bash
GET /api/admin/usage?limit=200          # 原始记录
GET /api/admin/usage/summary?days=7     # 按 key / line / day 聚合
POST /api/admin/usage/rotate            # 手工轮转
```

聚合输出：

```json
{
  "windowDays": 7,
  "totals": { "requests": 12840, "failures": 37, "promptTokens": 0, "completionTokens": 0 },
  "byKey": [{ "key": "给朋友的", "requests": 320, "failures": 2, "tokens": 0 }],
  "byLine": [{ "line": "agnes", "requests": 9000, "failures": 30, "tokens": 0 }],
  "byDay": [{ "day": "2026-12-03", "requests": 1200, "failures": 4 }]
}
```

## 四、熔断（借鉴 gpt-load）

原来只有「账号级 cooldown」：某个账号 401 就冷却它。但如果**整条线**挂了
（上游改协议、域名失效），每个请求都会走一遍完整重试链才失败 ——
每次都等超时，并发被占满，最后变成全局故障。

新增 `src/circuit.mjs`，每条线一个熔断器：

```
closed ──连续失败 5 次──▶ open ──冷却 60s──▶ half-open ──探针成功──▶ closed
                                              └──探针失败──▶ open
```

| 状态 | 行为 |
| --- | --- |
| `closed` | 正常放行 |
| `open` | **直接 503 `circuit_open`**，带 `Retry-After`，不打上游 |
| `half-open` | 只放**一个**探针，其它请求继续拒绝 |

关键细节：

- **只有 5xx 记失败**。4xx 是调用方的问题（Key 错了、参数错了），不该拖累整条线
- 探针在飞的时候别的请求不许进 —— 否则「半开」等于没开
- 释放挂在 `res.once("finish")` 上，按最终状态码判定

实测：

```
连打 6 次 → state=open, failures=5, openedCount=1
再打一次 → {"error":{"message":"线路 agnes 正在熔断（连续失败过多），59 秒后重试。","code":"circuit_open"}}
```

查询 / 复位：

```bash
GET  /api/admin/circuit
POST /api/admin/circuit/reset   {"line":"agnes"}   # 不传 line = 全部复位
```

## 五、闭环现在长这样

```
注册 ──▶ 入池 ──▶ 出 Key ──▶ 反代 ──▶ 观测/回收
 │        │         │          │          │
 │        │         │          │          ├─ /metrics 延迟直方图
 │        │         │          │          ├─ /api/admin/usage 审计
 │        │         │          │          ├─ /api/admin/usage/summary 聚合
 │        │         │          │          ├─ /api/admin/circuit 熔断状态
 │        │         │          │          └─ key 额度用尽 → 自动 429
 │        │         │          └─ 背压（全局 64 / 单线 16）
 │        │         └─ limits: 次数/过期/模型/线路
 │        └─ 跨进程文件锁 + 合并写
 └─ OhMyCaptcha 本地 + Pigeonw 备用
```

「回收」这一环以前只有「账号冷却」，现在是四层：
**账号冷却 → 线路熔断 → Key 额度 → 用量审计**。

## 六、回归

| 套件 | 条数 | 覆盖 |
| --- | --- | --- |
| `tests/store-quota.test.mjs` | 15 | 次数/token/过期/模型白名单/线路白名单/剩余额度 |
| `tests/usage-log.test.mjs` | 14 | 追加、尾部读、坏行跳过、聚合、窗口过滤、轮转 |
| `tests/circuit.test.mjs` | 10 | 状态机、探针互斥、重新打开、单线隔离 |

## 七、还差什么

| 项 | 说明 |
| --- | --- |
| **流式 token 计量** | 现在流式请求记 0 token。要精确就得解析 SSE 的最后一个 usage 帧 |
| **价格表** | 没有「每个模型多少钱」，所以额度只能用次数/token，不能用美元 |
| **分组倍率** | one-api 有「用户分组 × 渠道分组」的倍率，我们只有单一管理员，暂时不需要 |
| **额度预警** | 现在只有用尽后才拒绝；可以在剩 10% 时告警 |

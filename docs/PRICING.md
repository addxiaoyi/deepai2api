# 价格表 + 预算额度

> 上一轮把「次数/token」额度补上了。这一轮把它变成**钱**，并且加上用尽前的预警。
>
> 面板上「这个 Key 花了 $3.42 / 预算 $10」比「用了 128 万 token」直观得多。

## 一、价目表

`data/pricing.json`（不存在就用内置默认）：

```json
{
  "models": {
    "gpt-6":         { "input": 2.5,  "output": 10 },
    "gpt-":          { "input": 2,    "output": 8 },
    "claude-opus":   { "input": 15,   "output": 75 },
    "claude-sonnet": { "input": 3,    "output": 15 },
    "claude-haiku":  { "input": 0.8,  "output": 4 },
    "glm-":          { "input": 0.6,  "output": 2.2 },
    "deepseek-":     { "input": 0.27, "output": 1.1 },
    "qwen-":         { "input": 0.4,  "output": 1.2 },
    "default":       { "input": 0,    "output": 0 }
  }
}
```

单位统一 **USD / 每 100 万 token**。

### 匹配规则

```
精确匹配  >  最长前缀匹配  >  default
```

所以 `gpt-6` 不会被 `gpt-` 抢走，`claude-haiku-5-5` 会命中 `claude-haiku` 而不是 `claude-`。

### 为什么 default 是 0

没配价目的模型按 **不计费** 处理。这样新线接进来时不会因为「没填价目」
直接把用户拦死 —— 宁可少收，不可误伤。

## 二、Key 预算

`limits` 新增第 8 个字段：

| 字段 | 含义 | 0 = |
| --- | --- | --- |
| **`budgetUSD`** | **预算（美元）** | 不限 |

配合 `spentUSD`（累计花费）和 `remainingUSD`（剩余）：

```bash
# 建一个 10 美元预算的 Key
curl -X POST http://127.0.0.1:8787/api/admin/keys \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"label":"付费用户","limits":{"budgetUSD":10,"rpm":60}}'
```

`GET /api/admin/keys` 返回：

```json
{
  "label": "付费用户",
  "requests": 42,
  "spentUSD": 0.37,
  "remainingUSD": 9.63,
  "limits": { "budgetUSD": 10, "rpm": 60 }
}
```

超额返回 `429 budget_exhausted`：

```json
{"error":{"message":"该 Key 预算已用尽（$10/$10）。","code":"budget_exhausted"}}
```

## 三、成本怎么算出来的

关键问题：**token 从哪来**。

| 请求类型 | 上游给 usage 吗 | 我们的处理 |
| --- | --- | --- |
| 非流式 JSON | 一般给 | **读下来解析 usage，算成本，再原样发回** |
| 流式 SSE | 一般不完整给 | 记 0（只有 `totalRequests` 额度生效） |

非流式的实现细节：`relay()` 里加了个 `onUsage` 回调，
当 content-type 是 `application/json` 时先把 body 读成字符串，
`JSON.parse` 取 `usage.prompt_tokens` / `usage.completion_tokens`，
算完成本再把**原文**写回去（`Content-Length` 按实际字节数）。

> 流式不这么做 —— 缓冲 SSE 等于把流式变成非流式，用户会感觉「卡住然后一次性吐完」。

### 实测

```
quote: claude-haiku-5-5, 1M 输入 + 1M 输出
→ {"ok":true,"costUSD":4.8}        # 0.8 + 4.0
```

```
GET /api/admin/pricing
{"unit":"USD / 1M tokens","rows":13,"default":{"input":0,"output":0}}
```

## 四、额度预警

额度用尽后才 429 已经晚了 —— 用户那边是直接报错。
autopilot 每轮检查，剩 10% 就告警：

```json
{ "keyBudgetWarnRatio": 0.1 }
```

覆盖三种额度：

- `remainingUSD <= budgetUSD × 0.1`
- `remainingTokens <= totalTokens × 0.1`
- `totalRequests - requests <= totalRequests × 0.1`

告警内容形如：

```
[告警/warn] 令牌额度即将用尽 — 付费用户: 预算剩 $0.83/$10；给朋友的: 次数剩 40/1000
```

## 五、接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/admin/pricing` | 价目表 + 汇总 |
| POST | `/api/admin/pricing` | 覆盖价目（按 pattern 合并） |
| POST | `/api/admin/pricing/quote` | 试算：给 model + tokens 返回成本 |
| GET | `/api/admin/keys` | 带 `spentUSD` / `remainingUSD` |
| POST | `/api/admin/keys/<id>/limits` | 改额度（含 budgetUSD） |

## 六、回归

| 套件 | 条数 | 覆盖 |
| --- | --- | --- |
| `tests/pricing.test.mjs` | 14 | 精确/最长前缀/default、大小写、成本计算、负值 clamp、坏文件容错 |
| `tests/store-quota.test.mjs` | 19（+4） | budgetUSD 用尽、spentUSD 累加、只有 cost 也记、remainingUSD |

```bash
npm run test:pricing
```

## 七、还差什么

| 项 | 说明 |
| --- | --- |
| **流式 token 计量** | 要精确就得解析 SSE 最后一个 usage 帧（需要上游支持 `stream_options.include_usage`） |
| **分组倍率** | one-api 的「用户组 × 渠道组」倍率，单管理员暂时不需要 |
| **充值** | 现在是人工改 `budgetUSD`，没有充值入口 |
| **账单导出** | 有 JSONL 但没做成 CSV/PDF 账单 |

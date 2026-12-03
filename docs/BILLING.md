# 流式计量 + 账单导出

> 上一轮说「流式记 0 token」。这一轮补上，并把用量做成能开账单的 CSV。

## 一、流式 token 计量

### 难点

流式请求的 usage 藏在 SSE 帧里：

```
data: {"id":"...","choices":[{"delta":{"content":"你"}}]}

data: {"id":"...","usage":{"prompt_tokens":12,"completion_tokens":34}}
```

三个坑：

1. **不能用 `await upstream.text()`** —— 那会把流式变成非流式，用户会感觉「卡住然后一次性吐完」
2. **chunk 边界会切碎 JSON** —— 一行 `data: {...}` 可能被拆到两个 chunk
3. **不能把整个流攒在内存里** —— 长回答几十 MB，攒着就 OOM

### 做法

`src/sse-usage.mjs`：增量解析器

```
push(chunk) → 拼进缓冲区 → 按 \n 切行 → 每行只看 data: 开头且含 "usage"
            → JSON.parse → 返回 usage 或 null
flush()    → 处理最后一行没换行的残留
```

三道防线：

| 防线 | 值 | 作用 |
| --- | --- | --- |
| 单行上限 | 64 KB | 超长行直接跳过，不解析 |
| 缓冲区上限 | 256 KB | 超了砍前半段（usage 总在末尾附近） |
| 廉价预筛 | `includes('"usage"')` | 不对每个 token 帧做 JSON.parse |

`relay()` 里的接入：

```js
const usageParser = onUsage ? createSseUsageParser() : null;
for await (const chunk of upstream.body) {
  const found = usageParser?.push(chunk);
  if (found) streamedUsage = found;
  res.write(chunk);     // 原样转发，不缓冲
}
if (streamedUsage) onUsage(streamedUsage);
```

### 覆盖情况

| 场景 | 是否计费 |
| --- | --- |
| 非流式 JSON 带 usage | ✅ |
| 流式 SSE 带 usage 帧（`stream_options.include_usage`） | ✅ |
| 流式但没有 usage 帧 | ❌ 记 0（上游不给，没法算） |
| 上游报错 | ❌ |

第三种仍然只能靠 `totalRequests` 额度兜底。这是上游的限制，不是我们能在网关侧猜出来的。

## 二、账单

### JSON 视图

```bash
GET /api/admin/usage/bill?days=30
```

```json
{
  "windowDays": 30,
  "currency": "USD",
  "totalCost": 12.3456,
  "keys": [
    {
      "key": "付费用户",
      "requests": 3200,
      "failures": 12,
      "promptTokens": 1200000,
      "completionTokens": 3400000,
      "costUSD": 9.8,
      "firstAt": "2026-11-05T...",
      "lastAt": "2026-12-03T..."
    }
  ]
}
```

按**金额倒序**，因为它就是账单本身。

### CSV 导出

```bash
GET /api/admin/usage/export?days=30&format=csv
GET /api/admin/usage/export?days=30&format=csv&key=付费用户
GET /api/admin/usage/export?days=30&format=jsonl
```

14 列：

```
ts,requestId,keyLabel,keyId,line,model,method,path,status,ms,stream,promptTokens,completionTokens,costUSD
```

实测：

```
﻿ts,requestId,keyLabel,keyId,line,model,method,path,status,ms,stream,promptTokens,completionTokens,costUSD
2026-12-03T02:41:17.543Z,c1bc1dae-1265-4b,,,agnes,,GET,/agnes/v1/models,503,1,false,,,
```

### 两个细节

**BOM**：CSV 前面加了 `\uFEFF`。不加的话 Excel 打开中文列名是乱码。

**CSV 转义**：逗号、双引号、换行都按 RFC 4180 转义 —— 否则 `keyLabel` 里有个逗号整张表就错位。

## 三、接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/admin/usage/bill?days=30` | 账单（按金额排序） |
| GET | `/api/admin/usage/export?days=30&format=csv&key=` | 导出 CSV |
| GET | `/api/admin/usage/export?days=30&format=jsonl` | 导出 JSONL |

## 四、回归

| 套件 | 条数 | 覆盖 |
| --- | --- | --- |
| `tests/sse-usage.test.mjs` | 13 | chunk 切分、半截 JSON、多帧取最后、Buffer、flush、超长行、缓冲上限 |
| `tests/usage-log.test.mjs` | 22（+8） | CSV 表头/转义/空值、bill 排序/汇总/首末时间、export 过滤 |

```bash
npm run test:billing
```

## 五、闭环最终形态

```
注册 → 入池 → 出 Key（次数/token/预算/过期/白名单）
                    ↓
                 反代（背压 + 熔断 + 故障转移）
                    ↓
                 观测（延迟直方图 + 审计 JSONL + 聚合）
                    ↓
                 回收（额度用尽 429 + 剩 10% 预警 + 账单导出）
```

## 六、还差什么

| 项 | 说明 |
| --- | --- |
| **充值入口** | 现在只能人工改 `budgetUSD`，没有自助充值 |
| **分组倍率** | one-api 的「用户组 × 渠道组」倍率，单管理员暂时不需要 |
| **发票/对账单** | CSV 能喂 Excel，但没有 PDF 模板 |
| **实时余额面板** | 后端有了 `remainingUSD`，WebUI 还没做可视化 |

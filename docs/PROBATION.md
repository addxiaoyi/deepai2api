# 恢复后的观察期（probation）

> 捞回来的号直接全量放行，很可能会「用两次又挂 → 再隔离」来回抖动。
> 对调用方的伤害比一直隔离还大。
>
> 观察期就是给它一个**请求预算**：跑够成功次数才转正，失败够次数就打回。

## 一、状态机多了一档

```
healthy ──连续失败──▶ degraded ──▶ quarantined ──▶ retired
                            ▲            │
                            │            │ 探活成功
                            │            ▼
                            └──────  probation  ──成功够──▶ healthy
                                         │
                                         └──失败够 / 预算耗尽──▶ quarantined
```

观察期不是「更差的 healthy」，也不是「更好的 quarantined」，它是独立阶段：

- `healthy = true`（能接活）
- 但有**请求预算**，用完就不再派活
- 调度排序在 `degraded` 之后（毕竟它还没证明自己）

## 二、默认参数

```json
{
  "probation": {
    "enabled": true,
    "budget": 6,
    "minSuccesses": 4,
    "maxFailures": 2,
    "maxAgeMs": 7200000
  }
}
```

| 字段 | 含义 | 为什么 |
| --- | --- | --- |
| `budget: 6` | 观察期内最多跑 6 次 | 有终点，不会永远吊着 |
| `minSuccesses: 4` | 成功 4 次转正 | 4/6 ≈ 67%，能过滤掉「偶尔能通」的号 |
| `maxFailures: 2` | 失败 2 次打回 | 观察期里失败两次，说明还是不稳定 |
| `maxAgeMs: 2h` | 超时没达标也打回 | 防止一个号长期挂在观察期吃流量 |

**为什么用「请求预算」而不是「按比例放流量」**：按比例要随机数，测试不好写、行为也不好解释；预算天然有终点——跑满 6 次一定出结果。

## 三、推进逻辑

| 事件 | 结果 |
| --- | --- |
| 成功，`successes + 1 < minSuccesses` | `continue` 继续观察 |
| 成功，`successes + 1 >= minSuccesses` | `pass` → `healthy`，清空进度 |
| 失败，`failures + 1 >= maxFailures` | `fail` → `quarantined` |
| 失败，且 `successes + failures >= budget` | `fail` → `quarantined`（预算耗尽未达标） |
| 超 `maxAgeMs` | 不再派活 |

**观察期里失败不累加 `strikes`** —— 它走自己的预算。否则一个刚捞回来的号失败一次就可能直接重新隔离，观察期就没意义了。

## 三点五、观察期靠「主动探活」推进，不等用户流量

这是实现里最重要的一条，也是踩过的坑。

观察期在调度里排在 `healthy` 后面 —— **只要池里有健康的号，它永远轮不到**。
那样预算永远耗不完，最后只能等 `maxAgeMs` 超时打回，观察期就成了摆设。

所以观察期不走用户流量，走**定时探活**：

```json
{ "probation": { "probeIntervalMs": 300000 } }
```

每 5 分钟探一次，成功就 `successes + 1`，失败就 `failures + 1`。
达标转正之后，它才真正参与用户流量调度。

实测（间隔调到 1 秒、连跑 6 轮）：

```
第 1 轮  planned=0  probation 0/6
第 2 轮  planned=1  probation 0/6
第 3 轮  planned=1  probation 1/6
第 4 轮  planned=1  probation 2/6
第 5 轮  planned=1  probation 3/6 → pass
第 6 轮  planned=0  state=healthy       ← 转正
```

## 四、调度

`scheduler.candidates` 多了一道门：

```js
store.accounts.filter((account) =>
  isUsable(account, t) && evaluateProbation(account, { now: t }).allow
)
```

排序权重：

```
healthy(0) → degraded(1) → probation(2) → quarantined(3) → retired(4)
```

观察期排在 degraded 后面，是因为 degraded 至少是「长期在服务、只是有点问题」，
而 probation 是「刚捞回来、还没证明自己」。

## 五、实测

```
# 造一个隔离账号
state=quarantined, strikes=12, 冷却已过

POST /api/admin/recovery/run
→ planned=1 recovered=1

# 盘上直接看
tifuzacoc12: state=probation healthy=True probation=0/6
```

**不是直接回 healthy，而是进观察期** —— 这正是这一轮要的效果。

## 六、接口

`GET /api/admin/recovery` 多了一个 `inProbation`：

```json
{
  "outOfService": 0,
  "inProbation": 1,
  "due": 0
}
```

`GET /api/admin/state` 里每个账号多了：

```json
{
  "label": "tifuzacoc12",
  "state": "probation",
  "probation": { "successes": 2, "failures": 1, "budget": 6, "startedAt": "..." }
}
```

## 七、配置

和养号、恢复共用 `data/warmup.json`：

```json
{
  "policy": { "idleDays": 7 },
  "recovery": { "baseBackoffMs": 300000 },
  "probation": { "budget": 6, "minSuccesses": 4, "maxFailures": 2 }
}
```

关掉观察期（恢复后直接 healthy）：

```json
{ "probation": { "enabled": false } }
```

## 八、回归

| 套件 | 条数 | 覆盖 |
| --- | --- | --- |
| `tests/probation.test.mjs` | 18 | 参数归一、进入、预算门控、成功/失败/预算耗尽、进度 |
| `tests/store-health.test.mjs` | 15（+3） | 真实 store：成功 4 次转正、失败 2 次打回、失败不累加 strikes |
| `tests/recovery-runner.test.mjs` | 10（+1） | 恢复默认进观察期、关掉则直接 healthy |

```bash
npm run test:probation
```

## 九、还差什么

| 项 | 说明 |
| --- | --- |
| **渐进放量** | 现在是「预算」而不是「按比例」，可以考虑观察期后期逐步提高份额 |
| **按线调参数** | 稳定的线可以 budget 更小、minSuccesses 更低 |
| **观察期失败原因统计** | 现在只记 `lastError`，可以按失败类型聚合 |

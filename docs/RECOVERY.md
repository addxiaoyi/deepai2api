# 自动恢复

> 上一轮加了降级阶梯，`quarantined` / `retired` 的号会被剔出候选。
> 但如果只是「上游抽风 10 分钟」，那些号本身是好的 —— 没人捞就永远躺在那儿。
>
> 这一轮补上闭环的最后一口：**隔离的号能自己回来。**

## 一、和养号的区别

| | 养号（warmup） | 恢复（recovery） |
| --- | --- | --- |
| 目的 | **预防**：号还活着，保持活跃 | **治疗**：号已被摘掉，试试还能不能回来 |
| 对象 | `healthy` / `degraded` | `quarantined` / `retired` |
| 节奏 | 按闲置天数（默认 7 天） | 按指数退避（5 分钟起） |
| 失败后果 | `failStreak += 权重` | 退避时间翻倍 |

两者用同一个探活函数（`warmOne(account, "probe")`），区别只在调度策略。

## 二、指数退避

```
第 1 次尝试 → 等 5 分钟
第 2 次     → 等 10 分钟
第 3 次     → 等 20 分钟
第 4 次     → 等 40 分钟
…           封顶 24 小时
```

**为什么不是固定间隔**：刚隔离时可能只是瞬时抖动，早探有收益；
但如果一个号连续 10 次都探不活，就没必要每 5 分钟去打一次 —— 那是浪费。

`retired` 的起点更高（1 小时），因为它被判的是「失效」而不是「暂时摘掉」。

## 三、retired 默认不自动捞

```json
{ "recovery": { "reviveRetired": false } }
```

`retired` 是「连续 20 分、判定真失效」的结果。自动捞回来大概率又是一轮
「探活成功 → 用两次又挂 → 再隔离」，反复折腾。

真要开，还得满足**连续多次成功**：

```json
{ "recovery": { "reviveRetired": true, "retiredSuccesses": 2 } }
```

两次成功之间也走退避 —— 不是连打两次。

## 四、判定

```
enabled? ──否──> 不捞
  │是
state 是 healthy/degraded? ──是──> 不捞（还在服务）
  │否
state 是 retired 且没开 reviveRetired? ──是──> 不捞（等人工）
  │否
正在探活? ──是──> 不捞（单飞）
  │否
距上次尝试 ≥ 退避时间? ──否──> 不捞
  │是
  探活
```

## 五、接口

```bash
GET  /api/admin/recovery            # 谁离线、谁该探
POST /api/admin/recovery/run        # 跑一轮（{"dryRun": true} 只排练）
```

概览：

```json
{
  "total": 2,
  "outOfService": 1,
  "due": 1,
  "policy": { "baseBackoffMs": 300000, "maxBackoffMs": 86400000, "maxPerRound": 2, "reviveRetired": false },
  "accounts": [
    { "label": "tifuzacoc12", "state": "quarantined", "due": true, "reason": "first" }
  ]
}
```

## 六、实测

造一个隔离账号（`state=quarantined`, `strikes=12`, 冷却已过）：

```
GET /api/admin/recovery
→ total=2 outOfService=1 due=1
   tifuzacoc12: state=quarantined reason=first

POST /api/admin/recovery/run
→ planned=1 probed=1 recovered=1 stillOut=0
   tifuzacoc12: ok=True
```

跑完直接看盘：

```
tifuzacoc12: healthy=True state=healthy strikes=0
```

**真探活、真写回**，不是只改内存。

## 七、恢复后写回什么

```js
{
  state: "healthy",
  strikes: 0,
  healthy: true,
  cooldownUntil: 0,
  lastError: null,
  lastFailureKind: null,
  retiredAt: null,
  status: "active"   // LinePool 用这个字段过滤
}
```

`status` 必须复位 —— 不然 `LinePool.healthy()` 里那条 `status === "active"` 会继续把它挡在外面。

## 八、autopilot 集成

```
一轮结束：健康 2/2，池异常 0，补池 0，导出清理 0，缓存清理 0，打码 OK，养号 0，捞回 0，data 50.6MB
```

`data/autopilot.json` 里 `"recovery": false` 可以关掉。

策略和养号共用 `data/warmup.json`：

```json
{
  "policy": { "idleDays": 7 },
  "recovery": {
    "baseBackoffMs": 300000,
    "maxBackoffMs": 86400000,
    "maxPerRound": 2,
    "reviveRetired": false,
    "retiredSuccesses": 2
  }
}
```

## 九、修的一个坑

`collectWarmAccounts` 之前没把 `state` / `strikes` 带出来 —— 于是恢复逻辑看到的
每个号都是 `healthy`，`outOfService` 永远是 0，**整个功能等于没接**。

补上之后才发现：`LinePool` 的 `record` 里字段名是 `failures` 不是 `strikes`，
所以两边都要兼容：

```js
strikes: record.strikes ?? record.failures ?? 0
```

## 十、回归

| 套件 | 条数 | 覆盖 |
| --- | --- | --- |
| `tests/recovery.test.mjs` | 25 | 退避序列、封顶、retired 门槛、单飞、重试递增、排期优先级 |
| `tests/recovery-runner.test.mjs` | 9 | 探活成功/失败、异常不中断、dryRun、回调抛错、retired 两次成功 |

```bash
npm run test:recovery
```

## 十一、闭环现在完整了

```
注册 → 入池 → 出 Key → 反代 → 观测 → 回收
                                      ├─ 额度用尽 → 429
                                      ├─ 额度预警 → 告警
                                      ├─ 连续失败 → 降级 → 隔离 → 下线
                                      └─ 隔离/下线 → 退避探活 → 自动捞回 ← 本轮
```

「回收」这一环终于不是单向的了。

## 十二、还差什么

| 项 | 说明 |
| --- | --- |
| **恢复后观察期** | 捞回来立刻全量放行有风险，可以先给低权重跑一阵 |
| **失败样本留痕** | 只记 `lastRecoverError`，可以留最近 N 条 |
| **按线调退避** | 现在全局 5 分钟起，稳定的线可以更短 |

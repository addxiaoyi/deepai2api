# 养号 / 保号

> 号池不是「建好就完了」。号会冷、会掉、会失效 —— 不主动管，等用户请求时才发现就已经晚了。

## 一、为什么需要

| 问题 | 后果 |
| --- | --- |
| 平台把长期零调用的号标记为不活跃 | 免费额度不再刷新，严重的直接回收 |
| token 悄悄过期 | 用户请求时才 401，体验断崖 |
| 浏览器注册的号长期不登录 | apple / poe 要求重新验证，等于废号 |
| 号池里有死号没人发现 | 每次请求先撞一次 401 才换下一个，白白多一次延迟 |

养号就是**定期、轻量、有节奏地动一下号**，顺便把死号提前挑出来。

## 二、策略

`data/warmup.json`：

```json
{
  "policy": {
    "enabled": true,
    "idleDays": 7,
    "minIntervalHours": 24,
    "maxPerRound": 3,
    "maxFailStreak": 3,
    "newbornGraceDays": 3,
    "activeHours": [9, 10, 11, 14, 15, 16]
  },
  "lines": {
    "deepai": { "idleDays": 5 },
    "poe": { "idleDays": 10 },
    "apple": { "idleDays": 30 }
  }
}
```

| 字段 | 含义 | 为什么这么设 |
| --- | --- | --- |
| `idleDays` | 超过这么多天没动就养 | 7 天是多数平台判定「不活跃」的常见阈值 |
| `minIntervalHours` | 同一个号两次养号最小间隔 | **别把「养号」变成「刷号」** —— 太频繁反而更像机器人 |
| `maxPerRound` | 每轮最多动几个 | 养号本身要花额度，得控成本 |
| `maxFailStreak` | 连续失败几次算可疑 | 到阈值告警，通常意味着 key 已失效 |
| `newbornGraceDays` | 新号先放几天 | 刚注册就调用是最典型的机器人特征 |
| `activeHours` | 只在白天的这些小时跑 | 凌晨三点稳定发请求，谁看都假 |

内置线级预设（可被 `lines` 覆盖）：

| 线 | idleDays | 模式 | 理由 |
| --- | --- | --- | --- |
| `deepai` | 5 | `chat` | 会话型，要真发一条消息才算活跃 |
| `poe` | 10 | `probe` | 探活就够，真对话费额度 |
| `apple` | 30 | `probe` | Apple ID 只要 30 天内登录过一次 |
| `aws` | 21 | `probe` | 同上 |

## 三、三种模式

| 模式 | 做什么 | 成本 |
| --- | --- | --- |
| `probe` | `GET {apiBase}/models`，能通就说明 key 还有效 | 几乎为零 |
| `chat` | 发一条 `max_tokens: 1` 的消息 | 1 个 token |
| `none` | 什么都不做，只记账 | 零 |

`probe` 的判定有个细节：**404 / 405 也算活着**。有些上游没有 `/models` 端点，
但 401/403 才是「key 被拒」。把 404 当死号会误杀一片。

## 四、判定逻辑

```
enabled? ──否──> 不养
  │是
healthy? ──否──> 不养（交给修复流程，别在死号上浪费额度）
  │是
冷却中? ──是──> 不养
  │否
24h 内养过? ──是──> 不养
  │否
新号 grace 期内? ──是──> 不养
  │否
max(lastUsedAt, lastWarmAt) 距今 ≥ idleDays? ──否──> 不养
  │是
  养
```

从来没被用过、也没养过的号直接算 `never-warmed`，并且**排在最前面**。

## 五、接口

```bash
GET  /api/admin/warmup              # 概览：谁该养、谁可疑
POST /api/admin/warmup/policy       # 改策略
POST /api/admin/warmup/run          # 跑一轮（{"dryRun": true} 只排练）
```

概览返回：

```json
{
  "total": 2,
  "due": 0,
  "suspicious": 0,
  "neverWarmed": 0,
  "policy": { "idleDays": 7, "maxPerRound": 3, "...": "..." },
  "accounts": [
    { "label": "tifuzacoc12", "line": "deepai", "due": false, "reason": "fresh", "idleDays": 0 }
  ]
}
```

演练：

```bash
curl -X POST .../api/admin/warmup/run -d '{"dryRun":true}'
# {"planned":2,"ran":0,"failed":0,"results":[{"label":"tifuzacoc12","reason":"idle","mode":"chat","dry":true}]}
```

## 六、记账

`data/warmup-state.json`：

```json
{
  "accounts": {
    "a1": {
      "lastAttemptAt": "2026-12-03T07:31:10Z",
      "lastOkAt": "2026-12-03T07:31:10Z",
      "lastWarmAt": "2026-12-03T07:31:10Z",
      "warmCount": 4,
      "failStreak": 0
    }
  }
}
```

关键：**失败不更新 `lastWarmAt`**，只累加 `failStreak`。
否则失败一次就被当成「刚养过」，要再等 24 小时才重试 —— 那正好掩盖了故障。

## 七、autopilot 集成

每轮自动跑，并做两件事：

1. 有号养成功 → 记日志
2. `suspicious > 0` → 告警「N 个号连续失败，可能已失效」

```
一轮结束：健康 2/2，池异常 0，补池 0，导出清理 0，缓存清理 0，打码 OK，养号 2，data 50.5MB
```

`data/autopilot.json` 里 `"warmup": false` 可以关掉。

## 八、必须说清的限制

**养号不能把死号养活。**

- key 被上游吊销 → 养号只会更快发现它死了
- Apple ID 要求人工二次验证 → 探活能过，但真要用还是得人
- 平台封号 → 养号反而可能加速（异常活动）

所以养号的定位是：**保持活跃 + 提前发现失效**，不是「续命」。

真要做「保号」，还得配合各线自己的续期机制（比如 `renewAppCheck`、token refresh），
这些在各自的线文档里。

## 九、回归

| 套件 | 条数 | 覆盖 |
| --- | --- | --- |
| `tests/warmup.test.mjs` | 28 | 策略 clamp、线级覆盖、7 种判定、排序、上限、activeHours、记账、dryRun、异常不中断 |

```bash
npm run test:warmup
```

## 十、下一步

| 项 | 说明 |
| --- | --- |
| **按账号价值排优先级** | 现在按闲置时长排；可以给高价值号（付费号）优先 |
| **养号成本统计** | 记下每轮花了多少 token，算「保号成本」 |
| **自动下线** | `failStreak` 到阈值只告警，可以进一步自动从池里摘掉 |
| **浏览器线真登录** | apple / poe 的 `probe` 只验 key；真保号要跑一次无头登录 |

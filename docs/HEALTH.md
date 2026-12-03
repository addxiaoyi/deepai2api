# 失败分类与账号降级

> 之前的逻辑很粗暴：`ok === false` → `healthy = false`。
> 一次 429、一次超时、一次上游 502，账号就被判死 —— 但它其实好好的。
>
> 这一轮把它改成分级：**按失败类型的证据强度加权，连续累计到阈值才降级。**

## 一、四类失败

| 类型 | 触发条件 | 权重 | 冷却 |
| --- | --- | --- | --- |
| `transient` | 429 / 5xx / 超时 / 网络抖动 | **1** | 60 秒 |
| `auth` | 401 / 403 / `auth_*` | **3** | 10 分钟 |
| `client` | 400 / 413 / 415 / 422 | **0** | 无 |
| `config` | 404 / 405 / 501 | **0** | 无 |

两个「权重 0」很重要：

- **400/422 是调用方写错了参数**，把账号记一笔等于冤枉它
- **404/405 是我们端点配错了**，同理

`501` 虽然是 5xx，但它通常是「这个接口没实现」，所以归到 config —— 判断顺序上必须放在 5xx 之前。

## 二、降级阶梯

累计权重和（`strikes`）：

| 区间 | 状态 | 能不能用 |
| --- | --- | --- |
| 0–4 | `healthy` | 正常 |
| 5–9 | `degraded` | **能**用，但排到后面 |
| 10–19 | `quarantined` | 从池里摘掉 |
| 20+ | `retired` | 判定失效，自动下线 |

换算成实际次数：

| 失败类型 | 降级 | 隔离 | 下线 |
| --- | --- | --- | --- |
| 限流 / 超时 / 5xx | **连续 5 次** | 10 次 | 20 次 |
| 401 / 403 | **连续 2 次**（2×3=6） | 4 次 | 7 次 |

鉴权失败权重高，是因为「key 被吊销」和「临时限流」的可信度完全不同。

## 三、一次成功就清零

```js
nextHealth({ state: "quarantined", strikes: 15 }, { ok: true })
// → { state: "healthy", strikes: 0 }
```

账号能正常返回就说明它活着，没道理继续记账。

## 四、冷却和状态是两回事

- **状态**（healthy/degraded/...）= 长期健康判断，要连续多次才降级
- **冷却**（cooldownUntil）= 短期避让，一次 429 也该等 60 秒再打

所以一次 429 的结果是：`state` 还是 `healthy`、`strikes = 1`、但**冷却 60 秒**。
既不会误判，也不会立刻又去撞墙。

## 五、自动下线

`quarantined` / `retired` 的号：

- `healthy = false` → `scheduler.candidates` 直接过滤掉
- `LinePool` 额外把 `status` 置为 `retired`、记 `retiredAt`
- **不删记录** —— 要能查到它是怎么死的、什么时候死的

## 六、调度排序

```
healthy(0) → degraded(1) → quarantined(2) → retired(3)
```

同档内再按 `lastUsedAt` 最久优先。降级的号不会被剔除，只是排在后面 ——
所有正常号都冷却时，它还能顶上。

## 七、养号也吃这套分类

`runWarmupRound` 里失败会先 `classifyFailure`，再按权重记账：

- 限流超时 → `failStreak += 1`
- 鉴权失败 → `failStreak += 3`
- 参数错误 → `failStreak += 0`（不赖账号）

这样「连续失败 3 次告警」不会被一串 429 触发。

## 八、顺手修的一个真 bug

压测那个「两个进程同时加账号」的测试时，发现它偶发丢一个账号（20 → 19）。
追下去是 `src/lock.mjs` 的问题：

```js
} catch {
  // 读不出来 → 当成崩溃残留 → unlink
}
```

**读不出来不等于崩溃残留**。持有者 `openSync(path, "wx")` 之后、`writeSync` 之前，
文件就是空的 —— 那几微秒里另一个进程读它，`JSON.parse("")` 抛异常，走进这个 catch，
把一把**活锁**删了。两个进程于是同时进临界区，后写的覆盖先写的。

修法：只有锁文件 `mtime` 确实超过 `staleMs` 才回收。

```js
let age = Date.now() - statSync(lockPath).mtimeMs;
if (age > staleMs) { unlinkSync(lockPath); continue; }
// 否则当作被占用，继续等
```

这个 bug 在生产里会静默丢账号，比测试失败严重得多。修完压测 30 次 0 失败。

## 九、顺便加固的写入

新增 `src/atomic-write.mjs`：

- `writeFileSync` → **`fsync`** → `rename`
- `rename` 遇 `EPERM` / `EBUSY`（Windows 上杀软、索引服务会短暂占用目标文件）**重试 8 次**
- 真失败才抛

`allmodels-pool` 的保存也改成「一次读拿到 `{hash, data}`」——
分两次读会出现「哈希还是旧的、内容已经是新的」的窗口。

## 十、回归

| 套件 | 条数 | 覆盖 |
| --- | --- | --- |
| `tests/health.test.mjs` | 27 | 四类分类、5/10/20 阶梯、2×401 降级、成功清零、权重 0 |
| `tests/store-health.test.mjs` | 12 | 真实 store：一次 429 不判死、5 次降级、10 次隔离、20 次下线、冷却时长 |
| `tests/lock.test.mjs` | 8 | 空锁不误删、老锁回收、死进程锁回收、并发计数不丢 |

```bash
npm run test:health
```

## 十一、还差什么

| 项 | 说明 |
| --- | --- |
| **自动恢复** | `quarantined` 现在只能靠一次成功回来；可以加「冷却后探活一次」 |
| **按线调阈值** | 现在 5/10/20 是全局的，可以按线的稳定性分别设 |
| **失败样本留痕** | 只记 `lastError`，可以留最近 N 条失败记录便于排障 |


## 十二、面板

WebUI 的 **号池中心**（`/admin/pools`）顶部多了一块「号池健康」：

- 五个计数：正常 / 降级 / 观察期 / 隔离 / 下线
- 需要注意的号列表：状态、连续失败、观察期进度、最后错误
- 三个按钮：**跑一轮养号** / **跑一轮恢复** / 刷新
- 每 15 秒自动刷新

数据来自一个新加的聚合接口 `GET /api/admin/health`：

```json
{
  "summary": { "total": 2, "healthy": 2, "degraded": 0, "probation": 0, "quarantined": 0, "retired": 0 },
  "warmup": { "due": 0, "suspicious": 0 },
  "accounts": [
    { "label": "tifuzacoc12", "line": "deepai", "state": "healthy", "strikes": 0, "probation": null }
  ]
}
```

一次请求给全，省得面板打 4 个接口再自己算。

链路：Svelte → `/api/v1/deepai/health-board`（Python router）→ 网关 `/api/admin/health`。

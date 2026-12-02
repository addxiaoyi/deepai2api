# 优化清单：已经做完的 / 还能做的

> 每一项都带实测数字，不写"理论上更快"。

## 一、这一轮做完的

### 1. 号池写盘：每次请求同步写 → 100ms 合并写

**问题**：`recordResult()` 每个请求都调 `save()`，而 `save()` 是
`writeFileSync(tmp) + renameSync`，同步阻塞事件循环。

**实测**（`npm run bench:pool`）：

| 账号数 | 优化前 | 优化后 |
| --- | --- | --- |
| 10 | 1.49 ms/次 | 0.001 ms/次 |
| 50 | 1.58 ms/次 | 0.002 ms/次 |
| 200 | 3.56 ms/次 | 0.001 ms/次 |
| 500 | 3.65 ms/次 | 0.001 ms/次 |

**折算**：100 个号时单进程上限从 **377 req/s** 提到 **40 万 req/s**
（写盘不再是瓶颈）。

**改动**：

- `save()` 默认「标记脏 + 延迟 100ms 合并写」
- 新增 `flush()` 立即写
- **结构性变更仍然立即写**：`add` / `remove` / `update` 传 `{ immediate: true }`
  —— 刚注册成功的号不能等 100ms 才落盘
- 进程退出（SIGINT/SIGTERM）调 `flushPools()` 刷干净

### 2. 跨进程写池会互相覆盖（真会丢号）

**问题**：`store` / `provider-pool` / `allmodels-pool` 三个池都有
`withFileLock` + 读盘合并，**只有 `LinePool` 是裸写**。

而这个池被五个地方同时写：

- 网关主进程（`recordResult`）
- 注册 worker 回推（`/pool/import`）
- CLI 导入
- autopilot 补池
- 导出脚本

裸写的后果：A 进程改了 account1，B 进程同时改了 account2，
后写的把先写的整个覆盖——**刚注册成功的号直接消失**。

**改动**（照抄 provider-pool 的成熟模式）：

- `withFileLock` 包住整个写
- 写前 `isNewerThan` 判断磁盘被动过，动过就先 `mergeLineAccounts`
- `deletedIds` 让跨进程删除能正确传播
- 合并规则：`updatedAt` 新的赢，但 `requests`/`failures`/`cooldownUntil` 取 max
  （不能因为合并把统计抹小）

**实测**：两个 node 进程各写 20 个号到同一个池 → 结果 **40 个，一个不丢**。

### 3. readiness 每条线都重读配置

**问题**：`/api/admin/lines` 里 21 条线每条都调 `readMailConfig()` +
`readCaptchaConfig()` = **42 次文件读**。

**改动**：按 5 秒窗口缓存（面板连刷不重复读盘，改配置最多 5 秒生效）。

**实测**：

| 指标 | 优化前 | 优化后 |
| --- | --- | --- |
| 单次 `/api/admin/lines` | 19–27 ms | 17 ms |
| 100 并发吞吐 | 59 req/s | 94 req/s |

### 4. 新增回归测试

| 文件 | 覆盖 |
| --- | --- |
| `tests/pool-flush.test.mjs` | 7 条：立即写 vs 延迟写、flush 幂等、500 次性能 |
| `tests/pool-cross-process.test.mjs` | 6 条：双进程不丢号、删除不复活、计数取 max、锁占满时保留脏标记 |

---

## 二、还能做的（按收益排序）

### P0 · 会真丢数据或真挂

| 项 | 现状 | 建议 |
| --- | --- | --- |
| **`data/autopilot.json` 明文存管理口令** | 被 gitignore 了，但落盘明文 | 改成只从 `DEEPAI_GATEWAY_TOKEN` 环境变量读 |
| **`server.mjs` 4503 行 / 116 个路由** | 单文件，改一处要滚很久 | 按域拆成 `routes/lines.mjs`、`routes/pools.mjs`、`routes/register.mjs` |
| **95 个空 `catch {}`** | 有 18 个在 `server.mjs` | 至少把吞掉写盘错误的几个改成 log |
| **没有 lint / 类型检查** | 只有 `validate-svelte.mjs` 编译检查 | 加 `eslint` + `tsc --checkJs`（渐进式） |
| **没有覆盖率统计** | 352 个测试但不知道覆盖了什么 | `node --test --experimental-test-coverage` |

### P1 · 影响可用性

| 项 | 现状 | 建议 |
| --- | --- | --- |
| **无请求级 trace id** | 出问题只能靠时间对日志 | 每个请求生成 `X-Request-Id`，日志带上 |
| **`/metrics` 只有 58 行** | 缺延迟直方图、池健康分布 | 加 `histogram_quantile` 用的 bucket |
| **日志无结构** | 纯文本，grep 靠正则 | 改 JSON lines，或至少带 level 字段 |
| **没有背压** | 上游慢时请求堆积 | 加并发上限 + 队列长度指标 |
| **`data/` 118MB** | 主要是 `data/aws/profile`（Firefox 缓存 + widevinecdm） | 注册完自动清 profile |
| **导出文件只增不减** | autopilot 已清 14 天前的，但没上限 | 加总量上限（比如 500MB） |

### P2 · 工程体验

| 项 | 现状 | 建议 |
| --- | --- | --- |
| **`src/` 26k 行** | 最大的 5 个文件占 8k 行 | 逐步拆，先拆 `server.mjs` |
| **CRLF/LF 混乱** | 每次 add 都刷一屏 warning | 加 `.gitattributes`：`* text=auto eol=lf` |
| **`vendor/open-webui` 是 git submodule 吗** | 不是，是 gitignore 的实体目录 | 用 `patches/files` 单向同步，容易漂 | 加个 `npm run verify:vendor` 检查两边是否一致 |
| **CI 只有 3 个 job** | node / python / svelte | 加 Windows runner（当前只在 Linux 验证过） |
| **没有 CHANGELOG** | 提交信息是中文长句 | 加 `CHANGELOG.md`，按线记变更 |

---

## 三、怎么复现这些数字

```bash
npm run bench:pool                                    # 号池写盘 + flush + 网关端点
npm run test:pool                                     # 13 条写盘/并发回归
node --test tests/*.test.mjs                          # 352 条全量
```

`bench-pool.mjs` 只读本地临时目录，不碰 `data/`。


---

# 第五轮：可观测性 + 一致性

上一轮做的是"省资源"，这一轮做的是"出事能查"。

## 1. 请求级 trace id

以前出问题只能靠时间对日志 —— 一次请求横跨网关、注册 worker、上游，
三方日志里没有共同标识，根本对不上。

现在每个请求都有 `X-Request-Id`：

```
$ curl -D - -H "X-Request-Id: my-trace-abc123" .../api/admin/lines
X-Request-Id: my-trace-abc123          # 客户端给了就复用

$ curl -D - .../api/admin/lines
X-Request-Id: b1d5826c-c74b-44         # 没给就生成
```

客户端传入的 id 会先校验（`[A-Za-z0-9._-]{6,64}`），不合规的一律重新生成 ——
否则别人塞个带换行的 id 就能污染日志。

日志里带上了：

```
[error] [b1d5826c-c74b-44] GET /agnes/v1/models failed: ...
[debug] [b1d5826c-c74b-44] GET /agnes/v1/models 503 4ms
```

## 2. 延迟直方图

`/metrics` 以前只有 gauge 和 counter —— 只知道"慢"，不知道慢在 p50 还是 p99。

现在有 `dcg_request_duration_seconds` 和 `dcg_line_duration_seconds`，
bucket 覆盖 5ms ~ 60s，13 档。

**不统计管理面**：`/api/admin/*`、`/metrics`、`/healthz`、`/readyz` 都是轮询，
混进直方图会把 p99 拉得毫无意义。

实测（打 5 次 `/agnes/v1/models`）：

```
dcg_request_duration_seconds_bucket{le="250"} 4
dcg_request_duration_seconds_bucket{le="+Inf"} 5
dcg_request_duration_seconds_sum{} 2.091
dcg_request_duration_seconds_count{} 5
```

### 踩过的坑：bucket 必须累积

Prometheus histogram 的 `le="10"` 含义是**所有 ≤10ms 的计数**，不是 10ms 那一档。

```js
// 错的
cumulative = histogram.counts[index];

// 对的
cumulative += histogram.counts[index];
```

写错不会报错，只是 `histogram_quantile()` 算出来全错。
`tests/metrics-histogram.test.mjs` 专门盯这个。

## 3. 背压

以前对并发完全没限制。上游一慢（429 / 卡住），请求就在内存里堆着，
每个都握着 socket + 号池账号 + payload buffer。堆到几百个，进程 RSS 起飞，
最后 OOM 全线挂 —— 连带管理面也打不开。

现在两层限流：

| 层 | 默认 | 配置 |
| --- | --- | --- |
| 全局并发 | 64 | `maxConcurrent` |
| 单条线并发 | 16 | `maxConcurrentPerLine` |

单线独立上限的意义：**一条线卡住不该拖死别的线**。

超限立刻 `429` + `Retry-After: 2`，**不排队** —— 排队只会让每个请求都超时，
还占着内存。

### 释放挂事件，不包 try/finally

```js
res.once("close", release);
res.once("finish", release);
```

relay 分支里有十几个 `return`，包 `try/finally` 漏一个就永久占着并发位，
最后全线 429、重启才能恢复。`release` 本身是幂等的（close 和 finish 都会触发）。

实测：

```
dcg_inflight 0
dcg_inflight_peak 1
dcg_inflight_rejections_total 0
dcg_line_inflight{line="agnes"} 0
```

`peak 1` 说明真占到了位；当前归零说明释放路径正确。

## 4. 结构化日志

```
DEEPAI_LOG_FORMAT=json   # 输出 JSON lines
```

```json
{"ts":"2026-12-02T11:23:31.900Z","level":"debug","requestId":"trace-json-003","msg":"GET /agnes/v1/models 503 4ms"}
```

消息里的 `[requestId] ` 前缀会被拆成独立字段，省得每条日志都靠正则。

三个防坑点（都有测试）：

- 换行必须转义 —— 否则一条日志被切成两条，解析器全乱
- 外部字符串不能覆盖真实 `level` —— `log("info", '{"level":"error"}')` 输出仍是 info
- 未知 level 按 `warn` 处理 —— 写错成 `log("eror", ...)` 也能看见，不静默吞掉

默认仍是纯文本（本地开发时 JSON 反而难扫）。

## 5. vendor 一致性检查

`patches/files` 是权威副本，`vendor/open-webui` 是实际构建用的。
两者靠 `Copy-Item` 单向同步，很容易漂 —— 改了 patches 忘了同步，
构建出来的还是旧代码。

```bash
npm run verify:vendor          # 检查，漂了退出码 1
node scripts/verify-vendor.mjs --fix   # 用 patches 覆盖 vendor
```

实测故意改一个字节：

```
patches/files → vendor 有 1 个文件对不上：
  内容不同 1 个：
    src\lib\apis\deepai\index.ts

修法：node scripts/verify-vendor.mjs --fix
```

`--fix` 之后回到 `一致（18 个文件）✓`。

## 6. CI 补 3 个 job

| job | 为什么需要 |
| --- | --- |
| `windows-smoke` | 整个项目在 Windows 上跑，CI 只在 Linux 验证过。路径分隔符、CRLF、文件锁从来没被自动化盯过 |
| `vendor` | 漂移检查（`vendor/` 在 CI 里不存在时自动跳过） |
| `observability` | 日志格式 / 直方图 / 背压 —— 这三块坏了不会报错，只会静默失真 |

## 现在的测试规模

| 套件 | 条数 |
| --- | --- |
| `node --test tests/*.test.mjs` | **392** |
| `pytest tools/mailhub` | 29 |
| `validate-svelte.mjs` | 12 文件 |

本轮新增 29 条：

| 文件 | 条数 | 盯什么 |
| --- | --- | --- |
| `tests/backpressure.test.mjs` | 8 | 限流生效、释放幂等、单线独立上限、重复 release 不压成负数 |
| `tests/log-format.test.mjs` | 11 | JSON 一条一行、字段可解析、换行转义、level 不被外部覆盖 |
| `tests/metrics-histogram.test.mjs` | 5 | bucket 累积、+Inf 等于总数、overflow 不进具名桶 |
| `tests/profile-cleanup.test.mjs` | 5 | （上一轮）只清缓存，cookie 不动 |

## 还剩什么

| 项 | 状态 |
| --- | --- |
| `server.mjs` 4723 行 / 116 路由 | 未拆。收益是维护性，风险是回归面大，建议单独一轮做 |
| 95 个空 `catch {}` | 未逐个审。已确认写盘路径的都改成 log 了 |
| ESLint / `tsc --checkJs` | 未加 |
| 覆盖率统计 | 未加（`node --test --experimental-test-coverage` 可直接用） |
| `CHANGELOG.md` | 未建 |


---

# 第六轮：拆单文件的第一刀 + 修掉两个真 bug

## 1. 抽出 `src/concurrency.mjs` 和 `src/metrics.mjs`

这两个之前是 server.mjs 里的内联实现，**测试是复制一份逻辑来测的**——测的是副本，
真代码改坏了测试还是绿的。

现在测试直接 `import` 真模块：

```js
import { createLimiter } from "../src/concurrency.mjs";
import { makeHistogram, observe, renderHistogram } from "../src/metrics.mjs";
```

顺带把 `escapeLabel`（Prometheus label 转义）也收进去，加了 4 条断言：
引号转义、反斜杠转义、带引号的 label 不破坏格式、13 档 bucket 覆盖 5ms~60s。

## 2. 抽出 `src/routes/jevai.mjs`（第一组路由）

拆 4700 行单文件的第一次尝试，用来验证模式：

```js
export function createJevaiRoutes(ctx) {
  // 依赖全部从 ctx 注入，模块本身不 import 任何业务模块
  return async function handleJevai(req, res, path) {
    /* ... */
    return undefined;   // 没命中 → 主链继续
  };
}
```

server.mjs 里只剩：

```js
if (await handleJevaiRoutes(req, res, path, params)) return;
```

**关键设计**：`sendJson` / `fail` 在模块内被影子化——原版没有返回值，
判断不了「有没有命中」。影子版本发完返回 `true`，控制流就自然了。

效果：

| 文件 | 之前 | 之后 |
| --- | --- | --- |
| `src/server.mjs` | 4746 行 | 4618 行 |
| `src/routes/jevai.mjs` | — | 272 行 |

## 3. 拆分时发现的两个真 bug

### bug 1：`params` 作用域错位

`route(req, res)` 里根本没有 `params`，只有 `handleAdmin(req, res, path)` 有。
所以所有走 `params.get(...)` 的**反代面**查询参数都是坏的。

原来一直没暴露，因为没人用那些参数；这次抽 jevai 反代时才撞出来：

```
$ curl .../jevai/v1/models
{"error":{"message":"params is not defined","type":"server_error"}}   ← 500
```

修法：route 作用域传 `url.searchParams`。修完：

```
$ curl .../jevai/v1/models
{"error":{"message":"号池里没有可用账号：先注册一批，或清掉冷却。","code":"no_account"}}   ← 正确

$ curl .../jevai/nope
404   ← 正确（之前 500）
```

### bug 2：锁忙时静默丢弃写入（真丢数据）

`allmodels-pool.save()` / `provider-pool.save()` 拿不到文件锁时：

```js
if (!locked.ok && locked.reason === "error") throw locked.error;
// 没写任何东西，也没报错 —— 这次变更就这么没了
```

而且锁超时是默认 5 秒。两台进程并发写 + 慢盘，5 秒不够，写就直接丢。

这就是 `tests/allmodels-concurrency.test.mjs` 偶发失败的原因
（全量跑 400 个测试时机器被占满，两个子进程抢锁超时）。

修法三件：

1. 锁超时 5s → **15s**（`POOL_LOCK_TIMEOUT_MS`，四个池统一）
2. 锁忙改为**抛错**，不再静默丢
3. `store.mjs` 原本就正确（保留脏标记下轮重试），保持不变

修完连跑 5 次 `allmodels-concurrency`：`pass=14 fail=0` ×5。

## 4. 顺手修掉的测试脆性

`tests/allmodels-mcp.test.mjs` 的 60s 超时在全量跑时会挂——它 spawn 一个 MCP 子进程，
400 个测试抢 CPU 时排不上队。放宽到 180s。真挂了还是会被抓到。

## 5. 验证

| 项 | 结果 |
| --- | --- |
| `node --test tests/*.test.mjs` | **401 / 401** |
| `verify:vendor` | 18 文件一致 |
| `validate-svelte` | 12/12 |
| `/api/admin/lines`、`/jevai/status`、`/domains`、`/metrics` | 200 ×4 |
| `/jevai/nope` | 404（修完从 500） |
| 网关 / WebUI | 200 / 200 |

## 6. 拆分还剩什么

`server.mjs` 4618 行，最大的块还是管理面：

| 区块 | 行数 | 建议 |
| --- | --- | --- |
| `/api/admin/lines` 总览 | ~200 | 单独一组 |
| `/api/admin/jevai/connect` | ~200（大部分是 OAuth） | 并入 `routes/jevai.mjs` |
| `/cleverai/v1/messages` | ~295 | 反代面，独立模块 |
| `/v1/embeddings` | ~293 | deepai 线主体，最难拆 |
| `/quickwork/v1/*` | ~139 | 独立 |

拆分模式已经验证过，后面每组都是同一个套路：
`create<Group>Routes(ctx)` → 返回 `true | undefined` → 主链一行委派。


---

# 第七轮：再拆两组路由

## 拆出来的

| 模块 | 行数 | 内容 |
| --- | --- | --- |
| `src/routes/cleverai.mjs` | 211 | `/cleverai/v1/*` 全部（OpenAI 兼容 + Anthropic 兼容） |
| `src/routes/quickwork.mjs` | 172 | quickwork 管理面 5 个 + 反代面 |

`server.mjs`：4746 → **4364 行**（累计 -382）

## 路由清单守卫

拆模块最容易犯两种错：**搬丢了**、**搬重了**（同一 path 注册两次，后面那个永远不生效）。

新增 `tests/route-registry.test.mjs`（5 条）：

- 路由总数不低于 120 的基线
- 没有重复注册（key 是 `kind:method:path` —— 同一 path 分 GET/POST 是正常的）
- 已抽出的组确实在模块里
- 搬走的路由不再留在 server.mjs
- 每个 `src/routes/*.mjs` 都能 import，且导出了 `create*` 工厂函数

还写了个一次性对账脚本，拆完对比前后路由集合：

```
原路由 120 个，现在 server 100 + 模块 20
丢失的路由: 无 ✓
新增的路由: 无
```

## 这一轮撞出的 bug

### `resolve` 不存在 → 网关启动即崩

quickwork 的导出路由用了 `resolve(config.dataDir, "exports", ...)`，但 server.mjs
从来没 import 过 `resolve`（`node:path` 只导了 `dirname` / `join`）。

拆模块后第一次启动就崩：

```
ReferenceError: resolve is not defined
    at createGateway (server.mjs:4063)
```

改成 `join` —— 对 `dataDir` 这种已经是绝对路径的场景，行为一致。
顺带说明这条路由之前**从来没跑通过**。

### `url` 不在作用域

quickwork 反代面要 `authorizeApi(req, url)`，但模块签名只有 `(req, res, path, params)`。

修法不是再加一个参数，而是让模块自己算：

```js
return async function handleQuickwork(req, res, path) {
  const url = new URL(req.url ?? "/", `http://${req.headers.host ?? "127.0.0.1"}`);
  const params = url.searchParams;
```

这样两个调用点（`handleAdmin` 和 `route`）都只传 `(req, res, path)`，
不用管各自作用域里有没有 `url` / `params`。

### `QUICKWORK_LINE` 没注入

模块里引用了 server.mjs 的模块级常量，但 ctx 里没传。补上。

## 一个规律

三次拆分（jevai / cleverai / quickwork），**每组都撞出一个之前没暴露的 bug**：

| 组 | bug |
| --- | --- |
| jevai | `params` 作用域错位 → 反代面查询参数全坏 |
| cleverai | （这组干净，因为本来就是完整函数） |
| quickwork | `resolve` 未导入 → 路由必然崩；`url` 不在作用域；`QUICKWORK_LINE` 未注入 |

共同点：**这些路由从来没被真正调用过**。抽模块像做了一次强制代码审查。

## 验证

| 项 | 结果 |
| --- | --- |
| `node --test tests/*.test.mjs` | **406 / 406** |
| 路由对账 | 120 → 120，无丢失无重复 |
| `/healthz`、`/api/admin/lines`、`/jevai/status`、`/quickwork/status`、`/domains`、`/cleverai/v1/models`、`/metrics` | 200 ×7 |
| `/quickwork/v1/models`（无 Key） | 401（正确） |
| `/cleverai/v1/chat/completions`（无号） | `no_account`（正确） |

## 下一批

| 区块 | 行数 | 难点 |
| --- | --- | --- |
| `/api/admin/lines` 总览 | ~200 | 依赖 readinessFor / describeLine，得先抽这两个 |
| `/api/admin/jevai/connect` | ~200 | 大半是 OAuth 流程 |
| `/api/admin/poe/*` | ~179 | 8 个路由 |
| `/api/admin/proxies/*` | ~171 | 6 个路由 |
| `/v1/embeddings` | ~293 | deepai 主体，最难 |


---

# 第八轮：poe + proxies

## 拆出来的

| 模块 | 行数 | 内容 |
| --- | --- | --- |
| `src/routes/poe.mjs` | 131 | `/api/poe/*` 8 个路由（账号池 + 注册 + 日志） |
| `src/routes/proxies.mjs` | 217 | `/api/admin/proxies/*` 6 个路由 + 订阅 DELETE |

`server.mjs`：4364 → **4135 行**（本轮 -229，累计 4746 → 4135）

## 撞出的 bug

### `params` 又一次不在作用域

和 quickwork 一模一样：`params` 只存在于 `handleAdmin`，`createGateway` 作用域没有。
塞进 ctx 就变成 `ReferenceError: params is not defined`，**网关启动直接崩**。

修法复用上一轮的经验：模块自己算。

```js
return async function handleProxies(req, res, path) {
  const params = new URL(req.url ?? "/", `http://${req.headers.host ?? "127.0.0.1"}`).searchParams;
```

> 教训：`params` / `url` 这类「只在某个 handler 作用域里存在」的变量，
> 一律不要走 ctx 注入。让模块自己从 `req` 算，两个调用点都干净。

### 三个常量漏注入

`DEFAULT_PROXY_FORMAT`、`PROXY_FORMATS`、`publicBase` 都在 server.mjs 顶层，
但 ctx 里没传：

```
/api/admin/proxies/formats  → 500 DEFAULT_PROXY_FORMAT is not defined
/api/admin/proxies/shares   → 500 publicBase is not defined
```

补上后 200。

## 验证

| 端点 | 结果 |
| --- | --- |
| `/api/admin/proxies` | 200 |
| `/api/admin/proxies/formats` | 200 |
| `/api/admin/proxies/shares` | 200 |
| `POST /api/admin/proxies/share` | 201 |
| `POST /api/admin/proxies/apply` | 200 |
| `/api/poe/health`、`/accounts`、`/register`、`/register/log` | 200 ×4 |
| `/api/poe/register/log?download=1` | 200 |
| `node --test tests/*.test.mjs` | **406 / 406** |
| 路由对账 | 无丢失 |

## 现在的模块分布

| 文件 | 行数 |
| --- | --- |
| `src/server.mjs` | 4135 |
| `src/routes/jevai.mjs` | 272 |
| `src/routes/proxies.mjs` | 217 |
| `src/routes/cleverai.mjs` | 211 |
| `src/routes/quickwork.mjs` | 172 |
| `src/routes/poe.mjs` | 131 |

## 还剩下

| 区块 | 行数 | 备注 |
| --- | --- | --- |
| `/api/admin/lines` 总览 | ~200 | 要先抽 `readinessFor` / `describeLine` |
| `/v1/embeddings` | ~293 | deepai 主体，最难 |
| `/api/admin/jevai/connect` | ~200 | 大半 OAuth |
| `/api/admin/register` + `/keys` | ~150 | 核心管理面，动之前多测 |

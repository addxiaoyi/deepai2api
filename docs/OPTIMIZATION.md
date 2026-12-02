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

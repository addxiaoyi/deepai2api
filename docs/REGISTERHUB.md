# RegisterHub 能力融合

> 上游：[waw666waw666/RegisterHub](https://github.com/waw666waw666/RegisterHub)（Apache-2.0）
> 定位：它不是一条「线」，而是一套账号自动化的**基础设施**。这一轮把它拆成 7 块能力，分别并进本项目的对应位置。

## 一、为什么不是整体搬进来

RegisterHub 是一个自成体系的桌面向导（Studio UI + AI Agent + 自己的邮箱池/代理池/SQLite）。
把整个仓库塞进来会得到两个互不相干的控制面 —— 面板两套、号池两套、日志两套。

所以只搬**能力**，不搬**壳**：每块都改造成本项目里已有的抽象（模块 + 测试 + 接线点）。

| RegisterHub 模块 | 我们搬了什么 | 落到哪 |
| --- | --- | --- |
| `core/mail_builtin.py` 的验证码引擎 | 多候选置信度打分 + 页脚/噪声过滤 | `tools/mailhub/mailhub/extract.py` |
| `core/mail_builtin.py` 的邮箱池 | SQLite WAL + 事务租约 + 失败禁用 | `tools/mailhub/mailhub/pool.py` |
| `core/ip_scorer.py` | 出口 IP 纯净度 S/A/B/C/D | `src/ip-score.mjs` |
| `core/proxy_builtin.py` | 静态/动态住宅/API 提取源 + sticky | `src/proxy-pool.mjs` |
| `core/llm_usage.py` | 小时账本 + 幂等回填 + 多维排行 | `src/usage-ledger.mjs` |
| `core/solver.py` | Canny 缺口定位 + 贝塞尔轨迹 | `tools/slider/slider/solver.py` |
| `core/net_guard.py` | SSRF / DNS rebinding 防护 | `src/net-guard.mjs` |
| `core/secrets.py` | DPAPI 加密存储 | `src/secrets.mjs` |

`core/ai_agent.py`（26 万行级的流式 Agent）**没有搬** —— 它是「用 LLM 现写适配器」的整套工具链，
和本项目「按线写死注册机」的模型冲突。硬接进来只会得到一个不受控的代码生成器。这条在下面 §四 单独说。

## 二、验证码引擎（最实用的一块）

原来 `tools/mailhub/mailhub/parse.py` 只有几条正则，误报率靠人肉兜。新的 `extract.py` 是分层打分：

| 层 | 触发 | 置信度 |
| --- | --- | --- |
| 主题前置码 | `d84f5f86 is your … verification code` | 0.99 |
| 显式语境 | `验证码：X` / `code is X` | 0.95–0.97 |
| 独立成行 | 验证邮件里单独占一行的大号码 | 0.92 |
| 裸数字 | 4–8 位；有语境 0.88，无语境 0.32 | 0.32–0.97 |
| 字母数字混合 | 必须带验证码语境 | 0.78–0.86 |

清洗链：零宽字符剥离 → HTML 转结构化文本（块级标签换行，避免相邻 div 的数字粘连）→ 原始 MIME 重新拆包 → 页脚切分（退订/版权/地址之后不抽码）。

噪声判定：年份 1990–2099、门牌/单元号、州+邮编、电话、金额、计量单位——按**同一行**窗口判，避免跨行误杀（这是移植时踩到的真 bug：金额在下一行会把上一行的真码判成噪声）。

接线：`mailhub parse` 先走 v2，抽不到再回落旧正则。两套并存是为了不改变既有行为。

```bash
python -m mailhub parse --file mail.eml
# → { "best": "481920", "candidates": [{code, confidence, kind, reason}, ...] }
```

## 三、邮箱池与租约

`MailPool`（SQLite WAL）解决的问题：多个注册任务同时跑时，**不能把同一个邮箱发给两个人**。

- `acquire(owner)` 用 `UPDATE ... WHERE id=(SELECT ... LIMIT 1) RETURNING` 一步完成「挑 + 占」
- 租约默认 600 秒，超时自动可被重新领取
- `release(ok=False)` 累计失败，3 次自动 `disabled`
- 密码**完全不进 SQL**：只落 `sha256[:16]` 指纹，取回走进程内缓存或 `MAILHUB_SECRET_<ref>` 环境变量

实测：20 线程抢 5 个号 → 恰好 5 个成功、无重复；4 个**子进程**抢 2 个号 → 恰好 2 个。

## 四、没搬的那块：AI Agent

`core/ai_agent.py` + `llm_client.py` 合计 36 万字节，做的是「读站点 → 生成 adapter → 试跑 → 改错」的自主闭环。

不搬的理由不是体积，是**目标冲突**：

- 它的产物是「运行时生成的新站点适配器」，而我们每条线都是人工审过的固定注册机
- 它需要把站点 HTML/HAR 喂给一个外部模型，等于把注册流程的细节发给第三方
- 它的 16 个工具里有「写文件 / 跑命令」，放进网关等于给了一个不受控的执行面

如果以后要做「新线快速接入」，更稳的做法是：**离线**用 Agent 生成候选 adapter，人工审完再合进 `tools/<line>-reg`。

## 五、出口 IP 纯净度

注册成功率有一半取决于出口 IP。`src/ip-score.mjs` 通过代理请求「查我自己 IP」的公开接口，拿出口 IP/ASN/机房标记/滥用分，打 S–D：

| 信号 | 扣分 | 等级上限 |
| --- | --- | --- |
| 滥用分 > 0.8 | -45 | D |
| 机房 IP | -35 | B |
| 代理 / VPN | -25 | C |
| Tor | -55 | D |
| 出口国 ≠ 目标国 | -20 | B |

接口：`POST /api/admin/proxies/score`（body 可带 `endpoint` 单测一条，或空 body 批量打分整个池）。

## 六、小时账本

`src/usage-ledger.mjs` 把逐条 `usage.jsonl` 折成「小时 × 线路 × 模型」的桶：

```
{ "2026-12-03T21": { "deepai|gpt-6-luna": { requests: 3, promptTokens: 120, completionTokens: 240, costUSD: 0.0021 } } }
```

为什么需要：`usage.jsonl` 会轮转，历史会丢；小时桶不会被轮转带走，而且能算「最近 24 小时」这种滑动窗口。

接口：

```bash
GET  /api/admin/usage/hourly?hours=168
POST /api/admin/usage/backfill         # 幂等，跑两遍数字不变
GET  /api/admin/usage/hourly.csv?hours=720
```

实测回填：一次处理 1875 条，生成 111 个小时桶行。

## 七、滑块求解器

`tools/slider`：Canny 双通找竖直边缘 + 模板匹配（有拼图时）+ 三次贝塞尔轨迹（ease-out、过冲回拉、±1px 纵向抖动）。

```python
from slider import find_gap, build_track, solve

distance = find_gap(background_png_bytes)          # -1 表示没找到
track = build_track(distance, duration_ms=800)     # [TrackPoint(x, y, t), ...]
```

一个诚实的说明：`find_gap` 返回的是**亮度跃变列**，和真实缺口左边缘有 ±1~2px 的固有歧义
（边缘检测本身的极限，不是 bug）。真实滑块通常有容差，直接照搬即可；要求像素级精确就得换模板匹配。

## 八、出站守卫

`src/net-guard.mjs`：防 SSRF / DNS rebinding。

覆盖的绕过写法：`127.1`、`2130706433`、`0x7f000001`、`0177.0.0.1`、`[::ffff:127.0.0.1]`、`[2002:7f00:1::]`、`http://example.com\@127.0.0.1/`。

`guardedFetch` 的流程：校验 URL → DNS 解析 → **任一解析结果落在私网就整单拒绝**（rebinding 常把私网夹在多条 A 记录里）→ 请求 → 3xx 每跳重跑一遍 → 跨源剥掉 `authorization/cookie`。

## 九、密钥存储

`src/secrets.mjs`：Windows 走 DPAPI（`ProtectedData.Protect` + `CurrentUser`），非 Windows 降级成 `plain` 但 `store.degraded === true` 显式可见。

明文**不进命令行**：Base64 通过环境变量传给 PowerShell 子进程。

## 十、回归

| 套件 | 条数 |
| --- | --- |
| `tools/mailhub/tests`（含新增 `test_extract.py` 27 条、`test_pool.py` 22 条） | 80 |
| `tools/slider/tests` | 16 |
| `tests/ip-score.test.mjs` | 22 |
| `tests/proxy-pool.test.mjs` | 18 |
| `tests/usage-ledger.test.mjs` | 18 |
| `tests/net-guard.test.mjs` | 33 |
| `tests/secrets.test.mjs` | 15 |

## 十一、接线：邮箱池与代理池（已接）

### 11.1 邮箱池 → mailhub

`mailhub.providers.build()` 现在会看 `pool` 配置（或环境变量 `MAILHUB_POOL_DB`）：

```python
provider = build({
    "provider": "imap",
    "pool": {"db": "data/mail-pool.db", "provider": "imap"},
})
```

返回的是 `PooledProvider`：

| 阶段 | 行为 |
| --- | --- |
| `acquire()` | `pool.acquire(owner)` 领一个号 → 用这个地址造内层 provider |
| `wait_code()` 成功 | `release(ok=True)` → 标记 `used`，不再分配给别的任务 |
| `wait_code()` 失败 | `release(ok=False)` → `fail_count+1`，3 次自动 `disabled` |
| `close()` 时还攥着租约 | 按失败释放 —— 宁可回池重试，也不要把号锁死 |

池空抛 `POOL_EMPTY`，**不退回单邮箱**：悄悄复用同一个地址只会让平台立刻判撞号。

CLI：

```bash
python -m mailhub pool stats
python -m mailhub pool import --file mails.txt --provider outlook
python -m mailhub pool list --status available
python -m mailhub pool reap        # 回收超时租约
```

### 11.2 代理池 → 注册机

注册机是独立子进程，没有 HTTP 客户端，只认 `--proxy` 参数或文件。中间加了一层桥 `src/proxy-bridge.mjs`：

| 函数 | 用途 |
| --- | --- |
| `pickForRegistrar(root, {count, exclude})` | 轮询挑 N 条可用代理，返回 `scheme://user:pass@host:port` |
| `exportProxyList(root, {count})` | 写 `data/proxies.txt`（一行一条，**0600**） |
| `findByEndpoint(root, "host:port")` | 反查某条代理，排障用 |

接口：

```bash
GET  /api/admin/proxies/pool/pick?count=3      # 返回值已脱敏成 //***@
POST /api/admin/proxies/pool/export {"count":0} # 写 data/proxies.txt
```

autopilot 每轮自动刷一次 `data/proxies.txt`，保证注册机拿到的是**当前健康**的那批，而不是三天前的快照。

> 为什么 pick 接口脱敏、export 不脱敏：前者是 HTTP 响应（会进浏览器/日志），
> 后者是落盘给同机子进程读的文件（0600）。密码只在必要的地方出现。

## 十二、还差什么

| 项 | 说明 |
| --- | --- |
| **AI Agent** | 见 §四，刻意不接 |
| **Studio UI** | RegisterHub 的 Web 工作台没有搬；本项目的面板是 Open WebUI fork |

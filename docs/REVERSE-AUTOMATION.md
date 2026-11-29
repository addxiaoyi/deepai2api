# 自动化逆向升级（20 条线全覆盖）

目标：**上游改版不用改代码**。分三层，各管一段：

```
抓     rev-watch（反代线，6h 定时）   rev-scan（注册机，全量）
        ↓ 抓页面 + chunk，抽信号
抽     src/introspect.mjs：apis / sitekeys / headers / versions / hosts / selectors / fields
       + apikeys（Firebase AIza…）/ gqlops（operation 名）/ gqlhashes（持久化查询哈希）
        ↓ 与上次快照 diff（带可信度守卫，防抓取抖动误报）
判     planActions + planRegistrarActions
        新增 → 自动写 overlay（加法）
        消失 → 只报警（人工看 drift）
用     worker 读 overlay：revcache.adapters（端点）/ revcache.selectors（DOM 锚点）
         ↓ 实测反馈：200/401/404 回写 healthy
看     rev-upgrade：哪条线该升级了、worker 有没有接
```

## 一、四个脚本/模块

| 组件 | 角色 | 频率 |
| --- | --- | --- |
| `scripts/rev-watch.mjs` | 反代线抓取 + 反代探针 | 6h（systemd timer） |
| `scripts/rev-scan.mjs` | 注册机全量扫描（20 条） | 每天 |
| `scripts/rev-upgrade.mjs` | 覆盖率看板（只读，秒级） | CI / 手动 |
| `src/introspect.mjs` | 抽信号 / diff / 动作规划 / 可信度守卫 | 库 |
| `tools/revcache` | worker 侧消费（`adapters` / `selectors`） | 库 |

## 二、20 条线的覆盖现状

`node scripts/rev-upgrade.mjs`：

```
合计 20 条　适用 17　不适用 3　达标 20　待首扫 0　契约破坏 0　未接 0　(100%)
```

| 状态 | 线 | 说明 |
| --- | --- | --- |
| ✅ 已接（15） | aws、apple、jevai、agnes、cerebras、opencode、requesty、unorouter、pollinations、giteeai、gabai、amd、proxyscrape… | worker 读 overlay 或经 linekit 集中生效 |
| — 不适用（3） | `providers`（多 provider 路由）、`quickwork`（本地会话）、`kilo`（匿名免费） | 没有可升级的信号 |

## 三、怎么给一个 worker 接上（两种，各一行）

### A. 协议线：吃"端点候选"

```python
# tools/jevai-reg/jevai_reg/protocol.py
from revcache.adapters import merge_key_candidates

KEY_CANDIDATES = merge_key_candidates("jevai", _KEY_CANDIDATES_BASE)
```

overlay 里新发现的 `/api/v2/api-keys` 会自动排到候选列表最前，旧候选保留。

### B. 浏览器线：吃"DOM 锚点"

```python
# tools/gabai-reg/gabai_reg/browser.py
EMAIL_SELECTORS = _overlay_chain(("email",), EMAIL_SELECTORS)
```

overlay 里出现 `[data-testid='email-input']` 时它排第一，`input[type='email']` 继续兜底。

### C. 路径变体：`merge_paths`（deepai / proxyscrape）

```python
# deepai/protocol.py
EXCHANGE_CANDIDATES = _exchange_candidates()   # overlay 命中 "exchange" 的路径排前

# proxyscrape/browser.py
SIGNUP_CANDIDATES = _signup_candidates()       # v2 → v3 换版本自动跟
```

### D. 密钥/模板契约：`firebase_keys` 与 `gql_diff`

```python
# cleverai/protocol.py —— Firebase key 轮换自动跟随
FIREBASE_KEYS = _firebase_keys()      # overlay 里的 AIza… 排前面

# poe/gql_templates.py —— GraphQL 契约自检
overlay_gql_diff()                    # {"missingUpstream": […], "unknownLocal": […]}
```

### E. linekit 线：集中生效（9 条一次）

`linekit/cli.py` 的 `main()` 里已经统一 `overlay.apply(site)`，
把 overlay 的"发 Key 端点"并进 `Site.key_candidates`，所以 agnes / cerebras /
opencode-zen / requesty / unorouter / pollinations / giteeai 等**无需单独改**。

## 三点五、两个实测教训（目标本身会骗你）

### 1. 抓错页面 = 抓不到关键信号

`cleverai` 原来指向 `https://cleverai.app/`（营销首页），扫出来只有
1 个 api / 2 个锚点，**Firebase key 一条都没有**。因为 key 在登录页引用的 chunk 里：

```
/            → 11 个脚本，无 AIza
/login       → 37 个脚本，第 N 个 chunk `6182-*.js` 里就是 AIzaSyAdbIs_1isa…
```

改到 `/login` 后：

```
counts: apis=26 sitekeys=1 headers=39 versions=4 hosts=35 selectors=28 fields=4 apikeys=1
```

**结论：target.home 要指到"真正干活的那一页"（登录/注册），不是首页。**

### 2. 被 CDN 拦的线要显式标记，不能假装"0 信号"

`poe.com` 对任何请求都返回 Cloudflare `Just a moment...`（Turnstile）：

```
status=403  title="Just a moment..."  "This website uses a security service to protect against malicious bots"
```

所以：

```js
poe: { requiresBrowser: true, blockedBy: "cloudflare", … }
```

扫描器会直接跳过并打印原因，看板显示 `⚠ 被拦`，而不是给你一个"看起来正常"的 ✓。
要真抓，需要**住宅 IP** 或已通过的 `cf_clearance` cookie。

### 3. 浏览器腿现在可用

Node 侧没装 playwright，所以 `rev-scan --browser` 走 Python 助手：

```bash
node scripts/rev-scan.mjs --line allmodels --browser --write
# 内部执行：python tools/revscan-browser/scan.py --url … --bundles 40 --max-bytes 400000
```

`--bundles N` 可调抓取 chunk 数（默认 40，登录页那种 37 个的才够）。

## 四、可信度守卫（防止误报）

一次网络抖动会让 bundle 全抓不到，diff 就会"上游删光了所有接口"。所以
`assessSnapshot` 会判：

| 情况 | 判定 |
| --- | --- |
| 本次 0 信号 | 不可信 |
| 抓取失败率 > 50% | 不可信 |
| 信号比上次跌 > 60% | 不可信 |

不可信 → **不覆盖好快照、不产生动作**，只在报告里标 ❔。

## 五、CI / 定时

```bash
npm run rev:upgrade            # 看板（秒级）
npm run rev:upgrade:strict     # 有缺口 exit 1（放进 CI）
npm run rev:scan:write         # 全量扫描并落盘
npm run rev:apply              # 反代线抓取 + overlay + 探针 + docs/DRIFT.md
```

systemd 定时（已提供）：`deploy/deepai-revwatch.service` + `.timer`（6h，含抖动与补跑）。

## 六、验证

```bash
node --test tests/introspect.test.mjs            # 14
node --test tests/introspect-registrar.test.mjs  # 9
python -m pytest tools/revcache/tests -q         # 19（含 adapters/selectors 11 项）
```

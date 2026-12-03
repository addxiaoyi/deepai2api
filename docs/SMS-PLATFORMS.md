# 接码平台清单：便宜的、能接 Google 的、怎么插进来

> 这一轮把「一家一家写 provider」改成「协议族 + 换 base」。
> 一大半便宜平台说的是同一套 `handler_api.php`，接一家等于接十家。

## 一、先说结论

| 平台 | 协议 | 探活结果 | 便宜程度 | 接进来了吗 |
| --- | --- | --- | --- | --- |
| **1024sms.com** | 自家 REST `/api/member/open/v1` | ✅ 401（假 key） | Apple/OpenAI **$0.02** 起 | ✅ 专属 client |
| **grizzlysms.com** | SMS-Activate `handler_api.php` | ✅ `NO_KEY` | 便宜，量足 | ✅ 兼容层 |
| **tiger-sms.com** | SMS-Activate 兼容 | ✅ 401 `BAD_KEY` | 便宜 | ✅ 兼容层 |
| **smshub.org** | SMS-Activate 兼容 | ⚠️ 403（Cloudflare，要带 UA） | 很便宜（转售） | ✅ 兼容层 |
| **sms-man.com** | 自家 JSON `/control/*` | ✅ `wrong_token` | 中等 | ✅ 余额已接 |
| **sms-activate.org** | SMS-Activate 原生 | ✅ 已用很久 | 偏贵但最稳 | ✅ 原有 |
| **5sim.net** | 自家 REST | ✅ 原有 | 中等 | ✅ 原有 |
| **smspool.net** | 自家 REST | ✅ 原有 | 中等 | ✅ 原有 |

「探活结果」是我用假 key 打真实端点拿到的响应 —— 能返回 `NO_KEY` / `BAD_KEY` /
`wrong_token` 就说明**路径和参数名是对的**，剩下只差真 key。

## 二、为什么要做「兼容层」

`handler_api.php` 这套协议长这样：

```
GET {base}/stubs/handler_api.php?api_key=…&action=getNumber&service=ot&country=0
    → ACCESS_NUMBER:order_id:number
GET …&action=getStatus&id=order_id
    → STATUS_WAIT_CODE | STATUS_OK:123456 | STATUS_CANCEL
GET …&action=setStatus&status=6&id=order_id      # 6=完成 8=退号
GET …&action=getBalance
    → ACCESS_BALANCE:12.34
```

grizzlysms、tiger-sms、smshub、以及一堆白牌转售站都用它。
所以只要写一个「base 可配置」的 provider，就等于同时接入了它们全部。

代码：`tools/smscompat/smscompat/provider.py`

```python
from smscompat import SmsActivateCompatProvider, PRESETS

p = SmsActivateCompatProvider("key", base=PRESETS["grizzlysms"], country="0")
number = p.acquire(service="apple")
code = p.wait_code(number)
p.release(number, ok=True)
```

### 服务 id 各家不一样

这是唯一需要按平台调的地方。`DEFAULT_SERVICES` 给了常见映射：

| 注册机的服务 | service id |
| --- | --- |
| `apple` / `icloud` | `ot` |
| `google` / `gmail` | `go` |
| `openai` | `oi` |
| `poe` | `poe` |
| `aws` | `am` |
| `amd` / `microsoft` | `ms` |

不对就在 `data/smscompat.json` 里覆盖：

```json
{ "services": { "apple": "apple", "google": "google" } }
```

## 三、谷歌接码怎么配

「谷歌邮箱接码」其实是两件事，分开处理：

### A. 注册 Google 账号时要手机验证 → 用接码平台

所有上面这些平台都有 Google 这个服务项。1024SMS 目录里是：

```json
{ "id": "google", "name": "Google / YouTube", "price": 0.04 }
```

配置方式就是选平台 + 填 key，服务名传 `google`：

```bash
python -m apple_reg register --sms-provider 1024sms --sms-key sk-...
# 或
python -m apple_reg register --sms-provider grizzlysms --sms-key ... --sms-base https://api.grizzlysms.com
```

### B. 已经有了 Gmail，要收验证码 → 用 mailhub 的 `gmail`

新加了 `gmail` provider（本质是 IMAP + 应用专用密码）：

```json
{
  "provider": "gmail",
  "user": "someone@gmail.com",
  "password": "应用专用密码"
}
```

固定 `imap.gmail.com:993`，不用填 host/port。

**必须用应用专用密码**，不是 Google 账号密码：

1. Google 账号 → 安全性 → 开启两步验证
2. 同一页 → 应用专用密码 → 生成 16 位
3. 把 16 位填进 `password`

普通密码 + 「允许不够安全的应用」这条路 Google 已经关掉了，别试。

## 四、价格参考（能查到的）

1024SMS 的公开目录（`/api/member/sms/catalogue`，307 个服务）：

| 服务 | 起价 |
| --- | --- |
| OpenAI / ChatGPT | $0.02 |
| Apple | $0.02 |
| X / Twitter | $0.02 |
| Instagram / Facebook | $0.02 |
| Google / YouTube | $0.04 |
| eBay | $0.04 |
| Claude / Anthropic | $0.08 |
| 1688 | $0.08 |
| Cursor | $0.14 |
| Telegram | $0.15 |
| WhatsApp | $0.12 |

其他平台的价格页是 JS 渲染的，抓不到稳定数字；用它们的 `/stubs/handler_api.php?action=getPrices`
或网站实时页看。**接码价格波动很大，一律以下单时为准。**

## 五、怎么选

| 场景 | 建议 |
| --- | --- |
| 量大、要便宜 | **smshub / grizzlysms**（兼容层，同一套代码） |
| 要中文界面 + 支付宝 | **1024sms** |
| 要最稳（贵一点） | **sms-activate.org** |
| 只偶尔用一次 | 随便哪家买最小额度 |

建议配两个：一个便宜的做主力，一个稳的做备用。现在 `data/smshub.json` 只能填一个 provider ——
**这是下一步要改的**（见下）。

## 六、一个必须说清的限制

接码只能解决「手机号」这一项。Google 账号注册还看：

- **IP 信誉**（机房 IP 基本必挂）
- **浏览器指纹**（同一台机器注册多个号会被关联）
- **注册频率**（同 IP 短时间多个号直接风控）

所以「有接码平台」≠「能批量注册 Gmail」。真要批量，得配住宅代理 + 指纹浏览器，
而且成功率也不会高。这一点在 `docs/LINE-DOCS.md` 的邮箱矩阵里已经写过。

## 七、回归

| 套件 | 条数 | 覆盖 |
| --- | --- | --- |
| `tools/smscompat/tests/test_offline.py` | 17 | 余额、拿号、状态码、退号 6/8、超时、服务映射覆盖 |
| `tools/mailhub/tests` | 31（+2） | gmail 预设 host/port/domain、address 别名 |
| `tests/smshub.test.mjs` | 5 | provider 列表含兼容层与 sms-man |

```bash
npm run test:smscompat
```

## 八、多通道并存（主力 + 备用）

原来 `smshub.json` 只能填一个 provider —— 那家挂了，整条注册链就停。现在支持有序链：

```json
{
  "providers": [
    { "provider": "sms-activate-compat", "api_key": "k1", "base": "https://api.grizzlysms.com", "country": "0" },
    { "provider": "1024sms", "api_key": "k2", "country": "usa" },
    { "provider": "5sim", "api_key": "k3", "operator": "any" }
  ]
}
```

顺序就是优先级。旧的单条格式仍然能读（`{ provider, api_key, ... }`），两种混写也行。

### 换平台发生在哪一步

**只在拿号（acquire）阶段换**。号码一旦拿到，验证码就在那家平台上，不能中途搬家。

```
acquire():
  按顺序试 →
    1024sms 失败（NO_NUMBERS） → 自动换 grizzlysms
      grizzlysms 失败（NO_KEY） → 自动换 5sim
        5sim 成功 → 记住它，下次先用
  全失败 → 抛 ChainError，把每家的原因都带上
```

### 三个行为

| 行为 | 为什么 |
| --- | --- |
| **sticky** | 成功过的那家优先。否则每个号都从链头重试，白白多打几次失败的接口 |
| **冷却** | 连续失败 2 次 → 冷却 120 秒，期间排到最后。避免一直撞已经挂掉的平台 |
| **冷却中的排最后而不是剔除** | 全都冷却时还得有人干活，不能直接没得用 |

### 接口

```bash
GET /api/admin/smshub/chain          # 当前链 + 可选的平台目录
PUT /api/admin/smshub/chain          # 整条覆盖
```

```json
{
  "configured": true,
  "chainLength": 3,
  "usableCount": 2,
  "providers": [
    { "index": 0, "provider": "sms-activate-compat", "ready": true, "base": "https://api.grizzlysms.com" },
    { "index": 1, "provider": "1024sms", "ready": true }
  ],
  "catalog": [
    { "id": "1024sms", "label": "1024sms.com（短效接码）", "fields": ["api_key", "country", "service"] },
    { "id": "sms-activate-compat", "label": "…", "presets": { "grizzlysms": "https://api.grizzlysms.com" } }
  ]
}
```

`catalog` 里的 `presets` 是给面板下拉用的 —— 选 grizzlysms 就自动填 base，不用手打。

### 环境变量

`applySmsEnv` 会把链序列化成 `APPLE_SMS_CHAIN` / `POE_SMS_CHAIN` / `AWS_SMS_CHAIN`（JSON 数组）。
单通道时不发这个变量（走原来的 `*_SMS_PROVIDER` + `*_SMS_API_KEY`，保持兼容）。

注册机侧 `build_provider(..., chain=[...])` 会造一个 `ProviderChain`，
`acquire / wait_code / release` 都按 handle 路由回原来那家。

## 九、按「每次成功成本」选线路

### 为什么不能只看库存

同一个服务在不同线路上差别很大。真实数据（1024SMS apple/usa，2026-12 抓的）：

| 线路 | 库存 | 成功率 | 单价 | **每次成功成本** |
| --- | --- | --- | --- | --- |
| virtual8 | 34,948 | 47.6% | $0.20 | **$0.42** |
| virtual51 | 46,831 | 47.47% | $0.20 | $0.42 |
| virtual63 | 360 | 48.56% | $0.22 | $0.45 |
| route-h | **949,107** | 32.12% | $0.20 | $0.62 |
| virtual28 | 90,311 | 0（无数据） | $0.38 | $1.27（估算） |
| virtual58 | 0 | — | $0.40 | — |

`route-h` 库存最大（94 万），但**每次成功要 $0.62**，比 virtual8 贵 47%。
接码按次扣钱、失败多数不退，所以「库存最多」和「最便宜」经常是反的。

### 公式

```
每次成功成本 = 单价 ÷ 成功率
```

成功率缺失（`null` 或 `0`）时用保守假设 30% 估算，并在结果里标 `estimatedRate: true` ——
`rate: 0` 更像「样本不足」而不是「真的 0%」，直接排除会把好线路误杀。

### 接口

```bash
GET /api/admin/smshub/routes?service=apple&country=usa
```

```json
{
  "hint": "推荐 virtual8：单价 $0.2，成功率 47.6%，每次成功约 $0.4202。",
  "ranked": [
    { "rank": 1, "id": "virtual8", "stock": 34948, "effectiveRatePct": 47.6, "expectedCost": 0.4202, "inStock": true },
    { "rank": 4, "id": "route-h", "stock": 949107, "effectiveRatePct": 32.12, "expectedCost": 0.6226, "inStock": true }
  ],
  "best": { "id": "virtual8" }
}
```

无库存的排在最后但**仍然保留** —— 面板要能看到「现在没货」，而不是整条消失。

### 注册机侧

`tools/sms1024` 的 `_pick_route` 用同一个公式（`ASSUMED_RATE = 0.3` 与 JS 侧对齐）：

```python
usable.sort(key=lambda item: (item[0], -item[1]))   # 先成本，再库存
```

`config.route` 显式指定时仍然优先 —— 手工指定应该盖过自动打分。

实测排序：

```
1. virtual8   库存 34948    47.6%   ← 推荐
2. virtual51  库存 46831    47.47%
3. virtual63  库存 360      48.56%
4. route-h    库存 949107   32.12%  ← 库存最大，但排第 4
5. virtual28  库存 90311    30%(估算)
6. virtual58  库存 0
```

## 十、下一步

| 项 | 说明 |
| --- | --- |
| **按成功率选平台** | grizzly / 1024sms 都返回成功率，可以按「价格 × 成功率」排序 |
| **长效接码** | 1024SMS 的 `/long/*`，适合要保号的场景 |
| **价格快照** | 定时抓各平台价格存下来，面板上看趋势 |

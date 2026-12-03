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

## 八、下一步

| 项 | 说明 |
| --- | --- |
| **多 provider 并存** | 现在 `smshub.json` 只能一个 provider。应该改成「主力 + 备用」，主力失败自动换备用 |
| **按成功率选平台** | grizzly / 1024sms 都返回成功率，可以按「价格 × 成功率」排序 |
| **长效接码** | 1024SMS 的 `/long/*`，适合要保号的场景 |
| **价格快照** | 定时抓各平台价格存下来，面板上看趋势 |

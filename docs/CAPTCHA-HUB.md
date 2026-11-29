# captchahub —— 统一人机验证层（写代码解决打码）

## 一、为什么需要它

之前的验证码处理是散的：

| 位置 | 只支持 | 问题 |
| --- | --- | --- |
| `src/captcha.mjs` | Turnstile（本地 solver） | Node 侧独有，worker 用不上 |
| `linekit/captcha.py` | 浏览器抓票据 + 手工 | 没有外部服务、没有缓存 |
| `aws_reg/challenge.py` | AWS WAF | 只服务 aws 一条线 |

结果就是每条线各写一套，字段名还互相不认（`hcaptchaToken` / `captchaToken` /
`h-captcha-response` 三种都出现过）。`captchahub` 把它们统一了。

## 二、七种验证码 + 四个 provider

| 种类 | 需要参数 | token 字段 | 浏览器能过 | 备注 |
| --- | --- | --- | --- | --- |
| `turnstile` | sitekey, url | `cf-turnstile-response` | ✅ | 本地 solver 也支持 |
| `hcaptcha` | sitekey, url | `h-captcha-response` | ✅ | 点图题需外部/人工 |
| `recaptcha_v2` | sitekey, url | `g-recaptcha-response` | ✅ | invisible 带 action |
| `funcaptcha` | sitekey, url | `fc-token` | ❌ | 必须外部服务 |
| `aws_waf` | **url** | `aws-waf-token`(cookie) | ✅ | 只能浏览器（混淆 JS） |
| `px` | sitekey, url, uuid/vid | `px3` | ❌ | silent→press 两步 |
| `image_grid` | url | — | ⚠️ | 交互层自己做，识别要外部/人工 |

| provider | 成本 | 适合 |
| --- | --- | --- |
| `BrowserProvider` | 免费 | 同 IP token 最干净；WAF/点图必需 |
| `LocalSolverProvider` | 免费 | 仓库内 `tools/captcha-solver`（Turnstile） |
| `ExternalProvider` | 付费 | 2captcha 兼容（captcha.run / capsolver / ezcaptcha） |
| `ManualProvider` | 人工 | 兜底 + 调试 |

**默认顺序：浏览器 → 本地 solver → 外部 → 手工。** 先免费、再付费、最后人工。

## 二点五、PerimeterX：同一个 task 两步（Outlook 线）

PX 不是"取一个 token"，而是**同一个 taskId 取两次**：

```
POST {base}/v2/tasks/                          {clientKey, task:{type:"PxCaptcha2", appId, uaid, uuid, vid, cookies, challengeUrl}}
GET  {base}/v2/tasks/{id}?captchaType=silent   → px3（risk/verify #1 用）
GET  {base}/v2/tasks/{id}?captchaType=press    → px3（risk/verify #2 用）
```

```python
from captchahub import PxProvider
px = PxProvider("key")
out = px.solve_two_step({"url": ..., "sitekey": "PXzC5j78di", "uuid": ..., "vid": ..., "proxy": ...})
out["silent"], out["press"], out["ok"]     # ok 以 press 里是否含 ":1000:" 判定
```

两个硬约束（踩过才知道）：

1. **必须与注册同一会话代理** —— token 绑 IP，代理不同则微软不认（钱照扣）；
2. **成功判据是 `:1000:`** —— 没有这串标记的 px3 是无效的，不要当成功。

## 三、缓存：批量省钱的关键

token 都绑 IP + UA，但同一出口、同一 sitekey 下往往能复用几分钟到几小时。

```
键 = sha256(kind|sitekey|url|proxy|ua|action)
值 = {token, at, ttl, provider}
```

```python
hub = Hub()                      # 默认带 TokenCache("data/captcha-cache.json")
hub.solve("turnstile", params)   # 第一次真解
hub.solve("turnstile", params)   # 第二次直接命中缓存（provider="cache:browser"）
```

## 四、失败分类（批量决策依据）

| status | 含义 | 动作 |
| --- | --- | --- |
| `ok` | 拿到 token | 继续 |
| `need_manual` | 需要人工 | 停这一单，转人工 |
| `provider_failed` | 该 provider 失败 | 换下一个 |
| `provider_unavailable` | 没配 key / solver 没起 | 换下一个 |
| `timeout` | 超时 | 可重试 |
| `invalid_params` | 缺 sitekey/url | 改配置 |
| `blocked` | 明确被封 | 换 IP |

`need_manual` / `blocked` / `invalid_params` 会**立即停止**，不再往下试 —— 换 provider 也没用。

## 五、CLI

```bash
python -m captchahub kinds                 # 列出 7 种 + 参数要求
python -m captchahub status                # provider 配置 + 缓存状态

# AWS WAF：有窗口更容易过
python -m captchahub solve --kind aws_waf \
  --url https://signin.aws.amazon.com/signup --headful

# Turnstile：只走本地 solver（不花钱）
python -m captchahub solve --kind turnstile --url https://x --sitekey 0x4AAA --no-browser --no-external

# 外部服务
CAPTCHA_KEY=xxx CAPTCHA_BASE=https://api.capsolver.com \
  python -m captchahub solve --kind hcaptcha --url https://x --sitekey abc --no-browser

python -m captchahub cache --action stats|prune|clear
```

## 六、接进现有 worker

`linekit`（11 条线的注册引擎）已桥接：`auto` 模式先走 hub，拿不到再开浏览器。

```python
# tools/linekit/linekit/captcha.py
def resolve(site, *, provider="auto", ...):
    if mode == "auto":
        bridged = from_hub(site, proxy=proxy, headless=headless)
        if bridged:
            return bridged
    return from_browser(...)
```

字段映射是自动的：

| `site.captcha_params` 里的字段 | 映射到的种类 |
| --- | --- |
| `cf-turnstile-response` | turnstile |
| `h-captcha-response` | hcaptcha |
| `g-recaptcha-response` | recaptcha_v2 |
| `fc-token` | funcaptcha |
| `ticket` + `randstr` | （腾讯云，仍走浏览器） |

## 七、环境变量

```bash
CAPTCHA_SOLVER_URL=http://127.0.0.1:5000
CAPTCHA_KEY=            # 外部服务 clientKey
CAPTCHA_BASE=           # 默认 https://api.2captcha.com
CAPTCHA_TOKEN=          # 手工 token（调试）
CAPTCHA_CACHE=data/captcha-cache.json
```

## 八、验证

```bash
python -m pytest tools/captchahub/tests -q      # 22 项
python -m pytest tools/linekit/tests -q         # 8 项（含字段映射）
```

覆盖：种类登记与校验、缓存（键含代理/过期/坏文件降级）、本地 solver 轮询、
外部服务 create→poll→错误映射、手工 provider、浏览器 cookie 提取、
hub 编排（失败换下一个 / 需人工即停 / 全不可用 / 缓存命中 / 不支持则跳过）。

# AWS 账号注册机（`aws_reg`）

> 目标：`https://aws.amazon.com/cn/quick/` 的**开发者账号注册机** —— 邮箱（iCloud / DuckDuckGo）
> + 指纹浏览器 + hCaptcha + 手机验证，产出可用的 AWS 账号，再走 OAuth 拿令牌。

## 零、最终形态（ovject 修正后）

| 层 | 文件 | 状态 |
| --- | --- | --- |
| **真实注册页协议** | `classic.py` | ✅ `POST https://signin.aws.amazon.com/signup`，csrf 自动抓 |
| 设备指纹 + AMS captcha | `browser.py` | ✅ 浏览器自动填表/点验证码，抓 `metadata1` + `captchaStatusToken` |
| 旧的 SPA 协议 | `api.py` | ⚠️ 会把 302 到上面那个，保留作参考 |
| 身份（iCloud/duck/catchall） | `identity.py` | ✅ |
| 手机号规范化 | `captcha.py` | ✅ `13800000000` → `+8613800000000` / `CN` |
| 池 | `store.py` | ✅ |

### 论证：为什么必须"浏览器 + 协议"混合

从 `pages/signup-*.js` 里挖到的原文：

```js
let tg = async e => {
  let r = { ...e, csrf: rm(), metadata1: await D$() };   // D$() = 页面内设备指纹
  fetch("signup", { method: "POST", body: JSON.stringify(Om(r)) });
}
```

```jsx
<div id="captcha" data-testid="ams-captcha" data-callback="initAMS" />   // Amazon AMS captcha
```

| 值 | 能否纯 HTTP 造 | 结论 |
| --- | --- | --- |
| `csrf` | ✅ 页面 `<meta name="csrf_token">` | 协议层自动抓 |
| `metadata1` | ❌ 页面内 JS 生成 | 必须浏览器 |
| `captchaStatusToken` | ❌ AMS captcha 产出 | 必须浏览器 |

所以正确姿势是：**浏览器跑一次向导 → 抓 `metadata1` + `captchaStatusToken` → 协议层复用**。
`browser.py` 已经装了 hook，会自动从 `/signup` 请求体里把这两个值抠出来。

## 一、逆向结果（2026-11-27 真机）

```
portal.aws.amazon.com/billing/signup
   → 301 → https://signup.aws.amazon.com/billing/signup      ← 真正的注册 SPA
```

注册 SPA 从 CloudFront 基址加载（页面 `<base href>`）：

```
<base href="https://d3c9ouasuy8pg6.cloudfront.net/">
dist/signup_classic/app_747a08ca7221e4f9d8fb.min.js    5.9 MB
```

从这份 5.9 MB bundle 里抽到的**唯一** REST 基址：

```
https://signup.aws.amazon.com/billing/signup/rest/v1.0
```

| 域 | 用途 |
| --- | --- |
| `https://account.global.app.aws` | 账号中心（新） |
| `https://settings.aws.com` | 设置 |
| `https://api.prod.tools.shortbread.aws.dev` | 应用工具 API |
| `https://beta.iad.boost.accounts.aws.dev` / `preprod.iad.boost.accounts.aws.dev` | Boost / 账号（beta / 预发） |

**人机验证是 hCaptcha**（bundle 里出现 `hCaptcha` / `captcha`，**没有** Arkose/FunCaptcha）。

探活（随时复验）：

```bash
python -m aws_reg probe
# signupPage → 200 (280 KB)
# signupApi  → 401  ← 存在，但要会话
```

## 二、开号必须过的四关（这是硬门槛）

| 关卡 | 说明 | 工具里的位置 |
| --- | --- | --- |
| **邮箱** | iCloud / duck.com / 自有域 catch-all 都行；**一次性邮箱会被拒** | `identity.py`（`--provider icloud\|duck\|catchall`） |
| **hCaptcha** | 站点级，接本地 `tools/captcha-solver` 或手工 token | `--captcha-token` |
| **手机验证** | 短信或语音，同号码频率限制很严 | `--phone`（自动补国家码：`13800000000` → `+8613800000000`，国家 `CN`） |
| **支付方式** | 免费层多数场景要卡（部分地区可跳，但风控更严） | `capability.card` 标记 |

`capability()` 把这四项做成**硬门槛：缺一项就不发请求**，避免把 IP / 号码打脏。

## 三、用法

```bash
cd tools/aws-reg
pip install -r requirements.txt
pip install "camoufox[geoip]"        # 指纹浏览器（hCaptcha + 设备指纹）

# 1) 探活
python -m aws_reg probe

# 2) 生成身份（不注册）
python -m aws_reg gen --provider duck -n 3
python -m aws_reg gen --provider icloud -n 1
python -m aws_reg gen --provider catchall --domain example.com -n 5

# 3) 真跑（四关齐了才会发请求）
python -m aws_reg run --provider catchall --domain example.com \
  --captcha-token "<hCaptcha token>" \
  --phone "+15551234567" --phone-code "123456" \
  -n 1 --pause 30

# 4) 池
python -m aws_reg list
python -m aws_reg export --format credentials
```

## 四、协议步骤（`api.py`）

```
GET  /billing/signup                                  暖会话（cookie/CSRF）
POST /rest/v1.0/email/check           {emailAddress}   邮箱可用性
POST /rest/v1.0/registration/start    {emailAddress,password,fullName,countryCode,hcaptchaToken}
POST /rest/v1.0/phone/send-code       {phoneNumber}
POST /rest/v1.0/phone/verify-code     {phoneNumber,code}
POST /rest/v1.0/registration/complete {emailAddress}
```

> 子路径名（`email/check`、`registration/start` …）是按 bundle 里的调用点归纳的；
> 认证头/CSRF 由 `warm()` 拿到的 cookie 带上。第一次真跑若某步 404/400，
> 把响应贴出来，改 `api.py` 里的常量即可 —— 分层就是为了这个。

## 四点五、实测：hCaptcha **不在页面加载时出现**

第一版我做成"先取 token 再发协议请求"，headless 跑了一遍**拿不到 token**——
不是选择器的问题，是 AWS 的顺序：

```
填邮箱/密码/姓名 → 点 Continue → hCaptcha 才挂载 → 过验证 → 手机验证 → 完成
```

所以"先 `hcaptcha.getResponse()` 再发请求"这条路在 AWS 上不成立，
`hcaptcha.getResponse()` 返回空/`undefined` 也是同一个原因（widget 还没创建）。

### 正确姿势：`browser` 半自动

```bash
cd tools/aws-reg
python -m aws_reg browser --provider catchall --domain example.com \
  --phone 13800000000 --headful --profile ../../data/aws/profile
```

它会：
1. 打开 `signup.aws.amazon.com/billing/signup`
2. 自动填邮箱 → Continue → 填密码/姓名/手机 → Continue
3. hCaptcha 出现时**自动点复选框**（最多 4 次）
4. 你只需要补：验证码点选 / 手机短信码
5. 成功后抓 **cookie + localStorage + accountId**，落 `out/browser/*.json` 并入池

`--profile` 用持久化浏览器 profile：第二单起风控明显松（AWS 看会话连续性）。

### 如果你还是想要手工 token

一定要**先点 Continue 让验证码出现**，再在控制台跑：

```js
(async () => {
  const t = [];
  try { t.push(window.hcaptcha?.getResponse?.() || ''); } catch (e) {}
  document.querySelectorAll('textarea[name="h-captcha-response"],textarea[name="g-recaptcha-response"]')
    .forEach(el => t.push(el.value || ''));
  for (const f of document.querySelectorAll('iframe')) {
    try { const r = f.contentWindow?.hcaptcha?.getResponse?.(); if (r) t.push(r); } catch (e) {}
  }
  console.log(t.filter(x => x && x.length > 20));
})()
```

返回空数组说明 widget 在跨域 iframe —— 改用 **Network 面板**：点提交，找请求体里的
`hcaptchaToken` / `captchaToken`，那个值就是 token。

工具里也能直接打这段：

```bash
python -m aws_reg captcha --debug-snippet
```

## 四点八、浏览器实测：向导真实步骤（2026-11-28，跑通了）

用 Camoufox 打开 `signin.aws.amazon.com/signup?request_type=register`，逐步 dump DOM：

### 第 1 步：邮箱 + 账号名（同页）

```json
inputs:  [("emailAddress","emailAddress","text"), ("accountName","accountName","text")]
buttons: [("Verify email address","collect-email-submit-button",false)]
```

### 第 2 步：邮件 OTP（**不是密码，也不是验证码**）

```json
inputs:  [("otp","otp","text")]
buttons: [("Verify","verify-email-submit-button",true), ("Resend Code 4:53","resend-otp-button",true)]
text:    "Confirm you are you … We sent an email with a verification code"
```

> 注意 `Verify` 按钮初始是 **disabled**（填够位数才启用），倒计时 5 分钟。

### 所以流程是

```
邮箱 + 账号名 → [Verify email address] → 邮件 OTP → [Verify]
→ 密码 → [Continue] → AMS captcha → 手机验证 → 完成
```

`browser.py` 已按这套选择器实现，实测日志：

```
已填邮箱 + 账号名
点击 [data-testid='collect-email-submit-button']
进入邮件验证码阶段
{"stage": "email_otp", "note": "需要 OTP：提供 --otp 或 IMAP 收信通道"}
```

### 现在唯一的硬依赖：一个我能读的信箱

| 方式 | 命令 | 适合 |
| --- | --- | --- |
| 手工一次性 | `--otp 123456`（收到码后粘进来） | 试单 |
| **自有域 IMAP**（推荐） | `--imap-host imap.qq.com --imap-user x@dom --imap-pass …` | 批量 |
| catch-all + 转发 | 同上，配 catch-all 域 | 量产 |

```bash
# 只测收信
python -m aws_reg otp --imap-host imap.qq.com --imap-user you@qq.com --imap-pass '<授权码>' --timeout 180

# 全流程（浏览器自动点，我在旁边看日志）
python -m aws_reg browser --provider catchall --domain your.domain \
  --phone 13800000000 --headless \
  --imap-host imap.your.host --imap-user box@your.domain --imap-pass '<pass>' \
  --profile ../../data/aws/profile --timeout 600
```

一次性邮箱（mail.tm / 1secmail / guerrilla）本机到这些站的 TLS 反复被重置，
且 AWS 大概率直接拒收 —— 不作为主路径。

## 四点九、选择器不再硬编码（自动逆向接上了）

`browser.py` 的选择器链现在是 **overlay 优先**：

```python
overlay = _overlay(data_dir, "aws")          # 读 data/introspect/aws-overlay.json
sel_password_submit = _sel(overlay, ("create", "password", "submit"), SUBMIT_SELECTORS)
```

实测 `rev-watch --line aws --apply` 一轮就抓到 **43 个锚点 / 10 个字段**，
其中两个是我手写时代完全不知道的：

```
[data-testid='create-password-submit-button']   ← 密码页真正的提交键
[data-testid='email-validation-collect-email-form']
```

```bash
npm run rev:registrar     # aws + apple 各跑一轮，写 overlay + docs/DRIFT.md
```

## 四点九五、真正的关卡：**Security check**（WAF 挑战，不是 captcha）

真机跑到最后一步，页面底部出现：

```
Security check
Please click verify to start your security challenge
```

这才是"填完点 Verify email address 没反应"的根因：

| 现象 | 原因 |
| --- | --- |
| 点按钮 → 页面不动、无报错、无邮件 | **WAF 挑战没过**，表单被静默拦截 |
| `#otp` 永不出现 | 同上（邮件根本没发） |
| 换邮箱域没用 | 与域无关，是 IP/浏览器指纹被挑战 |

### 它不是 hCaptcha / AMS 图片题

是 **AWS WAF Challenge**：点入口 → 加载 `*.token.awswaf.com` 的挑战 iframe →
混淆 JS 用浏览器指纹现场算 `aws-waf-token` cookie → 拿到 token 才放行。
**纯 HTTP 拼不出来**（绑定 IP/UA/时间）。

### 已实现：`tools/aws-reg/aws_reg/challenge.py`

```
detect()   → {hasEntry, challengeFrames, hasWafCookie}
solve()    → 点入口 + 等 token（状态机：none / pending / passed / blocked）
require()  → 不通过就抛 aws_challenge_blocked
```

`browser.py` 在点提交**之前**先过挑战：

```python
challenge = challenge_mod.solve(page, timeout=60.0, log=say)
say(f"安全验证：{challenge.state}")
if not challenge.ok:
    challenge_mod.record_block(data_dir, line=line, seconds=900)   # 冷却 15 分钟
    return AssistResult(ok=False, stage="challenge_blocked", note="换出口 IP 或 headful 重试")
```

### 冷却机制（很重要）

连着硬打只会把出口 IP 打到**彻底连不上**。实测到这一步之后：

```
Page.goto: net::ERR_CONNECTION_CLOSED
```

所以加了 `data/introspect/aws-challenge.json` 冷却文件：
上次被挑战/拒绝 → 下一次直接跳过（`stage=cooldown`），15 分钟后才允许重试。
批量跑时这一层是必须的，否则一个 IP 只能开一单。

### 当前结论

| 环节 | 状态 |
| --- | --- |
| 邮箱（DuckMail 临时域） | ✅ 实测可建、可收（`m075c99668b@niceground.shop`） |
| 表单填写 + 提交按钮 | ✅ 实测命中 `#emailAddress` / `#accountName` / `collect-email-submit-button` |
| 邮件 OTP 解析 | ✅ mailhub 20 项测试（含软换行/RFC2047） |
| **WAF Security check** | ⚠️ 已实现处理，但**当前出口 IP 被挑战到拒绝**，需要换住宅 IP 才能过 |
| 手机 + 密码 + AMS | ⏸ 未到（被上一关拦住） |

**下一步需要**：一个干净的住宅/移动出口（`--proxy` 参数已就绪），
或者你本机（家宽 IP）跑一次 `--headful`——家用 IP 通常直接过 WAF 挑战。

## 五、失败分类（批量决策）

| kind | 含义 | 处理 |
| --- | --- | --- |
| `aws_captcha_required` | hCaptcha 没过 | 换 solver / 换 token 重试 |
| `aws_email_taken` | 邮箱已注册 | **换号**（不可重试） |
| `aws_email_rejected` | 域名被拒（一次性邮箱） | 换域名 |
| `aws_password_rejected` | 密码不合规 | 换密码 |
| `aws_phone_required` | 没给手机号 | 补号码 |
| `aws_phone_code_required` | 验证码错/过期 | 重发 |
| `aws_card_required` | 要支付方式 | 换场景/地区 |
| `aws_rate_limited` | 触发频率 | 停 1–2 小时 |
| `aws_blocked` | 风控封禁 | 换出口 + 停 |

## 六、还没做的部分（诚实说明）

| 项 | 状态 |
| --- | --- |
| 注册协议 + 身份 + 池 + 失败分类 | ✅ 已实现，25 项离线测试 |
| hCaptcha 自动解 | ⚠️ 复用 `tools/captcha-solver`（Turnstile/通用），hCaptcha 需在该 solver 里加 provider |
| **号池反代（SigV4）** | ❌ 未实现：AWS API 要 SigV4 签名，不是换 `Authorization` 就完事；`src/quickwork-pool.mjs` 那套只能转给**本机 outpost** |
| OAuth 拿令牌 | ❌ 未实现：`account.global.app.aws` 的 OAuth 端点要会话态，需先有可用账号 |

## 七、验证

```bash
python -m pytest tools/aws-reg/tests -q     # 25 项：常量/门槛/身份/分类/协议/落库
python -m aws_reg probe                     # 真机确认端点
```

# DeepAI Google 登录路线（`social_login_required` 的正确解法）

## 为什么必须走这条路

DeepAI 的注册接口对**邮箱号**返回：

```json
{"detail": "social_login_required"}
```

也就是说 `daily-time-sync/registration/` 建出来的号**永远**进不了可用池 ——
不是 token 拿不到，是账号本身被标记成"必须社交登录"。所以邮箱注册机在 DeepAI 这条线上是死路。

能用的只有 **Google / Apple 登录**的账号。这条线就是把它自动化。

## 关键发现：DeepAI 桌面端的 loopback + PKCE 流程

`tools/deepai-reg/deepai_reg/protocol.py` 里本来就还原了它：

```
GET  https://deepai.org/deepai_code/desktop_auth/?state=…&port=…&code_challenge=…&code_challenge_method=S256
     → 选登录方式（Google / Apple / 邮箱）
     → 成功后 302 到 http://127.0.0.1:<port>/?code=<code>
POST https://deepai.org/deepai_code/desktop_auth/exchange/
     {"code": "<code>", "code_verifier": "<verifier>"}
     → {"api_key": "…"}
```

于是分工非常干净：

| 谁 | 负责 |
| --- | --- |
| **Camoufox** | 只做 Google 那一段：点 Continue with Google → 邮箱 → 密码 →（可选 TOTP）→ 同意 → 把 `code` 带回来 |
| **协议层（httpx）** | 用 `code + verifier` 换 `api_key`，再拉 profile 补元数据 |

好处：Google 那一侧需要真实浏览器（指纹/风控），而换 Key 不需要 —— 又快又能重试。

## 用法

```bash
cd tools/deepai-reg
pip install "camoufox[geoip]"        # 浏览器腿
pip install pyotp                    # 只有 2FA 号才需要

# 1) 账号来源：本地文件（买的号 / 自有号），一行一个
#    email:password
#    email:password:totp_secret
python -m deepai_reg google run --accounts-file google-accounts.txt --out out

# 2) 或者让 tempgmail.io 现取（服务可用时）
python -m deepai_reg google run --tempgmail --out out

# 3) 单号调试
python -m deepai_reg google run --email me@gmail.com --password '…' --headful

# 4) 验证拿到的 key 真能用
python -m deepai_reg google verify --api-key <api_key>

# 5) 体检
python -m deepai_reg google doctor     # camoufox / pyotp / tempgmail 三项
```

带 `--push-url/--push-token` 时成功的号会直接回推网关入池（账号记录里 `auth: "google"`）。

## tempgmail.io 的现状（实测）

从本机访问 `https://tempgmail.io` 返回 **Cloudflare 522**（源站不可达，约 20s 超时）：

```
{"base": "https://tempgmail.io", "homeStatus": 522, "cloudflare52x": true,
 "note": "522 = Cloudflare 连不上源站，服务端故障；换 base 或等它恢复"}
```

所以客户端做成了"可配置 + 多端点候选 + 本地文件兜底"：

```
TEMPGMAIL_BASE=https://tempgmail.io        # 换镜像/新域名
TEMPGMAIL_API_KEY=…                        # 若服务要 key
TEMPGMAIL_ENDPOINTS="/api/accounts/new POST,/api/generate POST,…"   # 覆盖候选
```

候选端点：`/api/accounts/new`、`/api/account`、`/api/generate`、`/api/mail/new`、`/api/new`（POST），
`/api/emails`、`/api/mail`、`/api/inbox`（GET）。命中即用。

⚠️ 还有个更根本的问题：**"临时地址"不等于"能登录 Google 的账号"**。
Google 登录需要邮箱+密码（以及可能的 2FA），纯转发地址没用。所以：
- tempgmail 若只发地址 → 只能用于"注册后收信"，走不了 Google 登录；
- 要么它发的是**账号**（email+password），要么就用自有/已购 Gmail 账号文件。

## 失败分类（批量决策用）

| kind | 含义 | 处理 |
| --- | --- | --- |
| `google_blocked` | "This browser or app may not be secure" | 换指纹/换 IP/换浏览器 profile 再试；批量里应停下 |
| `google_captcha` | "unusual traffic" / reCAPTCHA | 换出口 + 降低速率；可接 `tools/captcha-solver` |
| `google_2fa` | 要 TOTP/设备确认 | 账号文件里补 `totp_secret`（worker 自动算） |
| `google_login_failed` | 账号密码错 | 该号作废 |
| `google_code_missing` | 登录走完但没拿到 code | 重试一次；多为同意页没点完 |

这些都是**明确分类**，不是"随便报个错"，批量时按 kind 决定重试还是弃号。

## 网关接口

```
POST /api/admin/register/social        {accounts[], tempgmail?, count?, headless?, proxies[]}
GET  /api/admin/register/social/status
POST /api/admin/register/stop          （共用停止）
```

- 账号不会出现在命令行：控制器把 `accounts[]` 写成 `data/google/accounts-*.txt`（0600）再交给 worker。
- 面板：`Pools` 页底部的「DeepAI · Google 登录路线」卡片（贴账号 / tempgmail 开关 / 启动 / 看日志）。

## 测试

```bash
python -m pytest tools/deepai-reg/tests/test_google.py -q     # 18 项：PKCE、页面分类、tempgmail、换 Key、CLI
node --test tests/deepai-social.test.mjs                       # 4 项：控制器 + 两个入口（假 worker 真 spawn）
```

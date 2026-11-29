# 上游注册机逆向：三个仓库 + Adobe / Kilo 调研

> 抓取时间 2026-11-28。GitHub API 被限流（403），全部改用
> `raw.githubusercontent.com/<owner>/<repo>/HEAD/<path>` 与 jsDelivr 清单定位文件。
> 目的：把别人已经蹚平的协议细节搬进本项目的 worker，而不是重新踩坑。

## 一、myfanhua/turb-gpt-free-register（ChatGPT 纯协议）

| 项 | 结论 |
| --- | --- |
| 核心 | 纯 HTTP 注册 ChatGPT，再跑 Codex OAuth 产出 `access_token` 入 SQLite |
| 邮箱 | 多源兜底：outlook / cloudflare_temp_email / catch-all+IMAP / gptmail / mailnest / mailcode / remail / 通用 IMAP |
| 人机 | **Sentinel**（OpenAI 自家）：`sentinel.py` 纯 Python 出 `p` + PoW，`sentinel-runner.js` 在 Node VM 里喂真 SDK 出 token/SO |
| 指纹 | `BrowserSession`：screen/tz/languages/`hardwareConcurrency`/`jsHeapSizeLimit`/navigator 原型抽样 + `oai-did` |
| HTTP | `curl_cffi impersonate=chrome146` 或 `wreq` |

### 可搬的关键资产

```
core/sentinel.py                     generate_requirements_token(device_id, profile)
                                     solve_proof_of_work(seed, difficulty, device_id)
                                     build_sentinel_token_header(p,t,c,id,flow)
sentinel/sentinel-runner.js          --action token|requirements --flow .. --device-id ..
core/session.py                      BrowserSession.get_nextauth_headers(referer)
core/email_provider.py               acquire_email() / wait_for_code(email, after_ts)
core/outlook_client.py               OutlookAccount(...).fetch_latest_otp(email, after_ts)
core/db.py                           checkpoint_registration_account(...)
```

### 注册链路（关键 12 步）

```
GET  chatgpt.com/api/auth/csrf
POST chatgpt.com/api/auth/signin/openai?...&login_hint=<email>   {callbackUrl,csrfToken,json}
POST sentinel.openai.com/backend-api/sentinel/req                {p,id,flow}
POST auth.openai.com/api/accounts/user/register                   {password,username}
GET  auth.openai.com/api/accounts/email-otp/send
POST auth.openai.com/api/accounts/email-otp/validate              {code}
POST auth.openai.com/api/accounts/create_account                  {name,birthdate}
GET  chatgpt.com/api/auth/callback/openai
POST /api/accounts/workspace/select  {workspace_id}
```

失败模式：CF 403/429、Sentinel 版本漂移（`SENTINEL_SV` 变则 `p` 结构变）、
`account_deactivated`（素材报废）、OTP 取旧码。

## 二、kaibush/grok-register（xAI / Grok）

| 项 | 结论 |
| --- | --- |
| 核心 | 浏览器注册 `accounts.x.ai`，把 SSO 换成 CPA / Grok2API 授权文件 |
| 浏览器 | Camoufox（Firefox）或 CloakBrowser（Chromium），`humanize=True`、`block_webrtc=True`，**不能传 `ff_version`** |
| 人机 | 只有 Cloudflare Turnstile + `cf_clearance`；靠"等自动通过 + 点 iframe 坐标"，**不接 solver** |
| 邮箱 | DuckMail / mail.tm / CF Worker / YYDS / MailNest(`x-ai001`) / CloudMail / Outlook 池 |

### 高价值细节

```
client_id  = b1a00492-073a-47ea-816f-4c329264a828
issuer     = https://auth.x.ai
scope      = openid profile email offline_access grok-cli:access api:access
             （加 conversations:read 会 invalid_grant）
device flow: /oauth2/device/code → /verify → /approve → token(device_code)
调用面     = https://cli-chat-proxy.grok.com/v1     ← 不是 api.x.ai（计费通道 402）
必需头     X-XAI-Token-Auth: xai-grok-cli
           x-authenticateresponse: authenticate-response
           x-grok-client-identifier: grok-pager
           x-grok-client-version: 0.2.93
OTP 正则   [A-Z0-9]{3}-[A-Z0-9]{3}   （必须全大写，否则 CSS 类名会误命中）
```

坑：consent 页隐藏字段靠 React `onClick` 填，**JS 合成 click 会抢在 onClick 前提交空 action**，
只有 `isTrusted` 真实事件才行。

## 三、lxf746/outlook-auto-register（Outlook 纯协议）

| 项 | 结论 |
| --- | --- |
| 核心 | 纯 HTTP 注册 outlook/hotmail：PX 打码 → CreateAccount → 绑恢复邮箱 → Graph 读信验收 |
| 人机 | **PerimeterX**（appId `PXzC5j78di`），走 `captcha.run` 同 task 两步：`silent` → `press` |
| 代理 | 必须 sticky，串里带 `{sid}`；单 IP 每天 ≤2 号；并发默认 2 |
| 读信 | 新号 IMAP/POP 默认关闭 → 必须 Graph / Outlook REST |

### 协议链

```
GET  account.microsoft.com/  → 解析 areaConfig.createAccountUrl
GET  signup.live.com/signup  → 解析 ServerData(apiCanary, sUnauthSessionID, hpgid, iScenarioId)
POST signup.live.com/API/CheckAvailableSigninNames
POST login.microsoftonline.com/9188040d-…/api/v1.0/risk/initialize   {"continuationToken":""}  ← 必须空串
POST …/risk/verify #1   {riskProviderMetadata, msaCreateSignature}
POST …/risk/verify #2   {challengeSolution}
POST signup.live.com/API/CreateAccount
POST login.microsoftonline.com/common/oauth2/v2.0/token  grant_type=refresh_token
     client_id=9e5f94bc-e8a4-4e73-b8be-63364c29d753（Thunderbird 公共客户端）
GET  graph.microsoft.com/v1.0/me/messages?$top=1
```

### 可搬模块

`common/msa_api.py`（risk_initialize/verify/create_account）、
`service/registration/bootstrap_service.py`（HTML 抽 ServerData）、
`service/captcha/captcha_service.py`（PX 两步同 task）、
`service/account/graph_mail.py`（refresh + 三协议读信 + 可读性自检）。

## 四、Adobe Firefly：**官方 API 做不了号池**

| 项 | 结论 |
| --- | --- |
| 公开 API | 有：`POST https://firefly-api.adobe.io/v3/images/generate` |
| 鉴权 | **只有** `client_credentials`：`POST https://ims-na1.adobelogin.com/ims/token/v3`<br>`scope=openid,AdobeID,session,additional_info,read_organizations,firefly_api,ff_apis`<br>调用带 `x-api-key: <client_id>` + `Authorization: Bearer <ims token>` |
| 凭据来源 | Adobe Developer Console 建项目 → Firefly API OAuth Server-to-Server（需组织持 Firefly Services 权益） |
| 免费额度 | 免费计划是**每日有限次生成**，不是月度 credits；并发 Free=1 |
| 水印 | 输出带 C2PA Content Credentials；免费档限制是每日次数+并发 |
| 结论 | **官方 API 侧不能做反代线**：凭据=组织级 client_id/secret + 付费 entitlement，注册机产不出；<br>网页版侧理论可行（需 `firefly.adobe.com` 的 IMS 用户 token + 内部端点 + web x-api-key），但额度极小、并发 1，性价比低 |

落地建议：不新增 adobe 线；若要做，按"一号一代理 + 每日轮换"的图片生成池设计，
且必须先用 HAR 抓到内部生成端点与 web `x-api-key`。

## 五、Kilo Code：最干净的免费反代目标（已落地）

见 [`KILO-POOL.md`](KILO-POOL.md)：`ai-gateway.kilo.ai/api/v1`，464 模型，
`:free` **匿名可用**（约 200 请求/小时/IP），付费要 `app.kilo.ai` 的 JWT。

## 六、横向结论：本项目该吸收什么

| 来源 | 吸收进哪 | 价值 |
| --- | --- | --- |
| ChatGPT `sentinel.py` + `sentinel-runner.js` | 未来的 chatgpt 线（未建） | 纯 Python 出反机器人令牌，比 solver 稳 |
| Grok `auth_exchange.py` | 未来的 grok 线（未建） | SSO→CPA 授权文件，device flow 全套 |
| Outlook `msa_api.py` + `graph_mail.py` | `tools/*/mailbox` 通用层 | Microsoft 系邮箱池（注册各类站点当素材） |
| Kilo 网关 | **已落地** `src/kilo-pool.mjs` + `tools/kilo-reg` | 免注册免费反代 |
| Adobe | 不落地 | 官方侧无号池空间 |

### 通用邮箱层（跨 worker 复用）

三个仓库的邮箱来源高度重合，值得抽成本项目的一个通用实现：

```
providers: outlook(4/6 段 + Graph/IMAP) | cloudflare_temp_email | imap(catch-all) | duckmail/mail.tm
统一接口: acquire() -> email
          wait_code(email, after_ts, pattern) -> code
          release(email, status)
```

当前 `tools/apple-reg/apple_reg/otp.py` 已有 IMAP 实现，`tools/linekit/linekit/mailbox.py`
有 `wait_for_code`；下一步把 Outlook 四段池与 `cloudflare_temp_email` 并进去即可通吃。
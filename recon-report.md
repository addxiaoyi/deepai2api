# 注册机 / 额度池技术调研（4 源）

抓取时间：2026-11-28。GitHub API 403（IP 限流），全部改用 `raw.githubusercontent.com/<owner>/<repo>/HEAD/<path>` 与 jsDelivr 文件清单（`https://data.jsdelivr.com/v1/package/gh/<owner>/<repo>@main/flat`）定位文件。

---

## 1. myfanhua/turb-gpt-free-register

仓库：https://github.com/myfanhua/turb-gpt-free-register ｜ 原文：[README](https://github.com/myfanhua/turb-gpt-free-register/blob/main/README.md)、[core/openai_auth.py](https://github.com/myfanhua/turb-gpt-free-register/blob/main/core/openai_auth.py)、[core/chatgpt_auth.py](https://github.com/myfanhua/turb-gpt-free-register/blob/main/core/chatgpt_auth.py)、[core/sentinel.py](https://github.com/myfanhua/turb-gpt-free-register/blob/main/core/sentinel.py)、[sentinel/sentinel-runner.js](https://github.com/myfanhua/turb-gpt-free-register/blob/main/sentinel/sentinel-runner.js)、[config/openai_protocol.py](https://github.com/myfanhua/turb-gpt-free-register/blob/main/config/openai_protocol.py)

**核心问题**：不启浏览器（或只借指纹浏览器过一次）批量注册 ChatGPT 账号，并自动跑 Codex OAuth 拿可用的 `accessToken`/`refresh_token` 入 SQLite 号池。

### 1.1 协议注册链路（`REGISTRATION_DRIVER=protocol`，逐步对应代码）

| # | 方法 | URL | 关键字段 / 头 |
|---|---|---|---|
| 1 | GET | `https://chatgpt.com/api/auth/providers` | Referer `https://chatgpt.com/auth/login` |
| 2 | GET | `https://chatgpt.com/api/auth/session` | 匿名 session 预热（步骤 1.5） |
| 3 | GET | `https://chatgpt.com/api/auth/csrf` | 取 `csrfToken` |
| 4 | POST | `https://chatgpt.com/api/auth/signin/openai?prompt=login&ext-oai-did=<device_id>&auth_session_logging_id=<uuid>&screen_hint=login_or_signup&login_hint=<email>` | body `callbackUrl=/&csrfToken=..&json=true`，form-urlencoded；响应 `{url}` = authorize URL |
| 5 | GET | `auth.openai.com` 授权页 | 客户端补 `ccaps=login_methods chatgpt_login_finalizer_v1`、`ui_locales`、`auth_return_target_category=chatgpt_home` |
| 6 | POST | `https://sentinel.openai.com/backend-api/sentinel/req`（runner 默认 `https://chatgpt.com/backend-api/sentinel/req`） | body `{p,id,flow}`；flow ∈ `username_password_create` / `authorize_continue` / `oauth_create_account` / `email_otp_validate` |
| 7 | POST | `https://auth.openai.com/api/accounts/user/register` | `{"password":...,"username":<email>}`，Referer `/create-account/password`，头 `openai-sentinel-token`、`openai-sentinel-so-token` |
| 8 | GET | `https://auth.openai.com/api/accounts/email-otp/send` | 跟随重定向必须落到 `/email-verification`，否则判异常 |
| 9 | POST | `https://auth.openai.com/api/accounts/email-otp/validate` | `{"code":"123456"}` + 双 sentinel 头 |
| 10 | POST | `https://auth.openai.com/api/accounts/create_account` | `{"name":...,"birthdate":"YYYY-MM-DD"}`，Referer `/about-you`，去掉 origin 头 |
| 11 | GET | `chatgpt.com/api/auth/callback/openai` | 逐跳状态机；分支页 `/add-phone`、`/choose-an-account`、`/workspace`、`/consent` |
| 12 | POST | `/api/accounts/workspace/select` `{"workspace_id"}`；`/api/accounts/session/select` | 选 workspace |
| 附 | POST | `/api/accounts/password/verify`、`/api/accounts/passwordless/send-otp`、`/api/accounts/email-otp/resend`、`/api/accounts/mfa/verify` `{"code":pyotp, "type":"totp", "id":challenge_id}` | 老号登录/2FA |

### 1.2 Sentinel（唯一真正难的部分，已完全逆出）

- SDK 脚本：`https://sentinel.openai.com/sentinel/{SENTINEL_SV}/sdk.js`，`SENTINEL_SV = "20260810913b"`，每天自动刷新版本。
- 两条实现路线：
  1) **纯 Python**（`core/sentinel.py`）：`p = "gAAAAAC" + base64(JSON(config)) + "~S"`；`config` 是 25 元数组（screen 宽高和、Date 字符串、`jsHeapSizeLimit`、attempt、UA、随机 script src、`data-build`、language、languages、耗时、随机 navigator 原型属性、document key、window key、`performance.now()`、sid、url params、`hardwareConcurrency`、`timeOrigin`、`ai/InstallTrigger/cache/data/solana/dump/requestIdleCallback` 布尔位）。
  2) **Node VM 喂真 SDK**（`sentinel/sentinel-runner.js`）：`vm.runInContext` 里塞 mock window/navigator，调 `SentinelSDK.init(flow)` 收 `request_p`、`SentinelSDK.token(flow)`、`SentinelSDK.sessionObserverToken(flow)`（SO 采集 4200ms 合成 pointer/click/scroll 事件）。
- **PoW**：`fnv1a(seed + b64config)`，命中 `hex[:len(difficulty)] <= difficulty` 即返回 `b64config + "~S"`，前缀 `gAAAAAB`；不需要 PoW 时前缀 `gAAAAAC`。
- 最终头：`openai-sentinel-token: {"p":..,"t":<turnstile>,"c":<token>,"id":<device_id>,"flow":..}`，`email-otp/validate` 与 `create_account` 同时带 `openai-sentinel-so-token`。

### 1.3 邮箱来源（可插拔调度器）

`EMAIL_SOURCE` 支持多源顺序兜底（`outlook,generic_api,imap`）。

| 来源 | 形态 / 接口 |
|---|---|
| `outlook` | 4 段 `email----password----clientId----refreshToken`（6 段加 recovery）；远程 `mail.chatai.codes`（`/api/security-session` 取 sessionKey → 每次请求 AES-GCM 信封 + HMAC-SHA256 签名），失败回退 Microsoft Graph / Outlook REST / 本地 IMAP |
| `cloudflare` | `cloudflare_temp_email` 类 Worker：`/api/domains`、`/admin/new_address`、`/api/token`、`/api/mails`，`x-admin-auth` 或 `none` |
| `cloudflare_domain` | 自有域名 CF Email Routing → QQ 邮箱 IMAP 取件（本地生成地址，不调 Worker） |
| `gptmail` | 固定 `https://mail.chatgpt.org.uk` + API Key |
| `mailnest` | `mailnest.top`，API Key + 项目码（默认 `chatgpt001`） |
| `mailcode` | 域名邮箱官方服务，幂等下单 `MAILCODE_PRODUCT_ID` + 游标收码 |
| `remail` | `https://remail.aishop6.com`，`rk-` Key + projectId，`/v1/pickup` |
| `imap` / `generic_api` / `cloudmail` / `xigua` | 通用 IMAP 池 / `email----取码地址` / CloudMail / 西瓜 |

### 1.4 验证码 / 人机

不执行交互式 Turnstile：README 明说 `curl_cffi`/`wreq` 两种后端「都不执行 JS/Turnstile 交互式验证，切换后端不保证消除 CF 403」。人机靠 Sentinel PoW + SO 行为数据糊过去；Cloudflare 403 是硬失败。手机验证可选（`PROTOCOL_REGISTRATION_PHONE_ENABLED`），接 GrizzlySMS / Tiger SMS（`getNumberV2`/`getStatusV2`/`setStatusV2`/`getOffers`）或本地 L 取号。

### 1.5 代理 / 指纹

- HTTP 层：`curl_cffi`（`CURL_CFFI_IMPERSONATE=chrome146`）或 `wreq`（Py≥3.11），两者按本机库版本列出 Chrome/Edge/Firefox/Safari 具体版本；切换时同步 UA + `sec-ch-ua` 系列。
- 逻辑指纹：`browser_profile`（screen、tz offset/name、languages、hardwareConcurrency、jsHeapSizeLimit、navigator 原型抽样、`_reactListening*`/`__reactContainer$*`/`__reactResources$*` 随机 key）+ `device_id`=`oai-did` + `sentinel_sid`；`PROTOCOL_REUSE_FINGERPRINT_BY_EMAIL` 控制复用粒度。
- 浏览器驱动：RoxyBrowser（本地 API `http://127.0.0.1:50100`，一号一环境）、CloakBrowser（Playwright 适配层，`fingerprint seed` + geoip）、Browser Use Cloud（CDP）、Skyvern。
- 代理池：`socks5h://` 优先（DNS 在代理端解析），可叠加 `PROXY_POOL_UPSTREAM_PROXY` 链式；套餐查询用独立 `PLAN_CHECK_*` 池 + 限速/抖动。

### 1.6 依赖（`requirements.txt`）

`curl_cffi>=0.15.0`、`wreq>=0.13.0,<0.14 (py>=3.11)`、`pyotp`、`flask`、`requests`、`pycryptodome`、`selenium`、`websocket-client`、`cryptography>=41`、`cloakbrowser[geoip]>=0.4.10`、`playwright>=1.49`、`python-dotenv`、`playwright-stealth`。

### 1.7 可直接搬的模块

| 模块 | 功能 | 接口形态 |
|---|---|---|
| `core/sentinel.py` | 纯 Python 生成 `p`/PoW/sentinel 头 | `generate_requirements_token(device_id, profile)`、`solve_proof_of_work(seed, difficulty, device_id)`、`build_sentinel_token_header(p,t,c,id,flow)` |
| `sentinel/sentinel-runner.js` | 真 SDK in Node VM 出 token/SO | CLI `--action token|requirements --flow .. --cookie .. --device-id .. --challenge-url ..`，stdout JSON |
| `core/email_provider.py` + `core/*_client.py` | 多源邮箱调度 + 逐源 `pick_account/release_account/wait_for_code` | `acquire_email() -> str`、`wait_for_code(email, after_ts)`、`email_material_line()` |
| `core/outlook_client.py` | Outlook 四/六段池 + 三协议取件（远端签名 / Graph / REST / IMAP） | `OutlookAccount(email,password,client_id,refresh_token,...)`、`fetch_latest_otp(email, after_ts)` |
| `core/session.py` | `BrowserSession`：指纹画像 + NextAuth/Auth 头生成 + cookie scope | `get_nextauth_headers(referer)`、`get_auth_headers(referer)`、`device_id`、`browser_profile` |
| `core/db.py` | SQLite 号池（WAL、索引、checkpoint） | `checkpoint_registration_account(email, access_token, totp_secret, extra, email_source, proxy_used)` |

### 1.8 已知失败模式

- CF 403/429 与 Sentinel 版本漂移（SDK 换 `SENTINEL_SV` 后 `p` 结构变）。
- `account_deactivated`/`account_deleted` → 邮箱素材报废，必须剔除而不是重试。
- `registration_disallowed` → 需重新授权一次，不能重放 OAuth code。
- OTP 取旧码：`_OTP_CLOCK_SKEW_TOLERANCE=2s`，且要等 `OTP_SETTLE_SECONDS`。
- MailCode 重复扣费（靠幂等键 + 本地 pending 订单）；Remail 库存/余额不足。
- Codex 授权与注册共用代理时互相打挂（用独立 `PLAN_CHECK_*`）。

---

## 2. kaibush/grok-register

仓库：https://github.com/kaibush/grok-register ｜ 原文：[README](https://github.com/kaibush/grok-register/blob/main/README.md)、[WEB.md](https://github.com/kaibush/grok-register/blob/main/WEB.md)、[backend/registration/signup_flow.py](https://github.com/kaibush/grok-register/blob/main/backend/registration/signup_flow.py)、[backend/integrations/auth_exchange.py](https://github.com/kaibush/grok-register/blob/main/backend/integrations/auth_exchange.py)、[backend/mailbox/duck_mail.py](https://github.com/kaibush/grok-register/blob/main/backend/mailbox/duck_mail.py)、[config.example.json](https://github.com/kaibush/grok-register/blob/main/config.example.json)

**核心问题**：批量注册 `accounts.x.ai`（Grok）账号，并把注册出的 SSO 换成 CPA / Grok2API 可导入的 OAuth 授权文件（带 Web 控制台与质量探针联动）。

### 2.1 注册流程（浏览器自动化，非纯协议）

| 步 | 动作 | 细节 |
|---|---|---|
| 1 | 打开 `https://accounts.x.ai/sign-up?redirect=grok-com` | 3 次重试，45s 超时；关 Cookie 横幅 |
| 2 | 点「使用邮箱注册」 | 按可见文本匹配，含中英日文案；失败回退 JS 点击 |
| 3 | 填 email 并提交 | 选择器优先级 `input[data-testid="email"], input[name="email"], input[type="email"], input[autocomplete="email"]`；必须触发 `beforeinput`/`input`/`change` 并处理 React `_valueTracker` |
| 4 | 填 OTP | `input[data-input-otp="true"] | name=code | autocomplete=one-time-code | inputmode=numeric`，兼容逐位 `maxlength=1` 分格 |
| 5 | 资料页 | `givenName/firstName`、`familyName/lastName/surname`、`type=password`；生成 `N<hex>!a7#<token>` 密码；同时处理 Cloudflare Turnstile |
| 6 | 提交后等 SSO | 轮询 cookie `sso`（域 `.grok.com`），90s；失败抛 `sso_timeout` |
| 7 | 设备授权 | 浏览器打开 `/oauth2/device?user_code=...` 点「继续」→「允许」（必须真实事件，见 2.4） |

### 2.2 SSO → 授权文件（`backend/integrations/auth_exchange.py`，可直接复用）

- OIDC issuer `https://auth.x.ai`，`client_id = b1a00492-073a-47ea-816f-4c329264a828`
- scope 固定 `openid profile email offline_access grok-cli:access api:access`（**不能**加 `conversations:read/write`，否则 token 端点 `invalid_grant Access denied`）
- 主路径 device flow：`POST https://auth.x.ai/oauth2/device/code` → `/oauth2/device/verify` → `/oauth2/device/approve` → token 端点 `grant_type=urn:ietf:params:oauth:grant-type:device_code`，interval 5s、expires 1800s、poll cap 90s
- 回退 code flow：`redirect_uri=http://127.0.0.1:56121/callback`，authorize 必须带 `referrer=grok-build`、`plan=generic`；consent 走 Next.js Server Action，需有效 `Next-Action` id（内置 bootstrap `401b73e2...`，失效则扫 JS chunk，成功 id 缓存到 `data/.next_action_id.cache`）
- 调用面：`https://cli-chat-proxy.grok.com/v1`（**不是** `api.x.ai/v1`，后者是计费通道会 402）；头 `X-XAI-Token-Auth: xai-grok-cli`、`x-authenticateresponse: authenticate-response`、`x-grok-client-identifier: grok-pager`、`x-grok-client-version: 0.2.93`；探针模型 `grok-4.5` + `POST /responses`
- 上传 CPA：`POST {cpa_remote_url}/v0/management/auth-files?name=<file.json>`，`Authorization: Bearer <management_key>`，raw JSON；必须用 `curl_cffi impersonate=chrome`（否则 CF 403）
- 另一个产出：`grok2api` 三形态（build/web/console）JSON，`{"provider":"grok_web","accounts":[...]}`

### 2.3 邮箱与验证码

| 渠道 | 接口 |
|---|---|
| DuckMail / Mail.tm | `GET /domains` → `POST /accounts {address,password,expiresIn}` → `POST /token` → `GET /messages` → `GET /messages/{id}`；基址 `https://api.duckmail.sbs`，`mail.tm` 公共域不要 `dk_` key |
| Cloudflare Worker | `/api/domains`、`/admin/new_address`、`/api/token`、`/api/mails`（`cloudflare_path_*` 可配） |
| YYDS | `yyds_api_key` + `yyds_jwt` + 默认域 |
| MailNest | `mailnest_api_key` + `mailnest_project_code`（默认 **`x-ai001`**，即 xAI 专用项目码） |
| CloudMail | `cloudmail_url` + 管理员邮箱/密码 |
| OutlookEmail 池 | 自建 `assast/outlookEmail`：`outlookemail_api_base` + `api_key`（或 `web_password` 换 Session），支持 group/tag/folder/top、用后停用 |

OTP 解析：Grok 码形如 `I6R-B2W` —— 正则 `[A-Z0-9]{3}-[A-Z0-9]{3}` **必须全大写**，否则邮件 CSS 类名（`sm-w-per-100`）会误命中；还要解析 `cloudflare_temp_email` 的原始 MIME（base64/quoted-printable 软换行会把码劈开，主题可能是 `=?UTF-8?B?..?=`）。

人机：仅 Cloudflare Turnstile + `cf_clearance`。做法是「等自动通过 + 点击 iframe 内 (x,y) 坐标」——Turnstile iframe 里没有 checkbox DOM（canvas/overlay 渲染），先 frame body 坐标点击，再 page 级点 iframe 元素；不接任何第三方 solver。

### 2.4 踩过的坑（高价值）

- consent 页两个 submit 按钮无 `name/value`，靠 React `onClick` 填隐藏字段 `action=allow`；**JS 合成 click 会抢在 onClick 前提交空 action → 服务端 `Invalid action`**，必须用 Playwright 真实事件。
- 上游已不下发 `bfs`/`botFlagSource`，注册机无法自判降智，需外挂 GrokIQ 探针。
- `Wrong email address or password` 要识别为账密错误而不是 SSO 超时。

### 2.5 指纹 / 浏览器

`Camoufox`（Firefox，默认）与 `CloakBrowser`（Chromium）双后端共用一套页面适配层。启动参数：`headless`（Docker 强制有头 + Xvfb）、`humanize=True`、`geoip=True`、`locale` 固定、`block_webrtc=True`、`i_know_what_im_doing=True`，指纹由 BrowserForge 生成；**不能传 `ff_version`**（版本号与引擎不一致会被 Turnstile 拒）。省流量模式按 host 白名单回放 `cdn.grok.com` / `accounts.x.ai/_next/static/`，Castle/Mixpanel/Turnstile JS 永不回放。

### 2.6 依赖

`camoufox[geoip]>=0.5.4,<0.6`、`cloakbrowser[geoip]>=0.5.7,<0.6`、`curl_cffi==0.13.0`、`fastapi>=0.110`、`uvicorn[standard]>=0.27`；前端 React+Tailwind（`front/`），Docker 镜像约 1.04GB，`shm 1gb`。

### 2.7 可搬模块

| 模块 | 功能 | 接口 |
|---|---|---|
| `backend/integrations/auth_exchange.py` | SSO → device/code flow → CPA/Grok2API 文件 | `exchange_sso(...)`、`write_cpa_auth`、`upload_cpa_auth_remote(base,key,record)` |
| `backend/mailbox/utilities.py` | OTP 抽取 + 原始 MIME 解析 | `extract_verification_code(text, subject)`、`parse_raw_email(raw)`、`strip_html` |
| `backend/mailbox/duck_mail.py` | 通用临时邮箱适配 | `create_mailbox(get,post,base,key) -> (address, token)`、`wait_for_code(...)` |
| `backend/automation/page_adapter.py` | Camoufox/Cloak 统一页面操作（`eles/attr/click/input/run_js`） | `PageAdapter.eles("tag:button")`、`element.property("value")` |
| `backend/web/jobs.py` | 任务协调 + 停止控制 + 失败截图 | `RegistrationJobCoordinator`、`RegistrationStopController` |

---

## 3. lxf746/outlook-auto-register

仓库：https://github.com/lxf746/outlook-auto-register ｜ 原文：[README](https://github.com/lxf746/outlook-auto-register/blob/main/README.md)、[scripts/ANTIBAN.md](https://github.com/lxf746/outlook-auto-register/blob/main/scripts/ANTIBAN.md)、[common/msa_api.py](https://github.com/lxf746/outlook-auto-register/blob/main/common/msa_api.py)、[service/registration/bootstrap_service.py](https://github.com/lxf746/outlook-auto-register/blob/main/service/registration/bootstrap_service.py)、[service/risk/risk_service.py](https://github.com/lxf746/outlook-auto-register/blob/main/service/risk/risk_service.py)、[service/captcha/captcha_service.py](https://github.com/lxf746/outlook-auto-register/blob/main/service/captcha/captcha_service.py)、[service/account/graph_mail.py](https://github.com/lxf746/outlook-auto-register/blob/main/service/account/graph_mail.py)、[config/constants.py](https://github.com/lxf746/outlook-auto-register/blob/main/config/constants.py)

**核心问题**：纯 HTTP（无浏览器）批量注册 outlook.com/hotmail.com，串起 PX 打码 → CreateAccount → proofs 绑恢复邮箱 → Graph 读信验收 → 代理池/号池/保活的一整条工程链。

### 3.1 注册流程（`OUTLOOK_PRECREATE_FLOW=z_style` 默认）

| # | 方法 | URL | 关键字段 |
|---|---|---|---|
| 1 | GET | `https://account.microsoft.com/` | 解析 `var areaConfig=JSON.stringify({...})` 取 `createAccountUrl`（→ `signup.live.com/signup?...`） |
| 2 | GET | `createAccountUrl` | 解析 `var ServerData={...}`：`apiCanary`、`sUnauthSessionID`（=uaid）、`hpgid`、`iScenarioId`（=scid）、`urlRiskInitialize`、`urlRiskVerify`、`oCaptchaInfo.urlDfp`、`sHumanAppId`、`urlLogin`/`sru` |
| 2' | GET | legacy：`https://login.live.com/oauth20_authorize.srf?client_id=9199bf20-a13f-4107-85dc-02114787ef48&cobrandid=ab0455a0-8d03-46b9-b18b-df2f57b9e44c&response_type=code&redirect_uri=https://outlook.live.com/mail/&scope=...&code_challenge=S256` | PKCE；从登录页 HTML 正则抓 `https://signup.live.com/signup...` |
| 3 | POST | `https://signup.live.com/API/EvaluateExperimentAssignments` | `{"clientExperiments":[{parallax,control,treatments}...]}` → 新 `apiCanary` + `telemetryContext` |
| 4 | POST | `https://signup.live.com/API/CheckAvailableSigninNames?<signup_query>` | `{"includeSuggestions":true,"signInName":<email>,"uiflvr":1001,"scid","uaid","hpgid"}` |
| 5 | POST | `https://login.microsoftonline.com/9188040d-6c67-4c5b-b112-36a304b66dad/api/v1.0/risk/initialize` | `{"continuationToken":""}`（**必须空串，传 null 会 400**）→ `continuationToken` + `humanSensorUrl` |
| 6 | POST | 同域 `/risk/verify` #1 | `{continuationToken, riskProviderMetadata:[{...px...}], msaCreateSignature:{memberName,siteId,uiFlavor:"Web",birthdate,firstName,lastName,countryCode,deviceDetails:{isRdm:false}}}` → `state=continue` 或 `riskChallengeRequired`（带 `challengeMetadata.uuid/vid`） |
| 7 | POST | `/risk/verify` #2 | `{continuationToken, challengeSolution, riskProviderMetadata}` |
| 8 | POST | `https://signup.live.com/API/CreateAccount?<signup_query>` | `BirthDate`、`CheckAvailStateMap`、`Country`、`FirstName`/`LastName`、`MemberName`（邮箱）、`Password`、`RequestTimeStamp`、`SignupReturnUrl`、`IsOptOutEmail*`、`SuggestedAccountType:"EASI"`、`LW:1`、`MemberNameChangeCount/AvailableCount/UnavailableCount`、`ContinuationToken`、`uiflvr/scid/uaid/hpgid` |
| 9 | GET/POST | `https://login.live.com/oauth20_authorize.srf`（slt 登录） | 拿 code → `login.microsoftonline.com/common/oauth2/v2.0/token` |
| 10 | POST | proofs：外部 IMAP 恢复邮箱池 或 CF catch-all 收 OTT | `OUTLOOK_SKIP_PROOFS=1` 才允许 cancel 跳过（默认禁止） |
| 11 | POST | `https://login.microsoftonline.com/common/oauth2/v2.0/token` | `grant_type=refresh_token`、`client_id=9e5f94bc-e8a4-4e73-b8be-63364c29d753`（Thunderbird 公共客户端）、`redirect_uri=https://login.microsoftonline.com/common/oauth2/nativeclient`、`scope=GRAPH_MAIL_SCOPE` |
| 12 | GET | `https://graph.microsoft.com/v1.0/me/messages?$top=1&$select=subject` 或 `https://outlook.office.com/api/v2.0/me/messages` | 产出前验收「能不能读信」 |

Scope 三套（决定号能不能读信）：`GRAPH_MAIL_SCOPE`（Mail.ReadWrite/Mail.Send/User.Read）、`OUTLOOK_REST_SCOPE`、`THUNDERBIRD_MAIL_SCOPE`（IMAP/POP/SMTP + EWS + Mail.Read + Mail.Send，**同意时授权**才有效，事后 refresh 补不上）。

### 3.2 人机（PerimeterX，非 Turnstile）

- PX appId `PXzC5j78di`，collector `https://collector-pxzc5j78di.hsprotect.net`（`/api/v2/msft/beacon`、`/assets/js/bundle`）；挑战资源 `captcha.hsprotect.net/{appId}/captcha.js?a=c&m=0&u={uuid}&v={vid}`、`stk.hsprotect.net/ns?c={uuid}`、`df.cfp.microsoft.com/Clear.HTML?session_id={uuid}`、`fpt.live.com/Images/Clear.PNG?session_id={uuid}`。
- 打码：`captcha.run`（`https://apicn.captcha.run`，`Authorization: Bearer <key>`）
  - **同一 taskId 两步**：`POST /v2/tasks/`（`captchaType:"PxCaptcha2"`, `uaid/uuid/vid/appId/websiteURL/challengeUrl/userAgent/cookies/_px3/_pxde/_pxvid/pxcts/proxy`）→ `GET /v2/tasks/{id}?captchaType=silent`（verify#1 用）→ `GET /v2/tasks/{id}?captchaType=press`（verify#2 用，**必须带与注册同一代理**，否则 token 与微软会话 IP 不一致，扣费但不认）
  - 成功判据：返回 `px3` 且含 `:1000:` 段
- 后备链：`EzCaptcha`（`PxInvisibleCaptcha` / `PxCaptcha`）、`CapSolver`、`offcaptcha`（`https://api.offcaptcha.com/v1`，PX invisible + press-and-hold，softID 内置 `641b6196-5a20-4af4-be86-525f768282a3`）、本地 SwiftShader PX solver。

### 3.3 代理 / 指纹 / 反检测

- SQLite 代理池：`preflight_proxy` + `probe_exit_stability`；**必须 sticky**，代理串要带 `{sid}` 占位符（`host:port:user:pass-US-{sid}`），每个号展开唯一 sid 会话；缺 `{sid}` 引擎直接警告（同 IP 批量 = 最强封号信号）。
- 出口国家 ↔ `country` ↔ `mkt/lc` 联动（`locale_for_country`，US → `EN-US`/1033）。
- 节奏：并发默认 2（1 最稳），相邻账号 `OUTLOOK_REG_JITTER_MIN/MAX` 默认 3–8s，单 IP 每天 ≤2 个号。
- 无浏览器、无 JS 指纹：靠 `OutlookHttpSession` 统一 UA/Origin/Cookie/`apiCanary`/`telemetryContext` 续接。

### 3.4 依赖

`requests`, `python-dotenv`, `fastapi>=0.115`, `uvicorn>=0.30`, `playwright>=1.49`（仅 Roxy 可选路径）。GPL-3.0。

### 3.5 可搬模块

| 模块 | 功能 | 接口 |
|---|---|---|
| `common/msa_api.py` | MSA 纯协议封装 | `risk_initialize(http,ctx,"")`、`risk_verify(...,risk_provider_metadata,challenge_solution,msa_create_signature)`、`check_available_signin_name`、`create_account` |
| `service/registration/bootstrap_service.py` | 从页面 HTML 抽 ServerData/canary/risk URL | `bootstrap_account_session(http,mkt,lc) -> SignupSession` |
| `service/captcha/captcha_service.py` | PX 打码统一入口（多平台链） | `create_captcha_run_task(ctx)`、`poll_captcha_run_token(task,"silent"|"press")`、`solve_perimeterx(ctx,prefer_mode)` |
| `service/account/graph_mail.py` | token 刷新 + 三协议读信 + 可读性自检 | `refresh_token_for(rt,scope,client_id)`、`verify_mail_readable(rt)`、`probe_token`、`wait_for_code` |
| `scripts/keepalive.py` / `replenish_pool.py` | 号池保活与回补（闭环自持） | CLI `--file --concurrency --proxy --inplace` |

### 3.6 失败模式

`AADSTS7005106 riskBlock`（IP 被拦，换 IP 重试）；verify#2 press 未过；`OUTLOOK_SKIP_PROOFS=1` 跳过 proofs 高封号；新号 IMAP/POP 默认关闭（`User is authenticated but not connected`，`SetConsumerMailbox` 返回 412），所以必须走 Graph/REST；频繁 refresh / 反复 XOAUTH2 形成机器特征；注册后立刻猛用触发二次验证。

---

## 4. Adobe Firefly

原文：[Firefly API Overview](https://developer.adobe.com/firefly-services/docs/firefly-api/)、[Authentication（IMS）](https://developer.adobe.com/firefly-services/docs/firefly-api/getting-started/)、[Generate Image 教程](https://developer.adobe.com/firefly-services/docs/firefly-api/guides/how-tos/firefly-generate-image-api-tutorial)、[Developer Console](https://developer.adobe.com/firefly-services/docs/firefly-api/getting-started/dev-console/)、[Firefly 套餐 FAQ](https://www.adobe.com/cc-shared/fragments/products/firefly/plans/faq)、[套餐对比表](https://www.adobe.com/cc-shared/fragments/products/firefly/plans/individuals/compare-plans)

| 项 | 结论 |
|---|---|
| 公开 API | 有：**Firefly API / Firefly Services**，`POST https://firefly-api.adobe.io/v3/images/generate`（还有 Custom Models、Object Composite/Adaptive/Precise Composite、Upscale、Image5 模型） |
| 申请 | Adobe Developer Console 建项目 → 添加 **Firefly API OAuth Server-to-Server** 凭据 → 取 Client ID / Secret（企业/付费权益，走 Adobe 代表或 Console entitlement） |
| 鉴权 | `POST https://ims-na1.adobelogin.com/ims/token/v3`，`grant_type=client_credentials`，`scope=openid,AdobeID,session,additional_info,read_organizations,firefly_api,ff_apis` → `{access_token, expires_in:86399}`（24h）。调用时 **两个头**：`x-api-key: <client_id>` + `Authorization: Bearer <ims token>` |
| 请求体样例 | `{prompt, size:{width:2688,height:1536}, promptBiasingLocaleCode:"en-US", style:{presets:["doodle_drawing","scribble_texture"]}}` |
| 免费额度（网页版） | 免费计划是「**Free daily generations（每日有限次生成）**」，不是每月 credits；付费档 Standard / Pro / Pro Plus / Premium 才给月度 generative credits，且**所有付费档含无限标准图/矢量生成**，credits 只烧视频/音频/合作方模型。具体数字在页面里是 `{{number-gen-credits-ff-*}}` 模板变量由前端注入，静态抓取拿不到（需登录页读或 Console 看配额） |
| 水印 | 文档/FAQ 口径为输出带 **Content Credentials（C2PA 溯源）**，Firefly 模型本身不叠可见水印；免费档的限制是每日次数 + 并发生成数（对比表：Free=1 并发，Standard=2，Pro=4，Pro Plus=6） |
| 白嫖入口 | ① `firefly.adobe.com` 免费计划（每日额度、1 并发、部分模型限量）② Adobe Express 内嵌 Firefly ③ Firefly 移动端。**API 无免费档**：文档只给 S2S 凭据路径，配额绑组织权益 |
| 能否做反代线 | **官方 API 侧：不能。** 原因：只有 `client_credentials`（S2S）一种鉴权，没有用户态 OAuth，凭据 = 组织级 client_id/secret + 付费 entitlement；一个凭据池 = 一个组织的额度，且有审计，注册机产不出这种凭据。<br>**网页版侧：技术上可以，但要逆向。** 需要拿到 `firefly.adobe.com` 的 Adobe IMS 用户 access_token（24h）+ 前端 web 端自带的 `x-api-key`，再打内部 v3 生成端点（端点与 key 需实抓 HAR 确认）。凭据形态 = `{adobe_id, ims_refresh_token 或 cookie, web_api_key}`；额度 = 每账号每日免费生成数 + 并发 1，所以必须一号一代理、按日轮换。 |

---

## 5. Kilo Code

原文：[kilo.ai](https://kilo.ai/)、[AI Gateway 概览](https://kilo.ai/docs/gateway)、[Gateway 鉴权](https://kilo.ai/docs/gateway/authentication)、[API Reference](https://kilo.ai/docs/gateway/api-reference)、[注册/登录方式](https://kilo.ai/docs/getting-started/setup-authentication)、[免费用法](https://kilo.ai/docs/getting-started/using-kilo-for-free)、[Pricing](https://kilo.ai/pricing)、[加额度](https://kilo.ai/docs/getting-started/adding-credits)。注：`kilocode.ai` 已 302 到 `kilo.ai`（已被 Anaconda 收购）。

| 项 | 结论 |
|---|---|
| 托管服务 | `https://ai-gateway.kilo.ai/api/v1`（旧域 `kilocode.ai` 跳转），**OpenAI 兼容**：`POST /chat/completions`、`GET /models`、`GET /providers`（无需鉴权）、FIM completions；请求体字段与 OpenAI 一致（`model/messages/stream/max_tokens/temperature/tools/response_format` 等），20MB 体积上限 |
| 鉴权 | `Authorization: Bearer <api_key>`，**api key 是绑账号的 JWT**，在 `app.kilo.ai` → Your Profile（个人账号，非组织）页面底部复制；组织请求加 `X-KiloCode-OrganizationId`（15 分钟有效期）；可选 `X-KiloCode-TaskId`、`X-KiloCode-Version`、`x-kilocode-mode` |
| 免费额度 | ① **匿名**可打 `:free` 模型（model id 带 `:free`，如 `minimax/minimax-m2.1:free`、`z-ai/glm-5:free`），按 IP 限 **200 请求/小时**；② 登录后 `kilo-auto/free`（Auto Free）路由到免费模型；③ 新账号有「initial free Kilo Credits」（文档只说用完可加，数量未公开）；④ BYOK 完全不计费（Kilo 侧 cost=$0） |
| 注册方式 | `app.kilo.ai` 注册/登录：邮箱、ChatGPT、Claude、Google、Apple、GitHub、GitLab、Discord、LinkedIn、Anaconda、企业 SSO（OIDC/SCIM）；首次进扩展会引导浏览器 OAuth |
| 计费 | 平台 $0；Kilo Gateway 按 provider 原价（无加价）；Kilo Pass $19/月起（最高 +50% 赠送额度）；充值时 5% 手续费；paid credits 1 年过期 |
| 能否做 注册机+号池+反代 | **可以，是目前四个目标里最干净的。** 已具备：OpenAI 兼容端点 + JWT bearer + 多 OAuth 注册入口 + 明确错误码（401/402/403/429）+ 免费模型层。<br>缺的三块：① 注册/登录环节的邮箱验证与验证码策略未知（需实抓 `app.kilo.ai` 的 sign-in/sign-up 回调，OAuth 走第三方时基本无验证码）；② **额度查询接口未公开**（`app.kilo.ai/api/docs` 是 Analytics API，余额/credits 端点要抓控制台）；③ JWT 有效期与刷新/吊销策略未知（401 即换号即可兜底）。<br>号池结构建议：`{email, provider(google/github/email), api_key_jwt, credits, created_at, status}`；反代侧按 402/403/429 自动换号，`:free` 模型可先走匿名池压成本。 |

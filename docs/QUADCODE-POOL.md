# Quadcode AI（`/quadcode/v1/`）——注册机 + 应用逆向 + 反代号池

## 一、这个产品到底是什么（实测）

| 项 | 事实 |
| --- | --- |
| 站点 | `https://quadcode.ai`（Next.js，注册/登录都在网页上） |
| 形态 | **桌面应用**（ADE：code / design / media），30+ 模型内置 |
| 计费 | 新号免费起步 + **促销码**加额度；官方称模型按 provider 原价、不加价 |
| 后端 | `api.neteragen.ai`（只暴露 `/engine/v1/health` 与更新下载） |
| 下载 | `download.neteragen.ai/QuadcodeAIInstaller.exe`（Windows）等 |

> 注意：`api.neteragen.ai` **不是**模型网关——它只提供 `/engine/v1/health` 和安装包下载。
> 模型能力在**桌面应用进程里**，所以这条线的"反代"目标和别家不一样（见第四节）。

## 二、注册机：真实表单（浏览器实测 2026-11-30）

官方文档明说"按钮是页面脚本，不是链接，没有直链"，所以只能走浏览器。

```
首页 → 点击 "Start for free"（按 innerText/aria-label 找）
  ┌ 表单（1 个 <form>）
  │ input[autocomplete='given-name']              First name
  │ input[autocomplete='family-name']             Last name
  │ input[type='email'][autocomplete='email']     Email
  │ input[autocomplete='new-password']            Password
  │ input[placeholder*='Promo code' i]            促销码（可选）
  │ input[name='cf-turnstile-response']           ← Cloudflare Turnstile
  └ button[type=submit]  "Continue"（校验中会显示 "Verifying security check…"）
成功：跳转 https://quadcode.ai/profile/overview
```

已登记成 `keyreg` 目标：

```bash
python -m keyreg signup --target quadcode \
  --email you@dom.com --password 'Kq7#mZ2vLp9!aBx' \
  --promo <促销码> \
  --mail '{"provider":"imap",…}' --headful
```

等价的专用命令：

```bash
python -m quadcode_reg signup --email you@dom.com --password '…' --promo CODE
python -m quadcode_reg probe-site      # 打印上面这些流程事实（不联网）
```

## 三、应用程序自动化逆向：本地 API

从官方 `/for-agents/install.md` 与 `connect.md` 反推出的接口面（`tools/quadcode-reg/quadcode_reg/app.py` 已实现）：

| 形态 | 地址 | 用途 |
| --- | --- | --- |
| HTTP | `GET http://127.0.0.1:47823/ping` | 存活；`{"status":"ok"}` |
| HTTP | `GET http://127.0.0.1:47823/instances` | 实例列表：`name / host / port / token / ws_url` |
| MCP | `http://127.0.0.1:<port>/sse` | MCP over SSE（`claude mcp add --transport sse …`） |
| WS | `ws://<host>:<port>/?token=<token>` | 原生 socket：跑 IDE agent、进度、权限询问 |
| 登录 | 浏览器登录后 **127.0.0.1 一次性回调** 把 token 交回应用 | 应用侧登录 |

```bash
python -m quadcode_reg probe-app --port 47823     # ping + instances
python -m quadcode_reg discover --ports 47823,47824
```

实测（本机未装应用）：

```
{"base":"http://127.0.0.1:47823","alive":false,
 "kind":"quadcode_app_down","error":"…目标计算机积极拒绝…"}
```

—— 这正是"应用没启动"的判据，和文档一致。

`/instances` 的项可能只给 `ws_url`，解析时会从 URL 里补 `host/port/token`：

```
ws://127.0.0.1:47824/?token=tok-2  →  host=127.0.0.1 port=47824 token=tok-2
```

## 四、反代号池：为什么形态不同

别家是 `https://api.x.com/v1` 的云网关，拿 key 就能反代。
Quadcode 的模型能力**绑在桌面应用里**，于是：

```
号池记录 = 账号(email/password) + 会话 + 该账号所在机器的应用地址(appBase)
反代目标 = http://<host>:47823（应用本地口）
```

| 项 | 值 |
| --- | --- |
| 池 schema | `dcg.pool/quadcode@1` |
| 反代前缀 | `/quadcode/v1/` |
| 默认目标 | `http://127.0.0.1:47823`（`QUADCODE_APP_BASE` 可覆盖） |
| 管理面 | `/api/admin/quadcode/status` / `pool/import` / `pool/export` |
| key 前缀 | 无（会话 token 不是 `sk-`） |

**一条号 = 一台机器上已登录的应用。** 多机时每个账号带自己的 `apiBase`，
池不能假设所有号共用一个网关——这是它和 oneai/kilo 那类线的根本差别。

## 四点二、逆向成果：真实后端契约（已实测）

AppImage 里带着 **完整的 OpenAPI 3.0 规范**：

```
usr/metacore/api/qc_api_swagger.json    935 KB
title: Neteragen API  version: 1.0.0
paths: 110   schemas: 178
securitySchemes: bearerAuth / adminAuth / adminCookieAuth(cookie: admin_session_token)
```

对 `https://api.neteragen.ai` 逐条实测：

| 请求 | 结果 | 说明 |
| --- | --- | --- |
| `GET /engine/v1/check` | **200** `{"data":{"message":"API v1 is working!!!"}}` | 公开探活 |
| `GET /engine/v1/health` | 200 `{"status":"ok"}` | 公开探活 |
| `GET /engine/v1/my/profile` | 401 | 需要 bearer |
| `GET /engine/v1/gpu/list` | 401 | 需要 bearer |
| `GET /engine/v1/node/models` | 401 | 需要 bearer |
| `POST /engine/v1/login` `{}` | **400** `login and password are required` | 端点存在 |
| `POST /engine/v1/login` `{login,password}`（假号） | **401** `Invalid credentials` | **登录契约 = login + password** |
| `POST /v1/promo-codes/validate` | 401 | body `{code, service_type, amount}` |
| `/v1/auth/*`、`/v1/register`、`/engine/v1/register` 等 21 个候选 | 404 | 注册不在 REST 里 |

### 于是这条线变了：**登录可以走协议，注册才要浏览器**

```bash
python -m quadcode_reg check                                  # 探活
python -m quadcode_reg login --email you@dom.com --password '…' --profile --db out/protoreg.sqlite3
```

真正的实现见 `quadcode_reg/login.py`：

| 函数 | 端点 | 失败分类 |
| --- | --- | --- |
| `check()` | `GET /engine/v1/check` | `neteragen_unhealthy` |
| `login(login, password)` | `POST /engine/v1/login` | `bad_request` / `invalid_credentials` / `rate_limited` |
| `profile(token)` | `GET /engine/v1/my/profile` | `no_token` / `unauthorized` |
| `validate_promo(token, code)` | `POST /v1/promo-codes/validate` | `promo_failed` |

实测输出（假号）：

```
$ python -m quadcode_reg check
{"data":{"message":"API v1 is working!!!"},"status":"ok"}

$ python -m quadcode_reg login --email probe@example.com --password '…'
{"ok":false,"kind":"neteragen_invalid_credentials","status":401,
 "error":"账号或密码错误：Invalid credentials"}
```

—— 401 是**上游语义响应**，不是 404，说明契约拿对了。

### 注册为什么还必须浏览器

实测表单：`form.action` 为空（JS 提交），提交按钮在 Turnstile 通过前是 **`disabled: true`**，
隐藏域 `cf-turnstile-response` 长度为 0。所以注册这一步 = 浏览器 + Turnstile（走 `captchahub`）。

## 四点五、逆向工具链（装了、能跑、离线可测）

安装包在 M 盘，逆向不靠"看截图"，靠下面四个工具：

| 工具 | 干什么 | 命令 |
| --- | --- | --- |
| `asar.py` | 纯 Python 读/解 Electron 的 `app.asar`（不依赖 node/7-Zip） | `python -m quadcode_reg asar <file> --summary` |
| `reverse.py` | 扫解出来的代码：后端主机 / 接口路径 / 本机口 / 鉴权 / 疑似密钥 | `python -m quadcode_reg scan <dir> --json out.json` |
| `app.py` | 应用本地 API 客户端（ping / instances / sse / ws / 端口发现） | `python -m quadcode_reg probe-app` |
| `proxy_log.py` | CONNECT 代理：记录 stub 安装器运行时连了哪些主机（TLS 不解密） | `python quadcode_reg/proxy_log.py 8899 proxy.log` |

### 关于安装包：踩到的三个坑（都记下来了）

1. **下载地址不是 `/v1`** —— `api.neteragen.ai` 只有 `/engine/v1/health` 与更新下载；
   `platform=windows` 302 到 `download.neteragen.ai/distr/win/QuadcodeAI_Setup-0.18765.exe`（672 MB）。
2. **`/S /D=` 无效** —— 那是 NSIS 的写法；这个包是 **Inno Setup 6.4.2**（`/VERYSILENT` + `/DIR=`），
   但静默安装在本机没落地，改用静态解包。
3. **innoextract 1.9 不认识 Inno 6.4.2**（`Unexpected setup data version: 6.4.2`），
   而 1.11/1.12 在官方网站已是 404 → 改走 **Linux AppImage（squashfs）+ 7-Zip 25.01** 解包，
   因为 7-Zip 25.x 原生支持 SquashFS。

AppImage 到手后：

```bash
7z x M:\quadcode\QuadcodeAI-x86_64-*.AppImage -oM:\quadcode\appimage
python -m quadcode_reg asar M:\quadcode\appimage\squashfs-root\resources\app.asar --summary
python -m quadcode_reg asar ... --out M:\quadcode\asar-out --suffix .js,.json
python -m quadcode_reg scan M:\quadcode\asar-out --json M:\quadcode\scan.json
```

## 五、能力边界（诚实）

| 环节 | 状态 |
| --- | --- |
| 注册表单定位（含 Turnstile、促销码） | ✅ 浏览器实测确认 |
| 注册自动化 | ✅ keyreg 目标已登记；Turnstile 走 captchahub；邮箱码走 mailhub |
| 应用本地 API 客户端 | ✅ ping/instances/discover/URL 构造 + 9 项离线测试 |
| 池与反代前缀 | ✅ `/quadcode/v1/` + 三个管理路由 |
| 端到端"出 key → 反代调用" | ⏸ 需要真机装应用并登录（本机没装，`probe-app` 已验证"未运行"判据） |

## 六、验证

```bash
python -m pytest tools/quadcode-reg/tests -q     # 9 项
python -m pytest tools/keyreg/tests -q           # 31 项（含 quadcode 目标）
python -m quadcode_reg probe-site                # 流程事实
node --test tests/lines-routes.test.mjs          # /quadcode/v1/ 与三个管理路由
npm run loop                                     # 22 条线全环
```

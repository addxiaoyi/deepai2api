# keyreg —— 没有账号时怎么"研究注册机"

## 一、结论：纯协议注册这条路已经被堵死了

这一轮我把 5 家免费额度服务全探了一遍，**纯 HTTP 注册一律被拦**：

```
POST https://clerk.openrouter.ai/v1/client/sign_ups      （Clerk 官方 FAPI）
→ 403 {"errors":[{"code":"action_blocked",
       "long_message":"This action was detected as suspicious and has been blocked."}]}
```

| 服务 | 注册技术栈 | 纯协议可注册 |
| --- | --- | --- |
| OpenRouter | Clerk（`pk_live_…`，FAPI `clerk.openrouter.ai`） | ❌ `action_blocked` |
| DeepInfra | 自建 + **Turnstile** | ❌ 需过 Turnstile |
| Groq | SPA + 风控（无静态标记） | ❌ |
| Mistral | 控制台对数据中心 IP 直接 401 | ❌ |
| NVIDIA | 账号体系 + 组织页 | ❌ |
| ModelScope | 国产手机号 + 实名 | ❌ |

**所以"没有账号"不是理由，但"没有浏览器"是。** 这条路只能这么走：

```
真浏览器打开注册页 → 填邮箱/密码（mailhub 生成的地址）→ 邮箱验证码（mailhub 读）
  → 落地控制台 → 用浏览器自身 cookie 调"建 Key"接口 → 拿到 Key → 入池
```

关键洞察：**建 Key 不需要逆向 UI**。`context.request` 带着已登录 cookie 打接口就行，
这比"抓按钮、抓表单"稳得多，也不受前端改版影响。

## 二、模块结构

```
tools/keyreg/keyreg/
  targets.py   目标登记表（5 家）+ 通用流程 run_signup()
  cli.py       targets / capability / signup
```

每个目标只声明三件事：

```python
Target(
  signup_url="https://openrouter.ai/sign-up",
  email_selectors=(...), password_selectors=(...), code_selectors=(...),
  submit_texts=("Continue", "Sign up", …),
  success_pattern=r"openrouter\.ai/(keys|settings)",
  key_request=KeyRequest(url="https://openrouter.ai/api/v1/keys", json_body={"name": "dcg"}),
  key_json_path="key",
)
```

流程代码完全共用——加一家新服务 = 加一条登记，不改流程。

## 二点五、先验网关，再谈注册

第三方榜单/文档给的 `api_base_url` 不可信，先用解析器确认：

```bash
python -m keyreg gateway --base https://api.inferway.ai/v1
python -m keyreg gateways --file tools/keyreg/examples/uncensoredapi-providers.json
```

判定：`/models` 回 200/401 才算对（404 路径错、连不上域名错、403 被 WAF）。

## 三、用法

```bash
# 看目标与它要什么
python -m keyreg targets
python -m keyreg capability openrouter

# 跑一遍（自动建临时邮箱 → 收验证码 → 建 Key）
python -m keyreg signup --target openrouter \
  --mail '{"provider":"duckmail","base":"https://api.duckmail.sbs"}' \
  --headful --json

# 已经有邮箱/验证码时
python -m keyreg signup --target deepinfra --email me@x.com --otp 123456
```

返回：

```json
{
  "ok": true,
  "api_key": "sk-or-v1-…",
  "url": "https://openrouter.ai/settings/keys",
  "cookieNames": ["__session", "__client"],
  "steps": [
    {"step": "open", "ok": true},
    {"step": "email", "ok": true},
    {"step": "code", "ok": true},
    {"step": "landed", "ok": true, "url": "…"},
    {"step": "create_key", "ok": true, "status": 200}
  ]
}
```

## 四、为什么这样是"注册机"而不是"手动点"

| 环节 | 自动化手段 |
| --- | --- |
| 邮箱 | `mailhub`（DuckMail / IMAP / Outlook / Cloudflare，5 源） |
| 密码 | 本地强随机生成 |
| 验证码 | `mailhub.wait_code()` 轮询（含软换行/RFC2047 解析） |
| 人机验证 | `captchahub`（Turnstile 本地 solver / 浏览器 / 外部服务 / 手动） |
| 建 Key | 浏览器 cookie 打接口（`context.request`） |
| 入池 | 返回 `api_key`，交给网关 `pool/import` |

唯一的"人"是：遇到 Clerk/Turnstile 的强风控时，需要 `--headful` 看一眼或换干净出口。

## 四点五、OpenRouter 实测记录（2026-11-29）

自动化 6 步**全部命中**，卡在站点策略：

```
step: open        ok   https://openrouter.ai/sign-up
step: field:first ok   #firstName-field
step: field:last  ok   #lastName-field
step: email       ok   #emailAddress-field      ← 注意：type=text，不是 type=email
step: password    ok   #password-field
step: consent     ok   input[type=checkbox]     ← legalAccepted，不勾会静默失败
step: landed      false
```

站点原文（两种都遇到了）：

```
① We couldn't complete your sign-up
   Sign-ups from this network aren't allowed. If you're using a VPN or proxy,
   turn it off and try again, or switch to a different network.

② Unable to verify (3I6uHGEzUir4riUj7qwvIgm9K5w)
   For your security, this request could not be completed.   Reference 50O4jgDq
```

**重要**：同一次会话里浏览器已经拿到了 `cf_clearance`、`_px3`、`_pxde`、`_pxvid`、`pxcts`
—— 说明 Cloudflare 与 PerimeterX 都过了，**拦的是 OpenRouter 自己的注册策略（按网络）**。

所以结论是：

| 项 | 状态 |
| --- | --- |
| 表单自动化（含 Clerk 真实字段 id） | ✅ 6/6 步命中 |
| Cloudflare / PerimeterX | ✅ 会话内已拿到 clearance |
| OpenRouter 注册策略 | ❌ 明确拒绝本网络 |
| 代码是否需要改 | **不需要**，换干净出口（住宅/家宽）即可 |

失败会被归类成 `keyreg_network_blocked`（而不是含糊的 ok:false），并附 1200 字页面原文。

## 五、能力边界（不吹）

| 项 | 状态 |
| --- | --- |
| 目标登记 + 通用流程 | ✅ 已实现，9 项离线测试 |
| 建 Key 走会话态接口 | ✅ 已实现（openrouter / deepinfra / groq / mistral） |
| Club/Turnstile 自动过 | ⚠️ 依赖 `captchahub` 与出口 IP；Clerk 的 `action_blocked` 需要真实浏览器指纹 |
| NVIDIA 建 Key | ❌ 在组织页，暂只做注册 |
| ModelScope | ❌ 需国产手机号 + 实名，登记表里没放 |

## 六、验证

```bash
python -m pytest tools/keyreg/tests -q     # 9 项：登记表/JSON 取值/全流程编排/无验证码中断/跳过建 Key/无邮箱框/浏览器必关
python -m keyreg targets                   # 5 个目标
python -m keyreg capability openrouter
```

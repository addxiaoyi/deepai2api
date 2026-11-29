# Apple ID → DeepAI（`social_login_required` 的第二条解法）

DeepAI 只对 **Google / Apple 登录**的账号开放；邮箱注册的号一律：

```json
{"detail": "social_login_required"}
```

`docs/DEEPAI-GOOGLE.md` 走 Google。这条线走 **Apple ID（icloud）**，用同一套
`desktop_auth`（loopback + PKCE）流程拿 `api_key`。

## 一、流程

```
GET  https://deepai.org/deepai_code/desktop_auth/?state=&port=&code_challenge=…
  → 点 "Continue with Apple"（开弹窗）
  → appleid.apple.com 登录：邮箱 + 密码 + 6 位 2FA
  → 授权回调 https://api.deepai.org/accounts/apple/login/callback/
  → 302 到 http://127.0.0.1:<port>/?code=<code>
POST https://deepai.org/deepai_code/desktop_auth/exchange/  {code, code_verifier}
  → {"api_key": "…"}          ← 直接可用于 /v1 反代
```

分工与 Google 路线一致：**浏览器只负责登录拿 code，换 Key 走协议层**（快、可重试）。

## 二、2FA 不需要 2fa.fun

`tools/apple-reg/apple_reg/totp.py` 是纯标准库的 RFC 6238 实现（20 行），
用官方测试向量锁死：

```
t=59         94287082 ✓      t=1111111109  07081804 ✓
t=1111111111 14050471 ✓      t=1234567890  89005924 ✓
t=2000000000 69279037 ✓      t=20000000000 65353130 ✓
```

```bash
python -m apple_reg totp --account you@icloud.com --accounts-file apple-accounts.txt
# {"ok": true, "code": "894937", "remaining": 10}
```

`wait_fresh()` 会等到"剩余寿命 ≥6 秒"再给码，避免提交途中过期。

## 三、账号格式

商家导出的一行（四连字符分隔）：

```
probe.user@icloud.com----EXAMPLE-PASSWORD-1----JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP
        email                        password                  TOTP secret
```

`accounts.py` 也认 `:` / 制表 / 竖线 / 逗号，并且**自动区分密码与 base32 secret**
（密码里几乎不会出现全大写 A-Z2-7 的 16+ 位串），所以字段顺序错位也能解析。

## 四、两条路：自动化 + 保底

| 路径 | 命令 | 说明 |
| --- | --- | --- |
| 只入池 | `apple_reg add --accounts-file …` | 先把号记进池（`status=pending`），不登录 |
| 全自动 | `apple_reg run --from-store` | Camoufox 登录 Apple → 换 Key → 入池 |
| **保底** | `apple_reg import --api-key …` / `--code … --verifier …` | 人工登录一次（30 秒）拿到 code 或 key，直接入池 |
| 回推网关 | `run`/`import` 带 `--push-url --push-token`，或 `apple_reg push` | 写入 DeepAI 账号池，反代立刻可用 |

保底路径很重要：Apple 登录页有 **客户端 SRP + 反自动化**（实测弹窗停在表单、
不发出 `signin/complete`），headless 下可能过不去。`import` 让"自动化卡住"不挡住整条线。

## 五、网关 / 面板

```
POST /api/admin/register/social   {provider:"apple", accounts:[…], headless?}
GET  /api/admin/register/social/status
```

- 账号不进命令行：控制器写 `data/apple/accounts-*.txt`（0600）再交给 worker。
- 面板：`Pools` 页底部「DeepAI · 社交登录路线」卡片，**登录方式下拉**切 Google / Apple，
  Apple 时提示 `email----password----TOTP` 格式。

## 六、失败分类（批量决策）

| kind | 含义 | 处理 |
| --- | --- | --- |
| `apple_login_failed` | 密码错 / 表单没提交成功 | 该号作废或走 `import` |
| `apple_2fa_required` | 要 6 位码但号里没 secret | 补 `totp_secret` |
| `apple_disabled` | Apple ID 被停用 | 弃号 |
| `apple_blocked` | 尝试过多 / 设备验证 | 换出口，暂停该号 |
| `apple_code_missing` | 登录过了但没拿到 code | 看 `out/apple/diag-*.json` 现场 |

诊断会写 `out/apple/diag-<ts>.json`（pageUrl / popupUrl / 请求轨迹 / 页面文本），
调选择器不用再靠猜。

## 六点五、实测结论：自动化链路已通，卡在账号被锁

headed 模式攻坚结果（2026-11-27，真机）：

```
click Apple            ✅ 弹窗打开
填邮箱 + 密码（真实键入） ✅ 两个字段命中 #account_name_text_field / #password_text_field
提交（坐标 mouse.click）  ✅ 触发 signin/complete
Apple 返回               403 {"serviceErrors":[{"code":"-20209",
                              "message":"This Apple Account has been locked for security reasons."}]}
DeepAI 回调              401 Social Network Login Failure（Apple 失败的下游结果）
```

**所以自动化本身没有技术障碍**，之前的"停在表单"是 `locator.click` 被容器吞掉 ——
改成**按坐标 `mouse.click`** 后就正常提交了，headless 也一样。

真正的阻塞是：**这个 Apple ID 已被 Apple 锁定（-20209）**，需要去
<https://iforgot.apple.com> 解锁（或用商家提供的解锁流程），之后重跑即可。

### 为此加的工程能力

| 能力 | 说明 |
| --- | --- |
| `_click_by_rect()` | 坐标点击兜底，解决 locator.click 被容器吞掉 |
| `parse_service_errors()` | 解析 Apple 的 `serviceErrors[]`（比页面文案准） |
| `classify_service_errors()` | `-20209`→`apple_locked`、`-22406`→`apple_blocked`、`-20101`→登录失败 |
| `KIND_LOCKED` 进 FATAL | 锁定的号不再无意义重试，批量里直接跳过 |
| 诊断含 serviceErrors | `out/apple/diag-*.json` 里有 Apple 原文，排障不用猜 |

失败信息现在长这样：

```
apple_locked：账号被 Apple 锁定，需要去 https://iforgot.apple.com 解锁后再试
（Apple: -20209 This Apple Account has been locked for security reasons.）诊断 out/apple/diag-….json
```

## 七、验证

```bash
python -m pytest tools/apple-reg/tests -q     # 24 项：TOTP 向量、解析、分步、换 Key、import、落库
node --test tests/deepai-social.test.mjs      # 网关两个入口
```

# iCloud / Apple ID 注册协议（`apple_reg signup`）

目标：**创建新 Apple ID**（而不是登录已有的、可能被锁的号），再走
`desktop_auth` 换 DeepAI Key。这样就不用买号，也不怕 `-20209` 被锁。

## 一、实测到的端点（2026-11-27，`appleid.apple.com`）

只发**空 body** 探活（不建号、无副作用），结果：

| 端点 | 状态 | 判定 |
| --- | --- | --- |
| `POST /account/validate/password` | 403 | ✅ 存在（要会话） |
| `POST /account/complete` | **200 空 body** | ✅ 存在，但**必须先有会话** |
| `POST /account/security/verify/phone` | 401 | ✅ 存在（发短信） |
| `POST /account/security/verify/phone/securitycode` | 401 | ✅ 存在（验短信码） |
| `POST /account/validate/email/address` `/name` `/phone` `/birthday` | 404 | ❌ 我猜的路径不存在 |

另外从 Apple 前端 bundle（`home-*.js` / `authService.js`）里确认到的真实路径：

```
GET/POST /auth/verify/security/key
POST     /account/manage/security/verify/phone
POST     /account/manage/security/verify/phone/securitycode
PUT      /account/security/upgrade/verify/phone
POST     /account/manage/validate/password
POST     /password/validate  /password/update
POST     /reachable/verify/email
POST     /auth/signin  /auth/authorize/signin  /auth/authorize/validate
```

```bash
python -m apple_reg signup --probe     # 随时复验上面这张表
```

## 二、为什么"纯协议"走不到底（诚实结论）

Apple 的创建流程绑了四样东西，缺一样就停：

| 依赖 | 为什么协议层搞不定 |
| --- | --- |
| **会话**（cookie + `scnt`） | `/account/complete` 无会话时返回 **200 空 body**（不是错误，特别容易误判成成功） |
| **机器人评估令牌** | `X-Apple-*` + 前端算出的 payload，纯 HTTP 拼不出来 |
| **邮箱验证码** | 新 Apple ID 要收 6 位码 |
| **手机号 + 短信码**（**强制**） | `verify/phone` 401 说明必须带有效会话；Apple 对同一号码频率限制很严 |

所以本模块的设计是：**协议层做它能做主的步骤，缺的东西精确报出来**，而不是盲发请求把 IP 打脏。

## 三、代码结构

| 文件 | 作用 |
| --- | --- |
| `apple_reg/signup.py` | 会话 warm、`validate/password`、`verify/phone`、`complete`、错误码分类、`capability()` |
| `apple_reg/sms.py` | 短信通道抽象：`manual` / `5sim` / `sms-activate`（拿号 + 等码 + 释放） |
| `apple_reg/cli.py` | `signup` 子命令（含 `--probe`） |

`capability()` 会明确告诉你缺什么：

```bash
$ python -m apple_reg signup --email ada@example.com
{
  "ok": false,
  "capability": {
    "session": false, "botToken": false, "email": true, "phone": false, "sms": false,
    "ready": false,
    "missing": ["浏览器会话（cookie/scnt）", "机器人评估令牌（X-Apple-* / fdcBrowserData）", "手机号", "短信通道（5sim / sms-activate / 手工）"]
  },
  "reason": "缺少运行条件"
}
```

## 四、用法

```bash
# 1) 先看还缺什么（不会发任何请求）
python -m apple_reg signup --email ada@example.com --password 'Xk9#mQ2vLp7!aB'

# 2) 端点探活（只读）
python -m apple_reg signup --probe

# 3) 条件齐了一次跑完
python -m apple_reg signup \
  --email ada@example.com --password 'Xk9#mQ2vLp7!aB' \
  --phone '+15551234567' --sms-provider 5sim --sms-key "$SMS_API_KEY" \
  --cookies '{"scnt":"…","aasp":"…"}' \
  --bot-headers '{"X-Apple-Id-Session-Id":"…"}'
```

跑通后的号再用 `apple_reg run --from-store` 走 DeepAI 登录换 Key
（见 [`APPLE-POOL.md`](APPLE-POOL.md)）。

## 五、错误分类

| kind | 含义 |
| --- | --- |
| `apple_session_missing` | 200/401/403 + 空 body：没有会话（最常见） |
| `apple_bot_blocked` | 机器人评估没过 |
| `apple_rate_limited` | 频率限制（`-22406` / 429） |
| `apple_email_taken` | 邮箱已被占用 |
| `apple_password_rejected` | 密码不合规 |
| `apple_phone_required` | 没给手机号（提前拦，不发请求） |
| `apple_phone_code_required` | 短信码缺失/错误 |
| `apple_email_code_required` | 邮箱验证码缺失 |

## 六、验证

```bash
python -m pytest tools/apple-reg/tests -q     # 44 项（含 signup 16 项、sms 6 项）
python -m apple_reg signup --probe            # 真机确认端点仍在
```

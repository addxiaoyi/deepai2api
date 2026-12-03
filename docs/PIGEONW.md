# Pigeonw：Cloudflare 系打码的备用通道

> 服务：[cloudflare.pigeonw.com](https://cloudflare.pigeonw.com/)
> 定位：**备用**。本地 OhMyCaptcha 过不去时才轮到它，按成功计费。

## 一、为什么需要它

OhMyCaptcha 是本地服务，免费、不出网，但有两类场景过不去：

| 场景 | 本地能过吗 | 说明 |
| --- | --- | --- |
| 普通 Turnstile | ✅ | Playwright 就够 |
| hCaptcha / reCAPTCHA v2 | ✅ | Playwright 就够 |
| **整页 Cloudflare 质询（5 秒盾）** | ❌ | 需要 `cf_clearance` Cookie，靠 IP 信誉 + 指纹，本地经常失败 |
| 点图题 | ⚠️ | 需要视觉模型，没配就过不去 |

Pigeonw 专门做 Cloudflare：Turnstile token、`cf_clearance` Cookie、reCAPTCHA v3 / Enterprise。

## 二、协议

不是 YesCaptcha 的 `POST /createTask`，是 **Turnstile-Solver 那套 GET 接口**：

| 端点 | 说明 |
| --- | --- |
| `GET /turnstile?url=&sitekey=&action=&cdata=&proxy=&timeout=` | 提交 Turnstile 任务 → `{"errorId":0,"taskId":"…"}` |
| `GET /recaptcha_v3?url=&sitekey=&action=&proxy=&timeout=` | reCAPTCHA v3 |
| `GET /recaptcha_enterprise?…` | Enterprise |
| `GET /cf_clearance?url=&proxy=&timeout=` | 整页质询 → Cookie |
| `GET /result?id=<taskId>` | `{"status":"processing"}` / `{"status":"ready","solution":{…}}` |
| `GET /balance` | 余额 |

认证三选一：`Authorization: Bearer <token>` / `X-API-Key: <token>` / `?api_key=<token>`

错误码：`{"errorId":1,"errorCode":"ERROR_CAPTCHA_UNSOLVABLE","errorDescription":"…"}`，
**失败不扣额度**。

## 三、怎么配

### 1. 拿令牌

登录 `cloudflare.pigeonw.com`（只有 Linux DO OAuth，普通用户名注册已关闭）→
「API 令牌」→ 新建。完整令牌只显示一次。

### 2. 填进项目

面板：**注册机 → 设置 → Pigeonw（Cloudflare 备用）** → 粘贴 → 保存

或者命令行：

```bash
curl -X POST http://127.0.0.1:8787/api/admin/captcha/pigeonw/key \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"key":"你的令牌"}'
```

令牌写进 `data/captchahub.json` 的 `providers.pigeonw.key` —— **和 Python 侧
captchahub 共用同一份配置**，不用两处各填一遍。

### 3. 验证

```bash
curl http://127.0.0.1:8787/api/admin/captcha/pigeonw -H "Authorization: Bearer $TOKEN"
```

```json
{
  "ok": true,
  "configured": true,
  "enabled": true,
  "base": "https://cloudflare.pigeonw.com",
  "keyPreview": "pk-abc…",
  "reachable": true,
  "balance": 42,
  "error": null
}
```

## 四、provider 链里的位置

```
浏览器 → OhMyCaptcha（本地，免费） → Pigeonw（备用，付费） → 本地 solver → 外部服务 → 手工
```

Pigeonw 排在 OhMyCaptcha **之后**：

- 本地能过就绝不花钱
- 本地过不去（整页 cf_clearance / 本地没起）才轮到
- 再往后才是 2captcha 这类通用服务

## 五、能力映射

| captchahub kind | Pigeonw 端点 |
| --- | --- |
| `turnstile` | `/turnstile` |
| `cf_clearance`（**新增 kind**） | `/cf_clearance` |
| `hcaptcha` | ❌ 不支持 |
| `recaptcha_v2` | ❌ 不支持（只有 v3 / Enterprise） |
| `funcaptcha` / `px` | ❌ 不支持 |

注意 Pigeonw **不做 hCaptcha 和 reCAPTCHA v2** —— 这两类本地浏览器通常能过，
真过不去就落到后面的 2captcha。

## 六、新增 `cf_clearance` kind

这是这一轮唯一新增的验证码种类：

```python
CF_CLEARANCE = "cf_clearance"

KindSpec(
    id=CF_CLEARANCE,
    label="Cloudflare 整页质询（cf_clearance Cookie）",
    required=("url",),
    optional=("proxy", "user_agent"),
    token_field="cf_clearance",
    browser_capable=True,
)
```

和别的 kind 不同，它拿到的是 **Cookie** 不是 token。用的时候要把
`cf_clearance` 塞进后续请求的 Cookie 头，而且**必须和打码时同一个出口 IP + UA**
（官方公告也强调了这点：`clearence 不能用 socks5 只能 http`）。

## 七、实测

未配令牌时（确认协议形状和错误格式）：

```
GET /turnstile?url=…&sitekey=…  → 401
{"errorId":1,"errorCode":"ERROR_KEY_DOES_NOT_EXIST","errorDescription":"Missing or invalid API key"}

GET /balance                    → 401 同上
GET /result?id=nope             → 401 同上
```

配了令牌后：

```
GET /api/admin/captcha/pigeonw
{"ok":true,"configured":true,"reachable":true,"balance":…}
```

`hub.status()` 能看到它：

```json
{ "name": "pigeonw", "kinds": ["turnstile", "cf_clearance"], "base": "https://cloudflare.pigeonw.com" }
```

## 八、接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/admin/captcha/pigeonw` | 状态 + 余额 |
| POST | `/api/admin/captcha/pigeonw/key` | 存令牌（空串 = 清空） |
| POST | `/api/admin/captcha/pigeonw/toggle` | 启用 / 停用 |
| POST | `/api/admin/captcha/pigeonw/solve` | 直接打一次（排障） |

Open WebUI 侧对应 `/api/v1/deepai/captcha/pigeonw*`。

## 九、autopilot

每轮检查两件事：

- 配了但连不上 → 告警
- 余额低于 `pigeonwLowBalance`（默认 0 = 不检查）→ 告警

```json
{ "pigeonwLowBalance": 20 }
```

## 十、回归

| 套件 | 条数 | 覆盖 |
| --- | --- | --- |
| `tools/captchahub/tests/test_pigeonw.py` | 14 | GET 协议、cf_clearance 路径、Cookie 提取、错误码、余额、配置回退 |
| `tests/pigeonw.test.mjs` | 10 | 配置读写、不覆盖别的 provider、enabled 持久化、坏配置容错 |

```bash
npm run test:pigeonw
```

## 十一、一个坑

测试里写 `"pk-…"` 这种形状的假令牌，会被某些扫描器当成真密钥处理。
用 `test-key-not-real` 这种明显不是令牌的形状，省得每次提交前都要解释一遍。

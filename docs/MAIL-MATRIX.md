# 每条线能用什么邮箱（实测对照表）

> 结论来源：各线 `docs/*.md` 的实测记录 + 注册机代码里的错误分支
> （`BLOCKED_DOMAINS`、`email_not_allowed`、`social_login_required` 等），不是猜的。
>
> 代码里的唯一来源：`src/line-mail.mjs`。面板上「注册机 → 邮箱类型适配」直接读它。

## 一、总表

| 线 | 自有域 catch-all | Gmail | iCloud | Outlook | 必须手机 | 关键限制 |
| --- | :-: | :-: | :-: | :-: | :-: | --- |
| **agnes** | ✓ | ✓ | ✓ | ✓ | — | 邮箱验证码；一次性邮箱会被频率限制 |
| **kilo** | ✓ | ✓ | ✓ | ✓ | — | 免费模型根本不用注册 |
| **oneai** | ✓ | ✓ | ✓ | ✓ | — | 一次性邮箱大概率被拒 |
| **quadcode** | ✓ | ✓ | ✓ | ✓ | — | 邮箱 + Turnstile |
| **cerebras** | ✓ | ✓ | ✓ | ✓ | — | 邮箱 + 验证信 |
| **opencode-zen** | ✓ | ✓ | ✓ | ✓ | — | 邮箱 + 验证信 |
| **requesty** | ✓ | ✓ | ✓ | ✓ | — | 邮箱 + 验证信 |
| **unorouter** | ✓ | ✓ | ✓ | ✓ | — | 邮箱 / Discord / GitHub |
| **giteeai** | ✗ | ✗ | ✗ | ✗ | ✓ | **没有自动注册**，Gitee 要实名手机 |
| **pollinations** | — | — | — | — | — | 匿名线，不需要邮箱 |
| **cleverai** | ✓ | ✓ | ✓ | ✓ | — | Firebase + App Check |
| **gabai** | ✓ | ✓ | ✓ | ✓ | — | 多轮工具调用要粘账号 |
| **jevai** | ✓ | ✓ | ✓ | ✓ | — | 一次性/占位邮箱直接被拒 |
| **allmodels** | ✓ | **✗** | ✓ | ✓ | — | **明确拒绝 gmail.com / googlemail.com** |
| **poe** | ✓ | ✓ | ✓ | ✓ | ✓ | 邮箱验完还要绑手机 |
| **proxyscrape** | ✓ | ✓ | ✓ | ✓ | — | 只是注册拿代理额度 |
| **deepai** | **✗** | ✓ | ✓ | **✗** | ✓ | **只认 Google / Apple 社交登录** |
| **amd** | ✓ | ✓ | ✓ | ✓ | — | 邮箱注册，换 GPU 要 Devpoints |
| **quickwork** | — | — | — | — | — | 会话中继，没有注册流程 |
| **aws** | ✓ | ✓ | ✓ | ✓ | ✓ | iCloud / duck.com / 自有域都行；卡在 WAF + 手机 |
| **apple** | ✓ | ✓ | ✓ | ✓ | ✓ | Apple ID 可用任意邮箱；@icloud.com 要单独开通 |

## 二、三类特殊情况

### 1. 只能用 Google / Apple（`deepai`）

DeepAI 的账号分两类：

- 邮箱注册的 → 一律返回 `social_login_required`，**永远换不到 Key**
- Google / Apple 登录的 → 正常

所以这条线的"邮箱"其实是**社交账号**：

| 方式 | 可行性 |
| --- | --- |
| Gmail（普通 @gmail.com） | ✓ 最常用 |
| Apple ID（@icloud.com 或任意邮箱注册的 Apple ID） | ✓ |
| 自有域 catch-all | ✗ 只能先注册成 Google Workspace 账号才行 |
| Outlook | ✗ 没有"Sign in with Microsoft"入口 |

### 2. 明确拒绝 Gmail（`allmodels`）

`tools/allmodels-reg/allmodels_reg/protocol.py`：

```python
BLOCKED_DOMAINS = {"gmail.com", "googlemail.com"}
```

客户端先拦，服务端也会返回 `email_not_allowed`。所以这条线**必须自有域**。
这是唯一一条"有 Gmail 反而不能用"的线。

### 3. 需要手机号（5 条）

`giteeai` `poe` `deepai` `aws` `apple`

没有短信供应商时：

| 线 | 卡在哪 |
| --- | --- |
| `poe` | 停在 `email_verified`，到不了可用状态 |
| `aws` | 停在手机验证，一个号一次 |
| `apple` | 拿不到 TOTP 2FA |
| `deepai` | Google 登录可能触发设备验证 |
| `giteeai` | 根本不支持自动注册 |

## 三、给不同邮箱配置的建议

| 你手上有什么 | 能跑哪些线 | 建议 |
| --- | --- | --- |
| **自有域 catch-all（IMAP）** | 17 条（除 giteeai / deepai / 2 条匿名） | 最划算，先配这个 |
| **一堆 Gmail** | allmodels 用不了；deepai 能用 | 配合自有域一起用 |
| **iCloud / Apple ID** | 全部 19 条（apple 线还要 TOTP） | 单条成本高，适合补 deepai |
| **Outlook** | 除 deepai 外都能试 | 注意新号 IMAP 默认关，要走 Graph |

## 四、占位服务（没有真邮箱也能跑通链路）

两个本地 mock，让 `readiness` 从 4/21 直接变 19/21：

```bash
npm run mock:mail      # DuckMail 兼容，端口 8791
npm run mock:captcha   # Turnstile 兼容，端口 8792
```

然后把配置指过去：

```json
// data/mailhub.json
{ "provider": "duckmail", "base": "http://127.0.0.1:8791", "domain": "mock.local" }

// data/captchahub.json
{ "solverUrl": "http://127.0.0.1:8792", "providers": { "mock": { "key": "mock" } } }
```

实测结果：

```
19/21 就绪
✗ giteeai: 这条线不接受自有域 catch-all：没有自动注册，Gitee 要实名手机
✗ deepai: 这条线不接受自有域 catch-all：只认 Google / Apple 社交登录
```

**注意**：mock 返回的验证码固定 `123456`、Turnstile token 是假的，
上游不会认。它只用来验证"配置 → 求解 → 提交 → 失败重试"这套逻辑，
不能代替真实注册。

配置模板：

- `data/mailhub.example.json`
- `data/captchahub.example.json`

## 五、接口

```
GET /api/admin/mailhub/policy
```

```json
{
  "ok": true,
  "total": 21,
  "domainOnly": ["allmodels"],
  "socialOnly": ["deepai"],
  "needsPhone": ["giteeai", "poe", "deepai", "aws", "apple"],
  "noMail": ["pollinations", "quickwork"],
  "rows": [ { "id": "agnes", "accepts": { "domain": "ok", "gmail": "ok", ... }, "note": "..." } ]
}
```

`/api/admin/lines` 每条线也带 `mailPolicy`，`/api/admin/register/readiness`
会把"邮箱类型不匹配"算成 blocker。

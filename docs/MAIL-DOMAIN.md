# 挂自己的域名进邮箱池

> 目标：让注册机能用 `任意名字@你的域名` 注册账号，并且能读到验证邮件。

## 先说结论

| 方案 | 适合 | 成本 | 要不要收信 |
|---|---|---|---|
| **A0. DuckMail 加自定义域名** | 最省事（如果拿得到 admin key） | 免费/少量 | 要 |
| **A. cloudflare_temp_email Worker** | 要无限地址 + 能收信 | 免费 | 要 |
| **B. 企业邮箱 catch-all + IMAP** | 已有邮箱服务 | 邮箱费 | 要 |
| **C. 只填地址（deepai 这类不要验证的）** | 只过注册 | 0 | 不要 |

### A0 先说：DuckMail 其实支持自定义域名

实测 `POST https://api.duckmail.sbs/domains {"domain":"example.com"}` 返回：

```
401 {"error":"Unauthorized","message":"Authorization header is required"}
```

**不是不支持，是缺 admin key。** 拿到 key 后：

```bash
curl -X POST https://api.duckmail.sbs/domains \
  -H "Authorization: Bearer <DUCKMAIL_API_KEY>" \
  -H "Content-Type: application/json" \
  -d '{"domain":"yourdomain.com"}'
```

然后按提示给域名配 MX 指向 DuckMail，验证通过就能无限造地址 ——
仓库里 `data/mailhub.json` 的 `api_key` 字段就是给这个用的。

**这是最省事的一条路**：不用自己部署 Worker，池子的地址自动带密码（`mail-pool.secrets.json`）。

---

## 方案 A：cloudflare_temp_email（推荐）

开源项目 `dreamhunter2333/cloudflare_temp_email`，跑在 Cloudflare Workers 上，免费额度足够，
支持**自定义域名 + 无限地址 + 网页看信 + 管理 API**。

### A1. 部署 Worker

```bash
git clone https://github.com/dreamhunter2333/cloudflare_temp_email
cd cloudflare_temp_email
npm install
npx wrangler d1 create temp-email        # 记下 database_id
# 把 database_id 填进 wrangler.toml
npx wrangler d1 migrations apply temp-email --remote
npx wrangler deploy
```

部署完你会拿到 `https://temp-email-xxxx.your-subdomain.workers.dev`。
在 Worker 的环境变量里设一个 `ADMIN_PASS`（就是后面的 `admin_auth`）。

### A2. 把域名接进来

1. 域名 NS 指向 Cloudflare（必须，Email Routing 的前提）
2. Cloudflare 控制台 → **Email** → **Email Routing** → 启用
3. **Destination addresses**：加一个你要转发到的真实邮箱，点邮件里的验证链接
4. **Routing rules** → **Catch-all** → 动作选 *Send to Worker*，选你刚部署的 worker
5. 回到 worker 的管理页，把域名加进允许列表（`/admin/domains` 或网页设置里）

验证：

```bash
curl -s "https://temp-email-xxxx.workers.dev/api/domains" | head -c 300
```

### A3. 配到仓库里

`data/mailhub.json`：

```json
{
  "provider": "cloudflare",
  "base": "https://temp-email-xxxx.your-subdomain.workers.dev",
  "admin_auth": "你的 ADMIN_PASS",
  "domain": "yourdomain.com"
}
```

然后：

```bash
python tools/mailhub/mailhub/cli.py create --count 5      # 造 5 个地址
python tools/mailhub/mailhub/cli.py list                  # 看池子
```

注册机直接用池子：

```bash
python -m deepai_reg run -n 3 --mail-provider imap ...
# 或让 linekit 走 pool：
python -m agnes_reg run -n 1 --mail-provider pool
```

---

## 方案 B：企业邮箱 catch-all + IMAP

适合你已经有邮箱服务（腾讯企业邮 / 阿里云邮箱 / 自建 Mailcow / MXroute）。

### B1. 开 catch-all

- **腾讯企业邮**：管理后台 → 域名管理 → 开启「全员别名 / catch-all」
- **阿里云邮箱**：域名解析加 `*` 的 MX 记录，后台开「域别名」
- **自建 Postfix**：`virtual_alias_maps` 加 `@yourdomain.com  box@yourdomain.com`

### B2. 配到仓库

`data/mailhub.json`：

```json
{
  "provider": "imap",
  "host": "imap.yourdomain.com",
  "user": "box@yourdomain.com",
  "pw": "邮箱密码或授权码",
  "domain": "yourdomain.com"
}
```

> `pw` 这个字段在示例文件里叫 `pw`（部署时按实际文件里的字段名填）。
> 注意：多数邮箱要开「IMAP 服务」并用**授权码**而不是登录密码。

### B3. 验证

```bash
python tools/mailhub/mailhub/cli.py check box@yourdomain.com
```

---

## 方案 C：只要地址，不收信（deepai 专用）

DeepAI 注册**不发验证邮件**，只要邮箱地址不被判定为 disposable 就行。

```bash
cd tools/deepai-reg
python -m deepai_reg run -n 3 \
  --engine protocol \
  --mail-provider fixed \
  --email anything@yourdomain.com \
  --no-auto-domains \
  --push-url http://127.0.0.1:8788 --push-token <ADMIN_TOKEN> \
  --json
```

> 注意：`fixed` 已经改成**不加加号**（DeepAI 会拒 `+tag`）。
> 所以 `-n 3` 会重复用同一个地址 —— DeepAI 一个地址只能注册一次。
> 要批量，还是得走方案 A/B 造多个真实地址。

---

## 配完怎么验

```bash
# 1. 域名能不能造地址
curl -s "https://<你的服务>/api/domains"

# 2. 池子能不能拿到号
python tools/mailhub/mailhub/cli.py stats

# 3. deepai 认不认这个域名（不发信，只做预检）
curl -s -X POST https://api.deepai.org/get_user_login_type \
  -d "email=test@yourdomain.com" \
  -H "Origin: https://deepai.org" -H "Referer: https://deepai.org/"
# 期望：{"login_with_password": true, "user_exists": false} —— 没有 "Please use your own email address."
```

第 3 步最关键：**域名能造地址 ≠ DeepAI 认**。
我们试过 `vercelspace.shop` 预检通过、注册时仍被拒，所以一定要跑真实注册验证。

---

## 附：DeepAI 的 Google / Apple 社交登录（OAuth）

注册机除了邮箱，还有一条**完全不同的入口**：DeepAI 支持 Google 和 Apple 登录。
走这条路的账号不需要邮箱验证，登录完 `userprofile.api_key` 直接在。

实测的 DeepAI 侧链路：

```text
GET https://deepai.org/accounts/google/login/?process=login
 → accounts.google.com/o/oauth2/v2/auth?client_id=465558899080-....apps.googleusercontent.com
   &redirect_uri=https://deepai.org/accounts/google/login/callback/&scope=email+profile

GET https://deepai.org/accounts/apple/login/?process=login
 → appleid.apple.com/auth/authorize?client_id=org.deepai.signin
   &redirect_uri=https://deepai.org/accounts/apple/login/callback/
   &response_mode=form_post&scope=name%20email&response_type=code%20id_token
```

浏览器实测（headless Camoufox）两段都能走到对方登录页：

| provider | 落点 | 账号输入框 |
|---|---|---|
| Google | `accounts.google.com/v3/signin/identifier` | `#identifierId` ✅ |
| Apple | `appleid.apple.com/auth/authorize` | 动态渲染，需 headful 观察 |

用法：

```bash
python scripts/deepai_oauth.py --provider apple --email me@icloud.com --pw 'xxxx' --headful
python scripts/deepai_oauth.py --provider google --email me@gmail.com --pw 'xxxx' --headful
```

> **和 icloud-mail 的联动**：icloud-mail 管理的「主号」就是 Apple ID。
> 同一个 Apple ID 既能签 `@icloud.com` 隐藏邮箱，也能直接做 DeepAI 的 Apple 登录 ——
> 一份账号，两条产号路径。

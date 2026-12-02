# 域名池：TransFur 免费子域 + 自有域 catch-all 邮箱

> 这条链路解决的是**邮箱来源**：注册机最缺的不是注册逻辑，是"能用又不被拒"的邮箱地址。

## 一、TransFur 能做什么、不能做什么

先把边界说清楚，免得白等：

| 能力 | 支持 | 说明 |
| --- | --- | --- |
| 列域名 / 查单个 | ✅ | `GET /v1/domains`、`GET /v1/domains/:fqdn` |
| 增删 DNS 记录 | ✅ | A / AAAA / CNAME / MX / TXT / SRV / CAA / NS |
| 切托管模式 | ✅ | PLATFORM / EXTERNAL（**切换会清空所有记录**） |
| 续期 / 转永久 | ✅ | 花盒子，`GET /v1/me` 查余额 |
| **注册新域名** | ❌ | 官方文档明说：*"Registering domains is out of scope for the API — it needs a human to confirm, so it stays on the website only."* |

所以"批量获取域名"实际是**批量管理已有域名 + 自动配好邮箱记录**。
注册那一步必须在网页上点（`id.transfur.io/?view=signup`，用 GitHub / NodeLoc / SB.SB / Linux.do 登录，
**邮箱注册已关闭**）。

### 价格（盒子数）

| 后缀 | 注册 | 续期 |
| --- | --- | --- |
| `.xwx.me` | 10 | 5 |
| `.net.fly` | 50 | 5 |
| `.site.tv` | 50 | 20 |

每天签到给 5 盒，每个账号最多持 5 个域名。
**域名注册后 7 天内必须至少有一条 DNS 记录，否则自动删除。**

## 二、真正的价值：自有域 catch-all

TransFur 只给 DNS，不给邮箱本体。但配上 MX，`任意前缀@你的域名` 就能收信。

```
TransFur 域名  ──MX──▶  你的 IMAP / Cloudflare Worker  ──▶  收信
```

这正是邮箱矩阵里大部分线最想要的地址：

| 线 | 为什么需要自有域 |
| --- | --- |
| `allmodels` | **直接拉黑 Gmail**（`gmail.com` / `googlemail.com`） |
| `oneai` | 一次性邮箱大概率被拒 |
| `agnes` | 一次性邮箱容易触发频率限制 |
| 其余 15 条 | 自有域最稳 |

## 三、怎么用

### 1. 拿 API key

`https://my.transfur.io/account` → 底部 API keys → **New key**。
只显示一次，丢了只能重建。

### 2. 存进项目

面板：注册机 → **域名池（TransFur）** → 粘贴 key → 保存

或者命令行：

```powershell
'你的key' | Set-Content -NoNewline data\secrets\transfur.key
```

（`data/secrets/` 权限 0600，且被 gitignore）

### 3. 同步域名

面板点「同步域名」，或：

```bash
curl -X POST http://127.0.0.1:8787/api/admin/domains/sync \
  -H "Authorization: Bearer $TOKEN"
```

落到 `data/domains.json`（schema `dcg.domains@1`）。
**本地记录的 `assigned`（分给哪条线）和 `mx`（配过没）会被保留**——远端只更新它知道的那部分。

### 4. 配 MX

面板上填「MX 主机」= 你的 IMAP 域名，然后每行点「配 MX」。

它做三件事：

1. 删掉该域名下已有的 MX 和 SPF 记录
2. 加 `MX @ → 你的主机 priority 10`
3. 加 `TXT @ → v=spf1 mx ~all`

A / CNAME / 其它 TXT **不动**。

### 5. 在注册机里用

`mailhub` 新增 `transfur` provider：

```json
{
  "provider": "transfur",
  "pool_path": "data/domains.json",
  "inner": {
    "provider": "imap",
    "host": "mail.example.com",
    "user": "catchall@example.com",
    "password": "..."
  }
}
```

- `domains` / `pool_path`：从域名池取域名（**默认只留配过 MX 的**，没 MX 收不到信）
- `inner`：真正的读信通道（imap / cloudflare / duckmail 任选）
- 地址轮转：多个域名会轮流用，避免单域名被风控

```python
from mailhub import build

provider = build({...})
box = provider.acquire("aws01")     # → aws01@fox.xwx.me
code = provider.wait_code(box, kind="aws", keywords=["aws"], timeout=300)
```

## 四、新增的接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/admin/domains` | 本地域名池 + 统计 |
| GET | `/api/admin/domains/transfur` | 连通性 + 余额 |
| POST | `/api/admin/domains/key` | 保存 API key |
| POST | `/api/admin/domains/sync` | 从 TransFur 拉一次 |
| POST | `/api/admin/domains/mx` | 配 MX + SPF |
| POST | `/api/admin/domains/assign` | 分配给某条线 |

Open WebUI 侧对应 `/api/v1/deepai/domains/*`。

## 五、实测

```
GET /api/admin/domains
{"ok":true,"hasKey":false,"keySource":"none","stats":{"total":0,"withMx":0,"assigned":0,"bySuffix":{}}}

GET /api/admin/domains/transfur
{"ok":false,"configured":false,"error":"还没配 TransFur API key"}
```

面板渲染（Playwright）：

```
域名池: True
TransFur: True
同步域名: True
MX 主机: True
```

## 六、回归测试

| 文件 | 条数 | 覆盖 |
| --- | --- | --- |
| `tests/domainhub.test.mjs` | 11 | 后缀归类、假 fetch 下的增删记录、MX 只删 MX/SPF 不动 A、合并保留 assigned、key 0600 |
| `tools/mailhub/tests/test_transfur.py` | 9 | 域名轮转、无域名报错、无 inner 报错、按 MX 过滤、status |

全部离线（mock fetch / MockTransport），不打真接口。

## 七、一个坑：不能自动化注册

我确认过三件事：

1. **API 不提供注册**——文档原文写明要人工确认
2. **邮箱注册已关闭**——signup 页只有 GitHub / NodeLoc / SB.SB / Linux.do 四个 OAuth
3. **webmail 是 Supabase Edge Function**——`POST /functions/v1/mail`，`action: bootstrap/list/get/sent/send/open/mark_read`，需要 Supabase access_token

第三条值得说一句：TransFur 自己的 webmail 用的是 Supabase 邮箱密码登录
（`/auth/v1/token?grant_type=password`），理论上可以拿它当"邮箱源"。
但它和 `id.transfur.io` 共用一套 OAuth 账号，而且 webmail 的 `bootstrap` 返回的
`mailbox` 是**你自己在 transfur 上的收件地址**，不是 catch-all。
所以用它当注册机邮箱源不如直接配 MX 到自己的 IMAP 干净。

## 八、下一步

域名拿到、MX 配好后，把 `data/mailhub.json` 从 mock 换成 transfur：

```json
{
  "provider": "transfur",
  "pool_path": "data/domains.json",
  "inner": { "provider": "imap", "host": "...", "user": "...", "password": "..." }
}
```

然后 `data/autopilot.json` 的 `pools` 就能填真实阈值，自动补池才真正跑起来。

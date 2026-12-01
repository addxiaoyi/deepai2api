# One AI API Key（`/oneai/v1/`）——注册机 + 号池

## 一、实测事实（2026-11-29）

| 项 | 结果 |
| --- | --- |
| 网关 | `https://api.oneaiapikey.com/v1`（`GET /models` → **401**，主机+路径正确） |
| 建 Key 接口 | `GET/POST api.oneaiapikey.com/v1/keys` → **404 Invalid URL**（网关只代理模型路径） |
| 建 Key 入口 | `https://oneaiapikey.com/console/keys` → **200**（只能走控制台 UI） |
| 注册页 | `https://oneaiapikey.com/console/sign-up`，表单字段 `email / code / username / password` |
| 人机验证 | **Cloudflare Turnstile**（运行时注入，站点级） |
| 免费额度 | 注册送 **$10** + **每日 100 次请求** + **47 个免费模型** |
| 免费列表 | `https://oneaiapikey.com/models/free`（客户端渲染，id 需登录后拿） |

## 二、为什么这条线要"UI 建 Key"

绝大多数服务有 `POST /v1/keys`，One AI 没有：

```
GET  /v1/keys   → 404 {"error":{"message":"Invalid URL (GET /v1/keys)"}}
POST /v1/keys   → 404 同上
```

所以 `keyreg` 新增了 **`KeyUi`**：打开 `/console/keys` → 点 "Create key" → 从页面按
`sk-[A-Za-z0-9_-]{16,}` 抠出 Key。这条能力对所有"只有控制台"的服务通用。

## 三、注册机

```bash
# 探网关（401 = 正确）
python -m oneai_reg probe

# 注册 + 建 Key（需要邮箱通道；Turnstile 走 captchahub）
python -m oneai_reg signup --mail '{"provider":"imap","host":"…","user":"box@your.domain","password":"…","domain":"your.domain"}' --headful
```

等价的直接写法：

```bash
python -m keyreg signup --target oneai --mail '<同上>' --headful
```

流程：

```
/console/sign-up → 填 email/username/password → 勾协议 → Turnstile（captchahub）
  → 邮箱验证码（mailhub）→ 落地 /console
  → /console/keys → 点 Create key → 抠出 sk-… → 入池
```

## 四、号池与反代

| 项 | 值 |
| --- | --- |
| 池 schema | `dcg.pool/oneai@1` |
| 反代前缀 | `/oneai/v1/` |
| 管理面 | `/api/admin/oneai/status` / `pool/import` / `pool/export` |
| key 前缀 | `sk-` |

```bash
# 入池（拿到 key 之后）
curl -s -X POST localhost:8787/api/admin/oneai/pool/import \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"email":"a@b.c","apiKey":"sk-…"}'

# 反代
curl -s localhost:8787/oneai/v1/models -H "Authorization: Bearer sk-dcg-…"
```

## 五、当前卡点（诚实）

| 环节 | 状态 |
| --- | --- |
| 网关与路径 | ✅ 已确认（401） |
| 建 Key 方式 | ✅ 已实现 `KeyUi`（控制台点按钮 + 正则抠 key） |
| Turnstile | ✅ `captchahub` 浏览器腿可过；本地 solver 也可 |
| 邮箱验证码 | ⚠️ 一次性邮箱大概率被拒（同类站点实测明确拒绝），**需自有域 catch-all** |
| 端到端 | ⏸ 缺邮箱通道；有 IMAP 即可跑通 |

## 六、验证

```bash
python -m pytest tools/oneai-reg/tests -q      # worker 常量与参数
python -m pytest tools/keyreg/tests -q         # 31 项（含 oneai 目标 + KeyUi）
node --test tests/lines-routes.test.mjs        # /api/admin/oneai/* 与 /oneai/v1/ 注册
npm run loop                                   # 21 条线全环
```

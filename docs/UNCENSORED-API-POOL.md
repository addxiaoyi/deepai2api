# uncensoredapi.pages.dev → 注册机落地报告

> 站点本身不是服务，是**目录页**：10 个无审查模型 × 17 家 provider，按"免费可用性"排序
> （`data.json` 的 `ranking_rule`：先免费通道/每日配额，其次受限配额，最后注册赠额）。
>
> 所以"给这个站做注册机"的正解是：**把它列出的免费 provider 做成注册机**。

## 一、榜单实测（2026-11-29，我逐个打 `/v1/models`）

| Provider | API Base | `/models` 匿名 | 免费额度（榜单原文） |
| --- | --- | --- | --- |
| **Inferway** | `api.inferway.ai/v1` | **200**（18 模型） | **注册后每日 1.5M token** |
| One AI API Key | `api.oneaiapikey.com/v1` | 连接失败 | 促销期 $0/ token |
| Venice | `api.venice.ai/api/v1` | 200（145 模型） | 网页版免费 10 次/天（API 要付费） |
| Albastar | `api.albastov.com/v1` | 401 | 会员每日 300k token |
| Outrun | `api.outrun.to/v1` | 401 | 新号 $0.10 赠额 |
| Unlid | `api.unlid.ai/v1` | 401 | 新号 $0.10 赠额 |
| OrcaRouter | `api.orcarouter.ai/v1` | 200（214） | 无免费标注 |
| OpenUncensored | `api.openuncensored.com/v1` | 200（58） | 无 |
| NanoGPT | `api.nano-gpt.com/api/v1` | 200（600） | 无 |
| Featherless | `api.featherless.ai/v1` | 200（50） | 无 |
| UncensuredAI / Lyber / AnonRouter / Arnict / Heabsy / Abliteration | 各自 `/v1` | 401 | 无 |
| Refuseless | `api.refuseless.com/v1` | 403 | 无 |

**结论：`Inferway` 是唯一"高额度 + 有自助注册入口"的目标。**

## 一点五、"找正确网关"：把判定写成代码

榜单里的 `api_base_url` 经常是错的（域名写错 / 少 `/v1` / 过期）。所以做了个解析器
`tools/keyreg/keyreg/gateway.py`，规则一句话：

> **`GET {base}/models` 回 200 或 401 → 网关正确**；404 → 主机对路径错；连不上 → 域名错；403 → 被 WAF 拦（不算找到）。

候选生成顺序（先可信、后猜测）：声明值 → 补/去 `/v1` → 去 `api.` 前缀 → 由 docs 域名推 `api.<host>`。

```bash
# 单个
python -m keyreg gateway --base https://api.inferway.ai/v1

# 批量（读示例文件，17 家一次跑完）
python -m keyreg gateways --file tools/keyreg/examples/uncensoredapi-providers.json --timeout 10
```

### 实测结果（2026-11-29）

| 判定 | 数量 | 服务 |
| --- | --- | --- |
| ✅ **200 公开可用** | 5 | Inferway(18 模型) / OpenUncensored(58) / NanoGPT(600) / OrcaRouter(215) / Featherless(50) |
| 🔑 **401 存在但需 key** | 10 | One AI API Key / Outrun / Unlid / Albastar / AnonRouter / Heabsy / Abliteration / Arnict / UncensuredAI / Lyber |
| ⛔ **403 被 WAF** | 1 | Refuseless（`/v1`、裸域、`/api/v1` 全 403） |
| ⚠️ **Python 连不上** | 1 | Venice（见下） |

**关键结论：榜单声明的 17 个 base 全部正确**——没有一个是"域名写错"。之前把它当"要找网关"的问题，
实测下来真正的差异是**鉴权层级**（200 vs 401），不是地址错。

### Venice 的那个例外

```
Node fetch  → 200，145 模型，1.3s
Python httpx → ConnectTimeout（IPv4 同址 210.209.84.142，加浏览器头/http2 都超时）
```

同一 IP、同一路径，Node 通、Python 不通 → 是 **TLS 指纹差异**，不是网关问题。
解析器如实报 `status=0`，不会假装它可用。要用 Venice 就换上浏览器腿（`revscan-browser/scan.py`）。

## 二、Inferway 注册机（已接进 `keyreg`）

### 实测链路

```
GET  https://inferway.ai/sign-up          → 200（Clerk，pk_live，FAPI clerk.inferway.ai）
GET  https://api.inferway.ai/v1/models    → 200（18 个模型，公开）
GET  https://api.inferway.ai/v1/keys      → 401 {"detail":"Unauthorized"}  ← 端点存在
```

表单字段（真机）：

```
Email address    ← Clerk 标准 #emailAddress-field
I agree to the Terms of Service and Privacy Policy   ← 必须先勾，否则不放行
Continue
```

### 注册机登记

```python
"inferway": Target(
    signup_url="https://inferway.ai/sign-up",
    email_selectors=("#emailAddress-field", …),
    password_selectors=("#password-field", …),
    extra_fields=(("#firstName-field","first"), ("#lastName-field","last")),
    consent_selectors=("input[type='checkbox']",),
    success_pattern=r"inferway\.ai/(console|dashboard|keys)",
    key_request=KeyRequest(url="https://api.inferway.ai/v1/keys", json_body={"name":"dcg"}),
)
```

### 运行结果（真机）

```
step: open        ok
step: email       ok
step: consent     ok          ← 协议已勾（第一版漏了，被站点明确拦下）
step: failed      keyreg_disposable_email
      "站点拒收一次性邮箱：需自有域 catch-all / 真实邮箱"
```

站点原文：

> **Temporary email services are not supported. Please use your regular email address to create an account.**

也就是说：**自动化本身通了，卡在邮箱域名**。给它一个自有域 catch-all（`mailhub` 的 `imap` provider 就支持），这单就能走完。

```bash
python -m keyreg signup --target inferway \
  --mail '{"provider":"imap","host":"imap.your.host","user":"box@your.domain","password":"…","domain":"your.domain"}' \
  --headful
```

## 三、其余三家的状态（不吹）

| Provider | 卡点 | 结论 |
| --- | --- | --- |
| **Unlid** | `/signup` 返回 **403 Cloudflare** | 需住宅 IP / clearance |
| **Albastar** | 营销站没有注册入口（只有 blog） | 需从文档/邀请进入会员区 |
| **Outrun** | 未探（API 401） | 可加，但只 $0.10 |

三家都已登记进 `keyreg` 的 `TARGETS`，`capability` 里写明原因，不会假装可用。

## 四、命令

```bash
python -m keyreg targets                 # 8 个目标（含 inferway / unlid / albastar）
python -m keyreg capability inferway
python -m keyreg signup --target inferway --mail '<imap 配置>' --headful
```

## 五、这次暴露并修掉的三个真 bug

| 问题 | 现象 | 修法 |
| --- | --- | --- |
| 协议勾选时机错 | 只在"填密码后"勾，但 Inferway 第一步就要勾 | 抽出 `_consent()`，**每次提交前**都勾 |
| 一次邮箱被拒识别不出 | 报 `keyreg_consent_required`（错的） | 新增 `keyreg_disposable_email` 并**排在协议模式之前** |
| 协议模式过宽 | 表单标签 + 按钮文案就被误判 | 收紧为必须出现 `to continue` |

## 六、验证

```bash
python -m pytest tools/keyreg/tests -q     # 17 项（新增 2 项：邮箱优先于协议、协议需 to continue）
python -m keyreg capability inferway
```

## 七、下一步

只差一样东西：**一个自有域 catch-all 的 IMAP**（`MAIL_IMAP_HOST/USER/PASS` + `MAIL_DOMAIN`）。
给我这组凭据，Inferway 这单（1.5M token/天）就能从注册跑到出 Key。
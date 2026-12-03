# Croli 线：账号接入、号池与反代

> 这条线接 `ds.croli.net` 的免费模型池：一个账号 8 个模型，其中 2 个核心模型用于判活。
> 它不是普通 API Key 直连——除了 `csk_`，每个请求还要带官方客户端留下的设备签名。
> 协议、端点、签名串、错误映射、池 schema 统一见 [docs/CROLI-CONTRACT.md](CROLI-CONTRACT.md)，本文只讲使用与排障，不重复契约。

## 一、这条线是什么

**免费模型池 + 设备签名，不是普通 API Key 直连。**

| 维度 | Croli |
| --- | --- |
| 上游 Base | `https://ds.croli.net/v1` |
| 上游 Key | `csk_...`，只放服务端，不能下发给调用方 |
| 设备身份 | 官方客户端注册的 ECDSA P-256 私钥，存在系统凭据里 |
| 请求要求 | `csk_` + 4 个 `x-croli-*` 签名头；body 按实际发送字节签名 |
| 模型 | 8 个；核心判活 `DeepSeek-V4.1-Flash`、`claude-opus-5.5` |
| 号池 schema | `dcg.pool/croli@1` |
| 反代路径 | `/croli/v1/*` |
| 面板 | 号池中心 → Croli |
| 接入类型 | `external`（手工导入已有账号） |

普通 OpenAI Key 只发一个 `Authorization` 就能用；Croli 还要证明「我是官方客户端、我在这台机器上」。所以**只复制 `csk_` 到另一台机器用不了**：那台机器没有同一把设备私钥，上游会回 `403`。

8 个模型（静态表，实际可售以 `GET /v1/models` 活目录为准）：

| 模型 | 定位 | 2026-11-30 快照 |
| --- | --- | --- |
| `DeepSeek-V4.1-Flash` | 核心判活 | 可用 |
| `claude-opus-5.5` | 核心判活 | 可用；上游 5 小时限额，会周期性 429 |
| `gpt-6.1-sol` | 普通 | 可用 |
| `gpt-5.6-sol` | 普通 | 上游 500 / 超时，可能恢复 |
| `gpt-5.6-luna` | 普通 | 可用 |
| `claude-sonnet-5-5` | 普通 | 可用 |
| `gpt-6-luna` | 普通 | 已下架（保留静态表） |
| `grok-4.6` | 普通 | 已下架（保留静态表） |

判活只认两个核心模型；其它模型下架或 5xx 不应把账号判死。

## 二、边界：账号接入，不是批量注册

**项目里的「注册机」= 账号接入机（onboarding / import），不是 sign-up bot。** 下面是能力边界，不是「没做完」：

| 环节 | 能做吗 | 说明 |
| --- | :---: | --- |
| 创建 Croli 账号 | 否 | Croli 没有公开注册接口；账号创建走 Clerk 网页 + 邮箱验证 |
| 批量造号 | 否 | 没有公开注册端点，也没有可伪造的设备注册路径 |
| 官方客户端登录 | 人工 | 首次要人完成浏览器登录 / 邮箱验证 |
| 本机登录态换 `csk_` | 是 | 本机客户端登录态 → relay search → `csk_` → 入池 |
| 读取设备私钥 | 是（限本机） | 从系统凭据读；设备私钥只能由官方客户端注册 |
| 换机器继续用 | 要重新登录 | 在新机器安装并登录官方客户端，再 `import` 一次 |
| 高频 / 高并发 | 不可 | 上游 README 记录约 30 次请求即 `403 User has been banned` |

**设备私钥只能由官方客户端注册，换机器要重新登录；这不是配置项，是上游校验。结论：能做的是接入已有账号，不能批量造号。** 接入流水线只有一条：

```text
官方客户端登录（人工）
  → auth.json + 系统凭据里的设备私钥
  → relay search 换 csk_
  → 校验 csk_ / 私钥 / 两个核心模型
  → data/croli-pool.json
  → /croli/v1/* 反代
```

**风控极严**：上游 README 记录约 30 次请求即 `403 User has been banned`，必须低频、低并发。按「低配额线路」运营：

- 每账号并发从 1–2 起，确认稳定再加；
- 判活走 `GET /v1/models`，不要用聊天请求全池轮询；
- 导入后不要立刻逐个账号发聊天试探；
- 收到 `403 User has been banned` 直接停用该号，不做重试。

## 三、前置条件

**本机必须安装并登录过 Croli 官方客户端。** 登录会留下两样东西：`auth.json`（Clerk JWT）和系统凭据存储里的设备私钥。

| 平台 | 设备私钥在哪 | 怎么确认 |
| --- | --- | --- |
| Windows | 凭据管理器，target `secret:free-device-key.croli` | 打开「凭据管理器 → Windows 凭据 → 通用凭据」，能看到该 target |
| macOS | 登录钥匙串，`service=croli`，account `secret:free-device-key`（回退 `free-device-key`） | `security find-generic-password -s croli -a secret:free-device-key -w` |
| Linux | Secret Service（gnome-keyring / KWallet） | `secret-tool lookup service croli username secret:free-device-key` |

`auth.json` 的默认路径与 `CROLI_AUTH_FILE` 覆盖方式见契约 §3.2。运行环境：Node.js ≥ 20，Python 3.10+（`httpx`、`cryptography`）。

读不到设备私钥时，先确认官方客户端确实登录过；不要自己生成 P-256 私钥代替——服务端只认官方客户端注册过的公钥。

## 四、快速开始

```bash
npm run croli -- import      # 导入本机账号
npm run croli -- status      # 看号池
```

- `import` 只读本机官方客户端目录，不回写；重复导入按 `apiKey` 去重。
- `status` 输出一行 JSON：`stats`（`total` / `healthy` / `cooling` / `unhealthy` / `retired`）和账号列表，Key 只给掩码。
- 面板路径：**号池中心 → Croli**。

导入后看到 `total > 0` 且 `healthy > 0` 才算接上；没有号就先回去检查前置条件。

## 五、反代用法

网关把号池包装成 OpenAI 兼容端点。**下游用网关 Key `sk-dcg-...`，不是上游的 `csk_`。**

| 项 | 值 |
| --- | --- |
| Base URL | `http://127.0.0.1:8787/croli/v1` |
| 鉴权 | `Authorization: Bearer sk-dcg-...` |
| 聊天 | `POST /chat/completions` |
| 模型名 | 裸名（`DeepSeek-V4.1-Flash`）；带 `croli/` 前缀会被剥掉 |
| 流式 | `stream: true`，SSE 原样透传 |

```bash
curl http://127.0.0.1:8787/croli/v1/chat/completions \
  -H "Authorization: Bearer sk-dcg-REPLACE_ME" \
  -H "Content-Type: application/json" \
  -d '{"model":"DeepSeek-V4.1-Flash","messages":[{"role":"user","content":"只回复：OK"}],"max_tokens":16}'
```

第一次接通用小 `max_tokens` 验一次就停；不要把它写成循环压测。

> `/croli/v1/messages`、`/croli/v1/responses`：规划中（协议形状已核对，未实测，不进首版）。

## 六、号池与健康

一句话：状态机是 `healthy → degraded → probation → quarantined → retired`；失败按类型加权累计，隔离 / 下线的号恢复后先进入观察期。

- 失败分类、降级阶梯、冷却：见 [docs/HEALTH.md](HEALTH.md)
- 观察期预算、转正条件、定时探活：见 [docs/PROBATION.md](PROBATION.md)
- 面板「号池中心 → Croli」按 `total / healthy / cooling / unhealthy / retired` 计数，账号可停用 / 启用。

## 七、故障排查

先看 HTTP 状态码和响应头 `x-croli-device-auth`，再看 body 文本。设备类 403 不要当 Key 失效处理，封号类 403 不要重试。

| 现象 | 原因 | 修法 |
| --- | --- | --- |
| 403 `missing_signature` | 没带设备头 | 确认本机凭据可读 |
| 403 `bad_signature` | 签名串/字节不对 | body 必须原样字节签名，不能重排 JSON |
| 403 `access_denied` | UA 像第三方客户端 | 用完整浏览器 UA |
| 401 | csk 失效或 JWT 过期 | 重新导入 |
| 429 | 限流 | 降并发、退避 |
| 404 | 模型已下架 | 换模型 |
| 403 `User has been banned` | 风控封号 | 停用该号，降低频率 |

## 八、与 magpie 原插件的差异

我们是网关侧，只做账号接入、号池和反代；**不做插件 UI，不做签到 / 邀请面板**。

| 维度 | magpie-croli 插件 | 本项目 |
| --- | --- | --- |
| 运行位置 | magpie 进程内的 provider 插件 | 独立 Node 网关 + Python 接入工具 |
| 界面 | 认证卡片、模型选择、签到 / 邀请开关 | 不做独立 UI；只在「号池中心 → Croli」展示号池 |
| 账号录入 | 一次性导入 / 网页 OAuth / 邀请注册 / 手动 Key | `npm run croli -- import` 或管理 API |
| 签到 / 邀请 | 有自动签到、每日任务、邀请面板 | 不做（非反代必需） |
| 设备私钥 | 每次请求从本机系统凭据读取 | 同机同样读系统凭据；跨机导入才随账号保存 |
| 额度 | 导入后展示积分 / 试用 | 可选；保留 Clerk JWT 才能查 |

## 九、接口与实现状态

| 接口 | 状态 | 说明 |
| --- | --- | --- |
| `GET /croli/v1/models` | 可用 | 活模型目录 |
| `POST /croli/v1/chat/completions` | 可用 | 聊天，流式 / 非流式 |
| `POST /croli/v1/messages`、`POST /croli/v1/responses` | 规划中 | 未实测，不进首版 |
| `GET /api/admin/croli/status` | 可用 | 池统计、模型、池路径 |
| `GET /api/admin/croli/accounts` | 可用 | 账号列表（Key 掩码） |
| `POST /api/admin/croli/accounts/{id}/disable\|enable` | 可用 | 停用 / 启用账号 |
| `POST /api/admin/croli/import` | 可用 | 调 `tools/croli/import_cli.py` 导入 |
| `GET/POST /api/admin/croli/config` | 可用 | `poolPath` / `defaultModel` / `autoImport` |
| `POST /api/admin/croli/export`、`apply` | 规划中 | 号池导出 / 应用闭环未接 |

## 十、安全

| 资产 | 规则 |
| --- | --- |
| 设备私钥 | 等于账号身份，不能进仓库、日志、截图、工单；跨机导入必须走加密通道 |
| `data/croli-pool.json` | 含 `csk_`；已被 `.gitignore` 的 `data/` 规则忽略，不要 `git add -f` |
| `sk-dcg-...` | 网关 Key，按普通 API Key 管理；泄露后吊销重发 |
| 日志 / 面板 | `csk` 与 `privateKeyPkcs8B64` 一律脱敏，面板只显示掩码 |
| 备份 / 导出 | 池文件按 secret 备份；导出接口默认只给掩码 |

# 全量清单：注册机 / 号池 / 反代 / 开发状态

> 生成方式：`npm run loop`（20 条线矩阵）+ `node scripts/pending.mjs list`（23 项待配置）
> + `tools/*/cli.py` 子命令扫描。最后更新 2026-11-29。

## 一、总览

| 指标 | 数值 |
| --- | --- |
| 注册的线 | **20** |
| worker 目录 | **29**（其中 25 个有 `cli.py`） |
| 号池 schema | 16 个 `dcg.pool/*` + 2 个 `dcg.registrar/*` + deepai（state 内） |
| 反代前缀 | 8 个字面量 + 5 个自定义块 |
| 测试 | 35 个 node 文件 / 39 个 worker 测试文件；套件 194(node)+474(py) |
| 待配置 | 23 项：open 15 / blocked 5 / solved 3 |

## 二、反代线（有 `/v1` 或自定义前缀）

| 线 | 号池 schema | 反代 | 注册机 | 开发状态 |
| --- | --- | --- | --- | --- |
| `jevai` | `dcg.pool/jevai@1` | `/jevai/v1/` | `linekit` + better-auth | 🟡 注册可跑；**发 Key 路径 blocked** |
| `agnes` | `dcg.pool/agnes@1` | `/agnes/v1/` | `code-signup` + 腾讯验证码 | ✅ 全通（验证码已解） |
| `cerebras` | `dcg.pool/cerebras@1` | `/cerebras/v1/` | better-auth `/api/auth/sign-up/email` | 🟡 注册可跑；**建 Key 端点 blocked** |
| `opencode-zen` | `dcg.pool/opencode-zen@1` | `/opencode-zen/v1/` | better-auth | 🟡 注册可跑；**发 Key 路径 blocked** |
| `requesty` | `dcg.pool/requesty@1` | `/requesty/v1/` | better-auth | 🟡 注册可跑；**发 Key 路径 blocked** |
| `unorouter` | `dcg.pool/unorouter@1` | `/unorouter/v1/` | better-auth | ✅ 发 Key 端点已探明 |
| `giteeai` | `dcg.pool/giteeai@1` | `/giteeai/v1/` | 手工令牌 | 🟡 需 Gitee 访问令牌 |
| `pollinations` | `dcg.pool/pollinations@1` | `/pollinations/v1/` | 匿名 | ✅ 匿名线，无需 Key |
| **`kilo`** | `dcg.pool/kilo@1` | `/kilo/v1/` | **不需要** | ✅ 匿名 `:free` 实测 200（464 模型） |
| `cleverai` | `dcg.pool/cleverai@1` | `/cleverai/v1/` | 注册 + App Check | 🟡 需 App Check token |
| `gabai` | `dcg.pool/gabai@1` | `/gab/v1/` | 注册 | ✅ 注册 + 铸 Key |
| `deepai` | state 内 | `/v1/*` + `/p/*` | 仅 Google/Apple 社交 | 🟡 需 Google 号 / Apple 号（被锁） |
| `allmodels` | `dcg.pool/allmodels@1` | — | MCP 抓取 | ✅ 池 + 导出 |
| `poe` | `dcg.pool/poe` | — | 注册 | ✅ 池 + 导出 |
| `providers` | `dcg.pool/` | `/p/<provider>/v1/` | 多 provider 路由 | ✅ |

## 三、注册机专用（不在反代线里）

| 线 | schema | worker | 能力 | 状态 |
| --- | --- | --- | --- | --- |
| `aws` | `dcg.registrar/aws@1` | `aws_reg` | `probe / gen / run / classic / otp / browser / captcha` | 🟡 **卡在 WAF Security check**（IP 被拒） |
| `apple` | `dcg.registrar/apple@1` | `apple_reg` | `run / add / signup / import / totp / verify / push` | 🟡 登录链通；号被 Apple 锁（`-20209`） |

### aws 细分

| 环节 | 状态 |
| --- | --- |
| 邮箱（DuckMail 临时域） | ✅ 实测可建可收 |
| 表单填写（`#emailAddress`/`#accountName`） | ✅ 实测命中 |
| 邮件 OTP 解析（mailhub） | ✅ 20 项测试 |
| **WAF Security check** | ⚠️ 已实现 `challenge.py`，**当前出口 IP 被挑战到拒绝** |
| 手机 / 密码 / AMS | ⏸ 未到 |

### apple 细分

| 环节 | 状态 |
| --- | --- |
| Apple 登录页选择器 | ✅ 真机 dump（`#account_name_text_field` 等） |
| 提交按钮（`button#sign-in`） | ✅ 坐标点击兜底已修 |
| TOTP 2FA | ✅ RFC 6238 六组官方向量 |
| serviceErrors 分类（`-20209` 等） | ✅ |
| 账号本身 | ⛔ 被 Apple 锁定，需 iforgot 解锁 |

## 四、资源池（非模型）

| 线 | 类型 | 能力 | 状态 |
| --- | --- | --- | --- |
| `amd` | `gpu-pool` | 课程/考试/算力券/Token Factory | 🟡 需登录态 cookie；`amd-voucher-fields`、`amd-token-factory` 待配 |
| `proxyscrape` | 代理池 | 注册 + 提取 + 应用到各线 | 🟡 需 Turnstile 解 |
| `quickwork` | `session-pool` | 复用 AWS Quick 会话中继 | ✅ 逆向完成；无注册入口（SSO） |

## 五、未接入的 worker（有代码、未登记为线）

| worker | 说明 |
| --- | --- |
| `blackbox-reg` | 逆向留档 + 池/导出（`docs/BLACKBOX-POOL.md`） |
| `moonai-reg` | 池 + 注册（挂在 deepai 设置页） |
| `novita-reg` | 池 + 余额 + 导入 Key（`docs/NOVITA-POOL.md`） |
| `wavespeed-reg` | 池 + Key 导入 |
| `zo-reg` | 池 + 探活 |
| `overchat-reg` | 仅骨架，未实现 |

## 六、共享基础设施

| 模块 | 作用 | 状态 |
| --- | --- | --- |
| `tools/linekit` | 通用注册引擎（Site / Session / Runner / Store / Push） | ✅ |
| `tools/mailhub` | 统一邮箱层：IMAP / Outlook(Graph→REST→IMAP) / Cloudflare / DuckMail | ✅ 20 项测试 |
| `tools/revcache` | worker 读自动逆向 overlay | ✅ 8 项 |
| `src/introspect.mjs` + `scripts/rev-watch.mjs` | 反代漂移监控 | ✅ |
| `scripts/rev-scan.mjs` | **20 条**注册机全景扫描（锚点 / 字段 / apikeys / gqlops / gqlhashes） | ✅ |
| `scripts/rev-upgrade.mjs` | 逆向升级看板：适用性 / 快照龄期 / worker 是否接 | ✅ 15/17 已接 |
| `tools/revcache/adapters.py`·`selectors.py` | worker 侧吃端点 / DOM 锚点 | ✅ 19 项测试 |
| `src/registrar-pool.mjs` | 注册机账号池 + 5 个管理面路由 | ✅ 9 项 |
| `tools/captcha-solver` | Turnstile 求解器（vendored） | ⚠️ 需运行环境 |
| `tools/captchahub` | 7 种验证码 / 4 类 provider / PX 两步 / token 缓存 | ✅ 26 项测试 |

## 七、待配置 23 项

| 状态 | 数量 | 代表项 |
| --- | --- | --- |
| ✅ solved | 3 | `agnes-captcha`、`unorouter-key-path`、`amd-course-exam` |
| 🟡 open | 15 | `mail-domain`、`register-proxies`、`apple-signup-phone`、`cleverai-appcheck`、`giteeai-tokens`、`amd-account`、`captcha-solver-runtime`、`admin-token` … |
| ⛔ blocked | 5 | `cerebras-key-path`、`opencode-key-path`、`requesty-key-path`、`jev-key-path`、`amd-approval` |

完整字段（含修法）见 [`PENDING-CONFIG.md`](PENDING-CONFIG.md)。

## 八、一句话结论

**反代已经成规模**（10 条真反代 + 匿名线），**注册机只差外部凭据**：
`kilo` 是唯一完全免注册的（匿名免费），`agnes`/`gabai`/`unorouter` 注册链全通，
`aws`/`apple` 的代码链完整、卡在**账号/IP 层面的外部条件**（WAF 挑战、Apple 锁定）。
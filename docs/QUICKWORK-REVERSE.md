# AWS Quick（quickwork）逆向报告 + 会话中继

> 目标：判断 `C:\Users\l\AppData\Local\Programs\quickwork`（AWS Quick v1.2.4759）
> 能不能做"注册机 + 号池 + 反代"。
>
> 结论先给：**没有注册机。** 但可以做**会话中继**，代码已落地。

## 一、逆向方法

`resources/app.asar` 194 MB，用 `scripts/asar.mjs`（自写的最小 ASAR 解析器，只读头部、
按需取单个文件）直接读，不需要 `npx asar` 或解包整包：

```bash
node scripts/asar.mjs list                          # 列出 5536 个文件（按大小）
node scripts/asar.mjs cat package.json               # 读单文件
node scripts/asar.mjs extract dist/main              # 只解某个前缀
node scripts/asar.mjs grep "quick\\.aws\\.com"       # 全包搜索
```

> ASAR 头部格式：`[u32=4][u32=pickleSize][u32=4][u32=jsonLen][json…][padding]`，
> 数据从 `8 + pickleSize` 开始。踩过一次坑（把 0 偏移当成 headerLen），记在脚本注释里。

## 二、发现的结构

| 项 | 值 |
| --- | --- |
| 产品名 / 版本 | `AWS Quick` v1.2.4759（Electron 22+，`node>=22.12`） |
| 主进程 | `dist/main/index.js`（218 KB）、`nook-auth.js`（74 KB）、`nativeRoutes.js`（168 KB） |
| 渲染进程 | `dist/renderer/assets/startup-*.js`（7.4 MB） |
| 公网站点 | `quick.aws.com` |
| 内部域 | `aws-quick-work.beta.harmony.a2z.com`、`code.amazon.com` |
| 模型侧 | `bedrock-agentcore.us-west-2.amazonaws.com`（SigV4） |
| 数据侧 | `quicksight.aws.amazon.com` |
| 本地服务 | asset / sandbox / hypervisor(agent WS) / **outpost** |

### 认证模型（关键，不是 API Key）

```
渲染进程 → http://localhost:8780 (outpost)  ← Authorization: Bearer <instance token>
                ↓ SigV4 签名
          bedrock-agentcore / quicksight
```

`nook-auth.js` 原文：

```js
const token = _instanceToken;
if (!token) return { error: 'no_session', detail: 'no_instance_token' };
const outpostUrl = `http://localhost:${process.env.QUICKWORK_OUTPOST_PORT || '8780'}`;
fetch(..., { headers: { Authorization: `Bearer ${token}` } });
```

本地路由（逆向所得）：`/local/invoke_tool`、`/local/disabled-skills`、
`/local/code-mode/credentials`、`/local/code-mode/grants`、`/local/dev-mode/pty`、`/local/device_shell/`。

## 三、为什么没有注册机（实测）

```bash
python -m quickwork_reg probe
```

```
/            → 302  https://quick.aws.com:443/sn/start
/signup      → 302  https://quick.aws.com:443/sn/start
/login       → 302  https://quick.aws.com:443/sn/start
/api/v1/connect      → 404
/api/v1/oauth/token  → 404
```

`/sn/start` 是 **ServiceNow SSO** 入口，`/signup` 和 `/login` 一样被重定向过去 —— 没有注册页。
`bundle` 里的 `SIGN_UP` / `signUp` 只是第三方连接器（MCP）的"去注册该服务"文案，
`/api/v1/connect`、`/api/v1/oauth/token` 是那些连接器的 OAuth，不是 Quick 自己的账号体系。

| 问题 | 结论 |
| --- | --- |
| 能邮箱注册吗 | ❌ 无注册入口 |
| 有公开 API Key 吗 | ❌ 只有 instance token + SigV4 |
| 能批量开号吗 | ❌ 账号来自企业 IdP / 内部 harmony 域 |
| 能做什么 | ✅ **会话中继**：复用已登录会话，包成网关一条线 |

## 四、已实现：会话中继线

```
tools/quickwork-reg/     worker：probe / doctor / add / test / list / export
src/quickwork-pool.mjs   会话池（dcg.pool/quickwork@1）+ 中继 + 探活
/api/admin/quickwork/*   管理面：status / pool / pool/import / pool/export / test
/quickwork/v1/*          中继面：OpenAI 形状 → 该会话的本地 outpost
```

### 用法

```bash
# 1) 先确认云端确实是 SSO、本地 outpost 在不在
python -m quickwork_reg probe

# 2) 从运行中的 Quick 客户端拿 instance token
#    开发者工具 → Network → 任意 outpost 请求 → Authorization: Bearer …
python -m quickwork_reg add --token "<instance token>" --label laptop --outpost http://localhost:8780

# 3) 验证
python -m quickwork_reg test

# 4) 网关侧
POST /api/admin/quickwork/pool/import  {"label":"laptop","apiKey":"<token>","outpost":"http://localhost:8780"}
GET  /api/admin/quickwork/status
POST /api/admin/quickwork/test
GET  /quickwork/v1/...                 # 带 sk-dcg-… 调用，转发到你本机 outpost
```

中继映射：`/quickwork/v1/chat/completions` → outpost 的 `/local/invoke_tool`
（逆向里唯一确认的推理入口），其它路径原样透传方便调试。

### 设计取舍

- **token 只给预览**：`maskQuickworkSession` 会截成 `eyJhbGci…load`，池视图不回显完整值。
- **池里存 outpost**：会话线必须知道"往哪发"，所以 `LinePool` 现在保留 `outpost` 字段。
- **失败即降权**：401/403/5xx 记 `healthy=false`，下次 `pick()` 跳过。

## 五、验证

```bash
python -m pytest tools/quickwork-reg/tests -q     # 10 项：解析/掩码/探活/能力门槛/落库
node --test tests/quickwork.test.mjs              # 7 项：池/掩码/管理面/中继/真起 outpost 探活
```

# OhMyCaptcha：原生本地打码

> 上游：[shenhao-stu/ohmycaptcha](https://github.com/shenhao-stu/ohmycaptcha)（MIT）
> 一句话：把「打码」从「买第三方 API」变成「本机跑一个服务」。

## 一、为什么接它

之前 `captchahub` 的打码链路是：

```
真浏览器（免费，但过不了点图题）
  → 本地 Turnstile solver（只覆盖 turnstile）
  → 2captcha 兼容外部服务（能用，但按次收费 + 出网）
  → 手工
```

缺的是「**点图题** + **不花钱** + **不出网**」这三件事的交集。
OhMyCaptcha 正好补这块：Playwright 过 Turnstile / hCaptcha / reCAPTCHA v2/v3，
视觉模型做点图题分类和图片识别，接口是 YesCaptcha 协议。

## 二、它是什么

一个 FastAPI 服务，暴露 19 种任务类型：

| 类别 | 任务类型 |
| --- | --- |
| reCAPTCHA v3 | `RecaptchaV3TaskProxyless` / `M1` / `M1S7` / `M1S9` |
| reCAPTCHA v3 Enterprise | `RecaptchaV3EnterpriseTask` / `M1` |
| reCAPTCHA v2 | `NoCaptchaTaskProxyless` / `RecaptchaV2TaskProxyless` / `RecaptchaV2EnterpriseTaskProxyless` |
| hCaptcha | `HCaptchaTaskProxyless` |
| Turnstile | `TurnstileTaskProxyless` / `M1` |
| 图片识别 | `ImageToTextTask` / `Muggle` / `M1` |
| 图片分类 | `HCaptchaClassification` / `ReCaptchaV2Classification` / `FunCaptchaClassification` / `AwsClassification` |

协议和 YesCaptcha 完全一致：

```
POST /createTask      {clientKey, task:{type, websiteURL, websiteKey, …}} → {taskId}
POST /getTaskResult   {clientKey, taskId} → {status:"ready", solution:{token}}
POST /getBalance      {clientKey} → {errorId:0, balance:99999}
GET  /api/v1/health
```

## 三、装 & 跑

```bash
npm run ohmy -- status      # 看状态
npm run ohmy -- install     # 克隆 + venv + 依赖 + Chromium（约 3-5 分钟）
npm run ohmy -- start       # 后台起
npm run ohmy -- stop        # 停
npm run ohmy -- config      # 看配置
```

或者面板：**注册机 → 设置 → OhMyCaptcha（本地打码）**

目录约定：

| 路径 | 内容 |
| --- | --- |
| `vendor/ohmycaptcha/` | 上游仓库（gitignore） |
| `vendor/ohmycaptcha/.venv/` | 独立 venv |
| `data/ohmycaptcha.json` | 配置（0600） |
| `data/ohmycaptcha.log` | 运行日志 |

默认端口 **8901**（8000 容易被别的服务占）。

## 四、模型后端

OhMyCaptcha 有两套模型后端：

| 变量 | 用途 | 默认 |
| --- | --- | --- |
| `LOCAL_BASE_URL` | 图片任务（高速） | `http://127.0.0.1:30000/v1` |
| `LOCAL_MODEL` | 本地视觉模型 | `Qwen/Qwen2.5-VL-3B-Instruct` |
| `CLOUD_BASE_URL` | 复杂推理（可选） | 空 |
| `CLOUD_MODEL` | 云端模型 | 空 |

**只做 Turnstile / hCaptcha / reCAPTCHA v2 不需要任何模型** —— 那三条完全靠 Playwright，
装完就能用。点图题才需要视觉模型。

### 实测结论：两种玩法只有一种现在能用

本机实测了两条路，结论很明确：

| 方案 | 结果 |
| --- | --- |
| **借网关**（`localBaseUrl: http://127.0.0.1:8787/v1`） | ❌ **不可用** |
| **真本地 Ollama** | ✅ 可行（服务器部署时跑） |

为什么借网关不行 —— 拿一张写着 `HELLO 7391` 的图去问，四个模型全部：

```
qwen-3.8-flash     finish=length content=''
gpt-6-luna         finish=length content=''
muse-ember         finish=length content=''
glm-5.3-flash      finish=length content=''
```

`finish=length` + 空 content = 要么根本不看图片（把图片部分丢了），
要么把 token 全花在 reasoning 上。总之靠不住。

### 玩法 A：真本地（Ollama）

**为什么不是 SGLang / vLLM**：这两个都没有官方 Windows 支持。本机是 Windows，
Ollama 有原生安装包，装完就是一个 OpenAI 兼容端点（`/v1`），最省事。

```bash
npm run vlm -- status     # 看装没装、模型有没有
npm run vlm -- install    # 静默安装（需要先下 OllamaSetup.exe）
npm run vlm -- start      # 后台起（:11434）
npm run vlm -- pull       # 拉 qwen2.5vl:3b（约 3.2GB）
npm run vlm -- use        # 把 OhMyCaptcha 指过去
```

`use` 之后要重启 OhMyCaptcha：

```bash
npm run ohmy -- stop && npm run ohmy -- start
```

硬件参考：RTX 5060 Laptop 8GB，`qwen2.5vl:3b` 的 Q4 量化刚好放得下。

### 玩法 B：SGLang / vLLM（Linux 服务器）

服务器上就正常用 SGLang：

```bash
python -m sglang.launch_server --model-path Qwen/Qwen2.5-VL-3B-Instruct --port 30000
```

配置里 `localBaseUrl` 指 `http://127.0.0.1:30000/v1` 即可。

### 一个坑：模型端点不可达会拖慢启动

OhMyCaptcha 启动时要初始化两个模型客户端。端点连不上时它会**重试**，
每次重试要等满 `CAPTCHA_TIMEOUT`：

| `CAPTCHA_RETRIES` | 启动耗时（模型不可达） |
| --- | --- |
| 3（上游默认） | **108 秒** |
| 1（我们改成这个） | **26 秒** |

所以：

1. 默认 `captchaRetries` 改成 **1**
2. `start` 改成**轮询健康检查**（`waitUntilHealthy`，最多 180s），不再用固定 sleep
3. 模型还没装时，`localBaseUrl` 指向一个「立刻拒绝」的端口（30000），
   而不是「连得上但不响应」的端口 —— 后者每次都要等满超时

## 五、接进 captchahub

新增 provider `ohmycaptcha`，默认链变成：

```
浏览器 → OhMyCaptcha → 本地 solver → 外部服务 → 手工
```

排名第二的理由：本机自建、不花钱，而且能处理浏览器过不去的点图题。

```python
from captchahub import Hub

hub = Hub()   # 默认就带 ohmycaptcha
out = hub.solve("turnstile", {"url": "https://x", "sitekey": "0x4AAA…"})
print(out.ok, out.token, out.provider)
```

CLI：

```bash
python -m captchahub solve --kind turnstile --url https://x --sitekey 0xAAA
python -m captchahub solve --kind turnstile --no-ohmy ...   # 临时跳过
python -m captchahub status                                  # 看链上都有谁
```

## 六、kind ↔ task.type 映射

| captchahub kind | OhMyCaptcha task.type |
| --- | --- |
| `turnstile` | `TurnstileTaskProxyless` |
| `hcaptcha` | `HCaptchaTaskProxyless` |
| `recaptcha_v2` | `RecaptchaV2TaskProxyless` |
| `image_grid`（family=hcaptcha） | `HCaptchaClassification` |
| `image_grid`（family=recaptcha） | `ReCaptchaV2Classification` |
| `image_grid`（family=funcaptcha） | `FunCaptchaClassification` |
| `image_grid`（family=aws） | `AwsClassification` |
| `aws_waf` | `AwsClassification` |
| `funcaptcha` / `px` | **不支持**（只能做分类，换不出 token） |

## 七、结构化结果

点图题和图片识别没有 token，返回的是 `objects` / `text`。为此给
`ProviderResult` 加了 `structured` 标记：

```python
ProviderResult.ok  # token 非空 OR structured=True
```

`hub.solve` 只缓存有 token 的结果 —— 点图答案是一次性的，缓存了也没用。

## 八、实测

服务：

```
GET /api/v1/health → 200
{
  "status": "ok",
  "supported_task_types": [ ...19 种... ],
  "browser_headless": true,
  "local_model": "Qwen/Qwen3.5-2B"
}
```

余额（本地服务是固定值，纯粹用来探活）：

```
POST /getBalance → {"errorId":0,"balance":99999.0}
```

**真实打码**（Cloudflare 官方测试 sitekey，永远通过）：

```
POST /createTask → {"errorId":0,"taskId":"faa83ee9-…"}
POST /getTaskResult → {"errorId":0,"status":"ready","solution":{"token":"…21 字符…"}}
```

走网关：

```
POST /api/admin/captcha/ohmy/solve → 200, ok=true, token 21 字符
```

## 九、踩过的坑

### 1. `NO_PROXY` 带 `[::1]` → 启动即崩

系统 `NO_PROXY=localhost,127.0.0.1,.local,::1,[::1]`。
httpx 解析时把 `[::1]` 当成了 URL：

```
ValueError: invalid literal for int() with base 10: ':1]'
```

修法：启动子进程时覆盖成干净值 `localhost,127.0.0.1,.local,::1`。
本地服务本来也不该走代理。

### 2. 端口 8000 被占

本机 8000 有别的服务在听。默认改 **8901**。

### 3. `spawn` 的 stdio 不能直接传 `WriteStream`

`createWriteStream` 是异步打开的，fd 还是 `null`：

```
TypeError [ERR_INVALID_ARG_VALUE]: The argument 'stdio' is invalid.
```

改成 `openSync(path, "a")` 拿 fd，spawn 完再 `closeSync`。

### 4. 安装必须后台跑

pip + Chromium 要 3-5 分钟。同步等会把 HTTP 请求挂死（网关默认 30s 超时）。
改成 `POST /install` 立刻返回 202，进度靠 `GET /api/admin/captcha/ohmy` 轮询。

## 十、autopilot 守护

autopilot 每轮检查一次：

- 已装但没跑 → 自动拉起，等 12 秒确认
- 没装 → 不管（第一次安装是人工决定）
- 拉不起来 → 告警

```
一轮结束：健康 2/2，池异常 0，补池 0，导出清理 0，缓存清理 0，打码 OK，data 50.3MB
```

配置里 `"ohmyAutoStart": false` 可以关掉。

## 十一、回归

| 套件 | 条数 | 覆盖 |
| --- | --- | --- |
| `tests/ohmycaptcha.test.mjs` | 10 | 配置读写、env 映射、NO_PROXY 覆盖、路径约定 |
| `tools/captchahub/tests/test_ohmy.py` | 18 | 任务类型映射、token/结构化结果、错误码、探活 |

```bash
npm run test:ohmy
```

## 十二、接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/admin/captcha/ohmy` | 状态 + 安装进度 |
| GET/POST | `/api/admin/captcha/ohmy/config` | 读/改配置 |
| POST | `/api/admin/captcha/ohmy/install` | 安装（202 + 后台跑） |
| POST | `/api/admin/captcha/ohmy/start` | 启动 |
| POST | `/api/admin/captcha/ohmy/stop` | 停止 |
| POST | `/api/admin/captcha/ohmy/solve` | 直接打一次（排障） |

Open WebUI 侧对应 `/api/v1/deepai/captcha/ohmy*`。

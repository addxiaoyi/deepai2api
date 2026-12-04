# 打码平台接入（腾讯防水墙）

> 适用：agnes 这类「腾讯 tcaptcha 点选」注册线。本地自研尝试过四轮（模板 / ORB / SIFT / DINOv2），
> 离线能做到 3/3，线上稳定性不够 —— 这条线改用按次付费的打码服务。

## 一、支持哪些平台（实测核对过）

**先纠正一个常见误解**：YesCaptcha 和 CapSolver 的任务表里**都没有腾讯防水墙** ——
它们主打 reCAPTCHA / hCaptcha / Turnstile / GeeTest。腾讯要单独找支持它的平台。

| 平台 | 腾讯单价 | 协议 | 备注 |
|---|---|---|---|
| **NexCaptcha**（推荐） | **$4.49 / 千次**（≈¥0.032/次） | **2captcha 兼容**，`TencentTaskProxyless` | 成功率 98.7%，中位 6.0s，P95 13.6s；送免费测试额度；支持支付宝/微信 |
| EveryInfra | **$2.5 / 千次**（≈¥0.018/次） | 自有协议 `POST /api/v1/captcha` | 更便宜，但要另写一个 provider（约 40 行） |
| 其它 | — | — | 需自行核对是否支持 Tencent |

**结论**：要「零改造 + 稳」选 NexCaptcha；要「极致便宜」选 EveryInfra，我给它写个适配器即可。

腾讯必填两个参数：`websiteURL`（注册页地址）+ `appId`（页面里的 `CaptchaAppId`，9~10 位纯数字）。

## 二、配置

在两个地方加环境变量（网关和注册机子进程都要）：

```bash
CAPTCHA_KEY=你的key
CAPTCHA_BASE=https://api.yescaptcha.com
```

- 网关：`/etc/deepai2api/env`（systemd `EnvironmentFile`）
- 注册机：同进程继承，或用 `export`

> `CAPTCHA_KEY` 为空时，`--captcha hub` 会直接报 `没有 CAPTCHA_KEY`，不会静默失败。

## 三、用法

```bash
python -m agnes_reg run -n 1 \
  --mail-provider pool \
  --captcha hub \
  --json
```

`--captcha` 现在有五个值：

| 值 | 行为 |
|---|---|
| `none` | 不处理验证码（用于不要码的线） |
| `manual` | 人工给 `--ticket/--randstr` |
| `browser` | 本地 Camoufox 开浏览器截票据 |
| **`hub`** | **走打码平台（本文档）** |
| `auto` | 先 hub，失败再 browser |

## 四、一次调用的开销

腾讯点选在 yescaptcha 大约 **¥0.01~0.03/次**。

按每天注册 100 个号算：￥1~3/天。相比自研投入的工时，这个成本可以忽略。

## 五、验证链路是否通

不配 key 也能验证「管路」：

```bash
cd /opt/deepai2api
PYTHONPATH=tools/captchahub .venv/bin/python -c "
import captchahub, json
print(json.dumps(captchahub.solve('tencent', {'url':'https://platform.agnes-ai.cn/login'}, timeout=20), ensure_ascii=False))
"
```

预期（没配 key）：

```json
{"ok": false, "kind": "tencent", "provider": "manual", "status": "need_manual",
 "attempts": [
   {"provider": "external", "status": "provider_unavailable", "error": "没有 CAPTCHA_KEY"},
   {"provider": "manual",   "status": "need_manual", "error": "没有手工 token"}
 ]}
```

配上 key 后再跑，`attempts[0].status` 应变成 `ok`，`token` 形如 `tr03ABC...#@xyz`。

## 六、返回值怎么用

腾讯要**两个字段**，打码服务一次给全，内部用 `#` 拼起来传输：

```
token = "ticket#randstr"
```

`linekit.captcha.from_hub()` 会拆开返回：

```python
{"ticket": "tr03ABC...", "randstr": "@xyz"}
```

这两个值直接进 `POST /api/verification?email=&purpose=register&ticket=&randstr=`。

## 七、故障排查

| 现象 | 原因 | 处理 |
|---|---|---|
| `没有 CAPTCHA_KEY` | 没配环境变量 | 配 `CAPTCHA_KEY` |
| `provider_unavailable` + HTTP 401 | key 无效 | 换 key |
| `status: error / errorCode` | 服务解不出（页面变了） | 看 `detail`，必要时换平台 |
| 超时 | 队列慢 | 调大 `--timeout`（默认 120s） |
| 拿到 token 但站点不认 | 票据与 IP 绑定 | 打码时带同一个代理（`TencentTask` 而非 Proxyless） |

# WebUI 设置页拆分总表（2026-12-01）

DeepAI Code 页反复"没拆干净"，本质是**一个页面装了多条线的功能**。
这份表是最终形态，也是以后加线时的对照清单。

## 一、拆分前后的对照

| 页签 | 拆分前在哪 | 现在只放什么 |
| --- | --- | --- |
| **DeepAI Code** | 什么都塞 | 网关 / 账号池 / 批量注册 / API Keys / 接到 Open WebUI / 模型目录 |
| **Pools → 注册机** | DeepAI 底部 | 只列 `kind=registrar` 的线（AWS / Apple） |
| **Pools → 反代线** | DeepAI 底部 | 只列 `kind=openai-relay` 的线 |
| **Pools → GPU / 代理池** | DeepAI 底部 | 只列 `kind=gpu-pool` 的线 |
| **Pools → 会话池** | DeepAI 底部 | 只列 `kind=session-pool` 的线 |
| **Pools → Poe 号池** | DeepAI 页里的 `<!-- poe pool -->` 190 行 | Poe 的池 + 注册 + 账号表 |
| **Pools → MoonAI** | DeepAI 页里的 `<MoonAI />` | MoonAI 的池 + 注册 + 接入 |
| **单线面板 → Clever AI** | `/admin/pools` 底部平铺 | Clever AI Hub 号池 + App Check 续期 |
| **单线面板 → Gab AI** | 同上 | Gab AI 号池 |
| **单线面板 → ProxyScrape** | 同上 | 代理抓取 / 检测 / 分享 |
| **单线面板 → JEV AI** | 同上 | JEV Key 池 + 签到 |
| **单线面板 → AMD 开发者云** | 同上 | GPU 实例 + 自动刷课 + 兑换 |
| **单线面板 → DeepAI 社交登录** | 同上 | Google / Apple 登录路线 |

## 二、技术实现

### 2.1 Pools.svelte 加 `only`

1838 行的 `Pools.svelte` 里平铺着 6 张卡片。加一个属性就能按需渲染：

```svelte
export let only = '';   // '' = 全部（总览页）

{#if !only}
	<!-- 总览 -->           ← 只有总览页显示
{/if}

{#if !only || only === 'cleverai'}
	<!-- Clever AI Hub -->
{/if}

{#if !only || only === 'gabai'}
	<!-- Gab AI -->
{/if}
...
```

页签里这样用：

```svelte
<div class="flex h-full min-h-0 flex-col overflow-y-auto pr-1">
	<Pools only="cleverai" />
</div>
```

**不复制代码**——6 张卡片的逻辑仍只有一份，只是渲染受控。
以后改 Clever AI 的卡片，六个入口同时生效。

### 2.2 分组

| 分组 | 页签 |
| --- | --- |
| Pools | 注册机 / 反代线 / GPU / 代理池 / 会话池 / Poe 号池 / MoonAI |
| 单线面板 | Clever AI / Gab AI / ProxyScrape / JEV AI / AMD 开发者云 / DeepAI 社交登录 |

「Pools」是**按种类看所有线**，「单线面板」是**按产品看一条线的全部功能**。
两种视角，不冲突。

## 三、验证：31 个页签逐个打开

`tools/revscan-browser/verify_all_tabs.py` 从 `SettingsModal.svelte` 里
自动读出所有 `admin:*` 页签（不手写清单），逐个打开并断言：

1. 面板里出现的关键标题
2. 没有 >=400 的响应（排除 Open WebUI 自己对 `/api/v1/channels/` 的 403）

结果：

```
✓ deepai          DeepAI Code | 网关 | 账号池 | 批量注册 · 自动入池 | API Keys
✓ registrars      号池 | Agnes AI
✓ relays          号池 | Agnes AI
✓ gpu-pools       号池 | Agnes AI
✓ session-pools   号池 | Agnes AI
✓ poe             Poe 号池（独立）
✓ moonai          MoonAI 号池 | 概览 | 编程工具接入 | 批量注册 | 手工导入
✓ cleverai        Clever AI Hub 号池
✓ gabai           Gab AI 号池
✓ proxyscrape     ProxyScrape 代理池 | 给其他设备使用
✓ jevai           JEV AI（jev-ai.org）
✓ amd-panel       AMD 开发者云（GPU）
✓ deepai-social   DeepAI · 社交登录路线（Google / Apple）
...
结论: 全部干净 ✓
```

**关键点**：单线面板里连"号池总览"表格都不显示了（`{#if !only}`），
每一页只有自己那一张卡片。

## 四、测试超时的真相

整包跑时 5-6 个测试报 `xxx job never finished`（10.9 秒）。查下来：

* **单独跑只要 1 秒就过** → `study starts a job that streams course events (1043ms)`
* 整包跑时多个 `node --test` worker 并行 + Python 冷启动 → 10 秒不够

这些测试的轮询上限是 `100 × 100ms = 10s`，太紧。
已统一放宽到 `300 × 100ms = 30s`（`scripts/relax-job-timeouts.py`）：

```
tests/amd-exam.test.mjs
tests/amd-study.test.mjs
tests/amd-vouchers.test.mjs
tests/deepai-social.test.mjs
tests/jevai-routes.test.mjs
```

放宽后：**28/28 全过**，整包 **625 python + 202 node 全绿**。

只改测试，不动产品代码。

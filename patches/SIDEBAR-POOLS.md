# 号池中心（独立侧边栏，不再挤在 DeepAI 设置里）

## 一、为什么改

以前所有线的号池/注册机卡片都挂在「设置 → DeepAI」底部：

* 一屏十几张卡片，找不到、点不准；
* 注册机（aws / apple）和反代线（jevai / agnes …）混在一起，语义不同；
* 想直接打开某条线，只能滚到底再翻。

现在拆成**独立页面 + 每条线一个地址**。

## 二、结构

```
/admin/pools              ← 号池中心（总览）
/admin/pools/<line>       ← 某条线的独立页面，如 /admin/pools/kilo
#/pools/<line>            ← 同上，hash 形式（不依赖服务端路由也能用）
```

| 文件 | 作用 |
| --- | --- |
| `src/lib/components/admin/Settings/AdminPoolsPage.svelte` | 号池中心外壳：标题 + LinePools + 各线专属卡片 |
| `src/lib/components/admin/Settings/LinePools.svelte` | 左栏选线 + 右栏该线页面（含 hash 同步、kind 分支） |
| `src/lib/components/admin/Settings/Pools.svelte` | 各线专属卡片（DeepAI 社交登录 / AMD 算力券 / Quickwork 会话 / 注册机） |
| `src/routes/(app)/admin/pools/+page.svelte` | `/admin/pools` 路由 |
| `src/routes/(app)/admin/pools/[line]/+page.svelte` | `/admin/pools/<line>` 路由 |

`DeepAI.svelte` 里只剩一个指路卡片，指向 `#/pools`。

## 三、左栏怎么分类

`GET /api/admin/lines` 现在返回**所有**线，带 `kind`：

| kind | 含义 | 面板表现 |
| --- | --- | --- |
| `openai-relay` | 真正的 `/v1` 反代线（jevai / agnes / requesty …） | 显示注册、导出 Key、应用、探针 |
| `registrar` | 注册机（aws / apple / kilo…） | 显示"账号池 + 注册"，隐藏 Key/应用表单 |
| `gpu-pool` | GPU 资源池（amd） | 显示实例/算力券入口 |
| `session-pool` | 会话池（quickwork） | 显示会话健康，没有 Key |

## 三点五、注册机的管理面（aws / apple）

`kind: registrar` 的线**不复用** OpenAI 反代的 `/api/admin/<line>/*`，而是独立一套
（因为存的是"注册出来的账号"，不是可直接调用的 Key）：

| 路由 | 作用 |
| --- | --- |
| `GET  /api/admin/registrars/<line>/status` | 线信息 + 池统计 + worker 是否存在 |
| `GET  /api/admin/registrars/<line>/pool?limit=` | 账号列表（**密码/TOTP/指纹全部打码**） |
| `POST /api/admin/registrars/<line>/pool/import` | 导入账号 `{email,password,totp,phone,metadata1,apiKey}` |
| `POST /api/admin/registrars/<line>/pool/export?format=jsonl\|keys` | 导出（`0600`） |
| `POST /api/admin/registrars/<line>/probe` | 能力探针：这条线还缺什么 |

`probe` 返回示例（aws）：

```json
{
  "ok": true,
  "workerPresent": true,
  "capability": [
    "需要邮箱 OTP 通道（--mail / --imap-*）",
    "需要 AMS captcha token（浏览器向导产生）",
    "需要手机号（--phone）"
  ]
}
```

面板里这些线**不显示**"注册/导出 Key"表单，只显示池子 + 跳转链接（见 `LinePools.svelte`
的 `kindLabel` 分支）。

## 三点八、按种类分栏 + 滚动修复（2026-11-29）

### 之前的两个问题

**① 滚不动**：`AdminPoolsPage` 根容器是 `flex flex-col` 但没有 `overflow-y-auto`，
而 Open WebUI 的设置弹层是 `overflow-hidden`。子级不自己滚，内容就被裁掉——
视觉上就是"页面卡住、滚轮没反应"。

```svelte
<!-- 错：父级 overflow-hidden，子级也没有滚动 -->
<div class="flex flex-col gap-4">

<!-- 对：子级自己滚，并且允许收缩 -->
<div class="flex h-full min-h-0 flex-col gap-4 overflow-y-auto pr-1">
```

同时 `LinePools` 的栅格要加 `min-h-0`，否则子元素会把父容器撑破（`min-h-0` 是 flex/grid 里的经典坑）。

**② 全挤在 DeepAI 里**：`DeepAI.svelte` 之前把 `<Pools />` 与 `<LinePools />` 都嵌在底部。
现在 `DeepAI.svelte` 里只剩一句指路卡片，真正的入口是：

```
/admin/pools                号池中心（全部）
/admin/pools/registrar      只看注册机
/admin/pools/openai-relay   只看反代线
/admin/pools/gpu-pool       只看 GPU 池
/admin/pools/session-pool   只看会话池
/admin/pools/<line>         单条线（如 kilo）
```

### 左栏按种类分组

`LinePools` 现在按 `kind` 渲染分组头（组名 + 数量），组内才是线：

```
注册机   4
  AWS 账号注册机
  Apple ID / iCloud
  …
反代线  12
  Kilo Code
  Agnes AI
  …
GPU 池   1
  AMD 开发者云
```

左栏自身是 `max-h-[60vh] overflow-y-auto`，右栏内容长了也不影响左栏位置。

### 侧边栏建议这样接（每种一个入口）

```svelte
<nav class="flex flex-col gap-1">
  <a class="rounded-md px-3 py-2 text-sm hover:bg-gray-100 dark:hover:bg-gray-800" href="/admin/pools">号池总览</a>
  <a class="rounded-md px-3 py-2 text-sm hover:bg-gray-100 dark:hover:bg-gray-800" href="/admin/pools/registrar">注册机</a>
  <a class="rounded-md px-3 py-2 text-sm hover:bg-gray-100 dark:hover:bg-gray-800" href="/admin/pools/openai-relay">反代线</a>
  <a class="rounded-md px-3 py-2 text-sm hover:bg-gray-100 dark:hover:bg-gray-800" href="/admin/pools/gpu-pool">GPU 池</a>
  <a class="rounded-md px-3 py-2 text-sm hover:bg-gray-100 dark:hover:bg-gray-800" href="/admin/pools/session-pool">会话池</a>
</nav>
```

没有路由组（`(app)`）的版本，把上面的 `/admin/pools/...` 换成 `#/pools/...` 也能用。

## 三点九、真正跑起来时踩到的三个坑（2026-11-30）

这一节是按"用户点开浏览器却看不到分栏"倒推出来的，**全是可复现的硬故障**。

### 坑 1：补丁从未被复制进 vendor

```
patches/files 里有 11 个文件，vendor 缺 6 个：
  Settings/AdminPoolsPage.svelte
  Settings/LinePools.svelte
  Settings/Pools.svelte
  Settings/MoonAI.svelte
  routes/(app)/admin/pools/+page.svelte
  routes/(app)/admin/pools/[line]/+page.svelte
```

所以之前无论怎么改 Svelte 源码，界面都不会变——**根本没进构建**。
（`[line]` 那个目录名带方括号，PowerShell 会当通配符，必须用 `-LiteralPath` 复制。）

```powershell
Copy-Item 'patches\files\*' vendor\open-webui -Recurse -Force
Copy-Item -LiteralPath 'patches\files\src\routes\(app)\admin\pools\[line]\+page.svelte' `
          -Destination 'vendor\open-webui\src\routes\(app)\admin\pools\[line]\+page.svelte' -Force
```

### 坑 2：这个 fork 不导出 `token` store

```
error during build:
src/lib/components/admin/Settings/LinePools.svelte (4:10):
"token" is not exported by "src/lib/stores/index.ts"
```

上游 Open WebUI 有 `token` store，这个分支没有；全仓用 `localStorage.token`
（见 `DeepAI.svelte` / `Evaluations.svelte`）。所以补丁必须写成：

```svelte
const token = () => localStorage.token ?? '';
```

已经有脚本负责这件事，改完补丁跑一次即可：

```bash
python scripts/fix-token-import.py
```

### 坑 3：少了 `DEEPAI_GATEWAY_TOKEN`，号池面板是空的

`/api/v1/deepai/lines` 回 **400**「还没配置网关管理口令」，
前端 `getLinesOverview` 拿到空 → 分组侧边栏有壳没内容（`groupCount: 0`）。

```bash
export DEEPAI_GATEWAY_URL=http://127.0.0.1:8787
export DEEPAI_GATEWAY_TOKEN=<网关启动时打印的 token>
```

补齐后：

```
/api/v1/deepai/lines -> 200, lines: 22
```

## 三点九五、一键启动

```powershell
pwsh -File scripts\start-webui.ps1
# 或
pwsh -File scripts\start-webui.ps1 -Port 3001 -GatewayToken mytoken
```

脚本会把 `WEBUI_SECRET_KEY / DATA_DIR / VECTOR_DB / OPENAI_API_BASE_URL /
DEEPAI_GATEWAY_URL / DEEPAI_GATEWAY_TOKEN` 一次设好——**这六个少一个就白屏或 400**。

### 实测结果（Playwright 自动化核对，不是肉眼）

```json
{
  "url": "http://127.0.0.1:3000/admin/pools#/pools/agnes",
  "tabs": 1, "rail": 1, "groupCount": 4,
  "groups": [
    {"id": "registrar",    "text": "注册机 | 2 | AWS 账号注册机 | Apple ID / iCloud"},
    {"id": "openai-relay", "text": "反代线 | 17 | Agnes AI | Kilo Code | One AI API Key | Quadcode AI | …"},
    {"id": "gpu-pool",     "text": "GPU 池 | 2 | ProxyScrape 代理池 | AMD 开发者云"},
    {"id": "session-pool", "text": "会话池 | 1 | AWS Quick（会话中继）"}
  ],
  "tabLabels": ["全部", "注册机", "反代线", "GPU 池", "会话池"]
}
```

核对脚本：`tools/revscan-browser/verify_pools_ui.py`
（先调 `/api/v1/auths/signin` 拿 JWT → 注入 `localStorage.token` → 打开页面点数）。

## 四、接入 Open WebUI

1. 把 `patches/files/src/**` 覆盖到你的 Open WebUI 源码树（保持相对路径）。
2. 前端侧边栏加一条入口（二选一）：

**A. 侧边栏原生条目** —— 在 `src/lib/components/layout/Sidebar.svelte` 的菜单数组里加：

```svelte
<a
  class="flex items-center gap-2 rounded-md px-3 py-2 text-sm hover:bg-gray-100 dark:hover:bg-gray-800"
  href="/admin/pools"
>
  <span>号池中心</span>
</a>
```

**B. 设置页 tab** —— 在 `src/routes/(app)/admin/settings/+page.svelte` 的 tabs 里加：

```svelte
<Tab id="pools" title="号池中心" />
```

然后在 tab 内容区渲染：

```svelte
{#if $selectedTab === 'pools'}
  <AdminPoolsPage />
{/if}
```

3. 路由文件已按 `(app)/admin/pools` 放置；若你的版本没有 `(app)` 组，把它挪到
   `src/routes/admin/pools/`（去掉括号目录）即可。

## 五、验证

```bash
node scripts/validate-svelte.mjs         # 7 个组件全部编译通过
node --test tests/fork-pools-surface.test.mjs   # 断言：独立页面 + 无重复挂载 + kind 分支 + hash 路由
node --test tests/lines-routes.test.mjs         # 断言：/api/admin/lines 返回全部 kind
```
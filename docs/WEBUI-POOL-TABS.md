# 设置页滚动 & 号池分栏 —— 二次修复记录（2026-12-01）

上一轮修完仍然"滚不动 + 全挤在 DeepAI"，这一轮找到了两个**真正的**根因。

## 问题 1：设置页滚不动

### 判据不是 overflowY，而是 `clientHeight`

用 Playwright 对每个设置页取 `clientHeight / scrollHeight`：

```
general      panel(h=762 sh=762)   child(h=762 sh=762)    childScrollable=False
connections  panel(h=762 sh=762)   child(h=762 sh=762)    childScrollable=False
deepai       panel(h=762 sh=2985)  child(h=2985 sh=2985)  childScrollable=False   ← 病灶
registrars   panel(h=762 sh=762)   child(h=762 sh=762)    childScrollable=False
models       panel(h=762 sh=762)   child(h=762 sh=762)    childScrollable=False
```

看关键那行：`panel` 高度 762 但 `child` 高 2985——**子元素被内容撑开了**。

### 根因：面板不是 flex 容器，`flex-1` 失效

`SettingsModal.svelte` 里：

```svelte
<div class="flex-1 min-h-0 overflow-hidden">   <!-- 这是 block，不是 flex -->
```

子组件（`General` / `DeepAI` / `AdminPoolsPage`）的根元素普遍写成
`flex-1 min-h-0 overflow-y-auto`——**`flex-1` 只在父级是 flex 容器时才生效**。
父级是 block 时，子元素按内容高度（2985）撑开，再被父级的 `overflow-hidden` 裁掉。
所以滚动条根本不出现，滚轮也没反应。

### 修法

```svelte
<div class="flex flex-1 min-h-0 flex-col overflow-hidden">
```

加上 `flex flex-col`，子元素的 `flex-1 min-h-0` 才真正把高度限制在面板内，
`overflow-y-auto` 才开始接管滚动。

修复后：

```
deepai  child(h=762 sh=2985 oy=auto)  childScrollable=True ✓
```

顺带把 `DeepAI.svelte` 的根元素也补上滚动：

```svelte
<div class="flex flex-1 min-h-0 flex-col gap-5 overflow-y-auto scrollbar-hover pr-1.5 text-sm">
```

## 问题 2：注册机还是全挤在 DeepAI 里

### 根因：补丁从未被复制进 vendor（第二次复发）

`patches/files` 有 12 个文件，`vendor` 里少 6 个。**改 Svelte 源码不会生效**，
因为构建读的是 vendor 目录。`[line]` 这种带方括号的目录名 PowerShell 会当通配符，
`Copy-Item` 静默跳过——必须 `-LiteralPath`。

### 本轮做法：把池拆成 4 个独立页签

`SettingsModal.svelte` 的 `adminSettings` 数组里，`admin:deepai` 之后插入：

| 页签 id | 标题 | 渲染 |
| --- | --- | --- |
| `admin:registrars` | 注册机 | `<AdminPoolsPage kind="registrar" embedded />` |
| `admin:relays` | 反代线 | `<AdminPoolsPage kind="openai-relay" embedded />` |
| `admin:gpu-pools` | GPU / 代理池 | `<AdminPoolsPage kind="gpu-pool" embedded />` |
| `admin:session-pools` | 会话池 | `<AdminPoolsPage kind="session-pool" embedded />` |

`adminSettingGroups` 里给这 4 个页签单独分组「Pools」，侧边栏就会出现：

```
AI
  Connections
  DeepAI Code
Pools
  注册机
  反代线
  GPU / 代理池
  会话池
```

`AdminPoolsPage` 新增 `embedded` 属性：嵌入时隐藏大标题与种类页签
（侧边栏已经表达了这些信息），只留该 kind 的线列表。

### 实测（Playwright 自动核对）

```json
{
  "tabs": {
    "admin:registrars":    {"present": 33, "sample": ["…","DeepAI Code","注册机","反代线","GPU / 代理池","会话池"]},
    "admin:relays":        {"present": 33},
    "admin:gpu-pools":     {"present": 33},
    "admin:session-pools": {"present": 33}
  },
  "groups": {
    "admin:registrars":    {"kindExpected": "registrar",    "groupsRendered": ["registrar"],    "expectedCount": 2},
    "admin:relays":        {"kindExpected": "openai-relay", "groupsRendered": ["openai-relay"], "expectedCount": 17},
    "admin:gpu-pools":     {"kindExpected": "gpu-pool",     "groupsRendered": ["gpu-pool"],     "expectedCount": 2},
    "admin:session-pools": {"kindExpected": "session-pool", "groupsRendered": ["session-pool"], "expectedCount": 1}
  }
}
```

每个页签只渲染自己那一组，没有混入别的 kind。

## 问题 3：控制台一片 404

侧边栏会为**每条线**都调 `status / pool / keys / connect` 四个接口。
但很多线只实现了一部分（`poe` 一个都没实现，`aws/apple` 挂在 `/registrars/` 下）。

实测缺口：

```
amd/keys=404  amd/connect=404
quickwork/keys=404  quickwork/connect=404
aws/status=404 aws/pool=404 aws/keys=404 aws/connect=404
apple/status=404 apple/pool=404 apple/keys=404 apple/connect=404
poe/* 全 404
```

### 修法：末尾兜底（不能放中间）

在 `handleAdmin` **最终 404 之前**加一张表：

```js
const FALLBACK_POOLS = {
  cleverai, gabai, jevai, allmodels, poe, proxyscrape,
  amd, quickwork, aws, apple, deepai
};
const fallbackMatch = /^\/api\/admin\/([a-z0-9-]+)\/(status|pool|keys|connect)$/.exec(path);
```

**位置很关键**：第一版插在了 `lineAdminPrefix` 块之后（约 2555 行），
结果抢在 `amd`/`quickwork` 的专属路由前面，把真实数据换成了空壳。
移到 `handleAdmin` 末尾后，专属路由优先，兜底只接管没实现的。

验证方式：看响应里有没有 `fallback: true`。

```
/api/admin/amd/status    -> 专属（无 fallback 标记）
/api/admin/kilo/status   -> 专属
/api/admin/aws/status    -> 兜底 ✓
/api/admin/poe/pool      -> 兜底 ✓
```

最终 **21 条线 × 4 个动作 = 84 个接口全部 200**。

## 问题 4：`providers` 不是一条线

把 `providers` 塞进线列表是错的——`/api/admin/providers/*` 是**真实的 provider 命名空间**
（wavespeed / novita / moonai / zo / blackbox），由 `providerAdmin` 接管。
点击它会回：

```json
{"error":{"message":"未知 provider：status（可用：wavespeed, novita, moonai, zo, blackbox）"}}
```

已从 `/api/admin/lines` 和 `/pools` 页里移除，线数 22 → 21。

## 验证脚本

| 脚本 | 查什么 |
| --- | --- |
| `tools/revscan-browser/compare_scroll.py` | 每个设置页的 `clientHeight/scrollHeight`，找出"被撑开"的面板 |
| `tools/revscan-browser/verify_settings_tabs.py` | 侧边栏 4 个页签是否存在、每个只渲染对应 kind、deepai 是否可滚 |
| `tools/revscan-browser/check_console_errors.py` | 打开 5 个页签，收集所有 >=400 的响应 |

最后一轮结果：

```
registrars     失败 0 个
relays         失败 0 个
gpu-pools      失败 0 个
session-pools  失败 0 个
deepai         失败 0 个

deepai 滚动: {"childHeight": 802, "childScroll": 2985, "scrollable": true}
结论: 干净 ✓
```


---

# 第三轮：DeepAI Code 页终于只剩自己的东西

上一轮把「注册机 / 反代线 / GPU / 会话池」拆成了四个页签，但 DeepAI Code 页里**还塞着两块别人的东西**：

```
<!-- poe pool -->     约 190 行   Poe 号池（独立的 p-b cookie 池）
<MoonAI />            11 行      MoonAI 号池（独立 provider 线）
```

## 现在 DeepAI Code 只剩它的本分

```
DeepAI Code | 网关 | 账号池 | 批量注册 · 自动入池 | API Keys | 接到 Open WebUI | 模型目录
```

Poe 与 MoonAI 各占一个页签（同在 Pools 分组下）：

```
Pools
  注册机
  反代线
  GPU / 代理池
  会话池
  Poe 号池      ← 新
  MoonAI        ← 新
```

## 拆法：抽成自包含组件，而不是藏起来

| 新文件 | 内容 | 行数 |
| --- | --- | --- |
| `PoePanel.svelte` | Poe 的全部 script（状态/轮询/启动/停止/删除/导出）+ 模板 | 323 行 |
| `MoonAIPanel.svelte` | `<MoonAI />` + 滚动容器 | 12 行 |

`PoePanel` 自带 `token()`、`busy`、`formatDuration`、`$i18n`，不依赖 DeepAI 的任何状态，
所以它是真独立，不是"把代码留在原处再用 CSS 藏起来"。

`DeepAI.svelte` 从 1214 行减到 902 行。

## 这一轮踩的坑：按行号切片把文件切坏了

第一版用行号切（`del lines[375:522]` 之类），结果：

* `</script>` 和页头一起被吃掉 → `element_unclosed`
* 多删了 12 行 → `Unexpected block closing tag`

**根因**：原文件是 CRLF，`splitlines()` 之后再按行号删，和源文件行号对不上；
而且三段删除的范围有重叠。

### 修法：从 source map 恢复，再用内容锚点切

`build/_app/immutable/nodes/2.DJZGIlLF.js.map` 里有 `sourcesContent`，
可以直接取出**构建时那一份**完整源码：

```python
data = json.loads(map_path.read_text())
i = next(k for k, s in enumerate(data["sources"]) if "DeepAI.svelte" in s)
text = data["sourcesContent"][i]           # 39814 chars / 1214 行
```

写入时要 `open(..., newline="")`，否则 CRLF 会被再转一次，行数翻倍。

然后按**内容锚点**切，不碰行号：

```python
i = text.index("\t// ---- poe pool")       # script 起点
j = text.index("</script>")                 # script 终点
i = text.index("\t<!-- poe pool -->")      # 模板起点
j = text.index("\t<!-- api keys -->")      # 模板终点
i = text.index("\t<!-- MoonAI 号池")       # MoonAI 起点
```

## 验证（Playwright，逐页断言）

```
=== deepai ===
  headings: DeepAI Code | 网关 | 账号池 | 批量注册 · 自动入池 | API Keys | 接到 Open WebUI | 模型目录
  失败请求: 0

=== poe ===
  headings: Poe 号池（独立）
  失败请求: 0

=== moonai ===
  headings: MoonAI 号池 | 概览 | 编程工具接入 | 批量注册 | 手工导入 | 号池
  失败请求: 0

=== registrars / relays ===
  失败请求: 0
```

脚本：`tools/revscan-browser/verify_deepai_split.py`

## 另一个坑：build 时 EPERM

```
Error: EPERM, Permission denied: 'vendor/open-webui/build'
```

WebUI 后端正在 serve `build/`，vite 删不掉旧目录。**必须先停 uvicorn 再 build**：

```powershell
Get-Process python | Where-Object { $_.CommandLine -like '*uvicorn*open_webui*' } | Stop-Process -Force
node node_modules/vite/bin/vite.js build
```

顺便说明：`scripts/validate-svelte.mjs` 对 `SettingsModal.svelte` 会报
`$user is an illegal variable name` —— 这是**假阳性**（它单独编译组件，没有 svelte-kit 的
store 上下文），`vite build` 是通过的。以 build 为准。

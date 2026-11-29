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
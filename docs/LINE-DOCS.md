# 每条线的「名字 / 使用方法 / 注意事项 / 联动」

## 一、数据放在哪

`src/line-docs.mjs` —— 单开一个文件，不塞进 4000 行的 `server.mjs`。
改文案不用碰路由代码。

```js
agnes: {
  displayName: 'Agnes AI',
  tagline: '邮箱验证码即注册，注册完直接出 Key',
  registrar: { type: 'protocol', label: '协议注册机（tools/agnes-reg）', command: '…', target: 'agnes' },
  usage: ['点开始注册', '需要邮箱通道', '自动入池', '用 /agnes/v1/ 反代'],
  notes: ['发码要腾讯云验证码', '同域名有频率限制', '不需要手机号'],
  pool: { schema: 'dcg.pool/agnes@1', adminPath: '/api/admin/agnes' },
  relay: '/agnes/v1/',
  docs: 'docs/AGNES-POOL.md',
}
```

`/api/admin/lines` 统一用 `describeLine(id, row)` 合并进去，
所以**前端只调一个接口**就拿到全部说明。

## 二、注册机类型（4 种）

| type | 含义 | 例子 |
| --- | --- | --- |
| `protocol` | 纯 HTTP 能走完 | agnes / cerebras / requesty / amd / proxyscrape |
| `browser` | 需要真浏览器（Turnstile / 风控 / 点图） | oneai / quadcode / cleverai / gabai / jevai / allmodels / poe / aws / apple |
| `none` | 不需要注册 | kilo / pollinations / quickwork |
| `external` | 只能用已有账号导入 | giteeai |

面板上会显示徽章：`协议注册` / `浏览器注册` / `无需注册` / `手工导入`。

## 三、界面上的位置

### 3.1 号池右栏（LinePools）

选中一条线，标题下面就是说明卡：

```
Agnes AI   反代线   空闲   0 号 / 0 Key / 健康 0
┌─ 使用说明 ─────────────────────────────────┐
│ [协议注册] 协议注册机（tools/agnes-reg）      │
│ 邮箱验证码即注册，注册完直接出 Key             │
│ ▾ 使用方法（4 步）                            │
│   1. 在「注册机」或本页点「开始注册」           │
│   2. 需要邮箱通道（mailhub）                   │
│   3. 注册完自动入池                            │
│   4. 用网关 Key 调 /agnes/v1/chat/completions  │
│ ▸ 注意事项（3 条）                            │
│ 注册命令  cd tools/agnes-reg && python -m …   │
│ 详细文档 · 号池单独页 · 去注册机分类           │
└───────────────────────────────────────────┘
```

### 3.2 单线面板（Pools `only=` 模式）

Clever AI / Gab AI / ProxyScrape / JEV AI / AMD / DeepAI 社交登录
六张卡片各自顶部也有同样的说明卡（`deepai-social` 会映射到线上的 `deepai`）。

### 3.3 账号表新增「来源注册机」列

```
邮箱             Key        已验证   来源注册机           网关 Key
a@b.c            sk-abc…    是       协议注册机（agnes-reg） sk-dcg-…
```

这样一眼能看出"这个号是哪个注册机产出的"，排查问题不用再翻日志。

## 四、相互联动

| 联动 | 怎么走 |
| --- | --- |
| 说明 → 文档 | 卡片里「详细文档」直链 `docs/XXX-POOL.md` |
| 说明 → 号池页 | 「号池单独页」跳 `#/pools/<id>` |
| 说明 → 注册机分类 | 「去注册机分类」跳 `#/pools/registrar` |
| 注册机 → 号池 | 「开始注册」跑完自动入池，回本页刷新可见 |
| 号池 → 反代 | 「导出并接入」生成 `sk-dcg-…`，写进 Open WebUI |
| 号池 → 来源 | 账号表「来源注册机」列显示产出它的注册机 |
| 代理池 → 其它注册机 | proxyscrape 池可给其它线配出口 |

## 五、验证（Playwright 实测）

```
=== cleverai ===
  使用方法: True | 注意事项: True | 注册机徽章: True
  details: ['使用方法（3 步）', '注意事项（2 条）']

=== amd-panel ===
  使用方法: True | 注意事项: True | 注册机徽章: True

=== deepai-social ===
  使用方法: True | 注意事项: True | 注册机徽章: True

=== registrars（LinePools）===
  使用方法: True | 注意事项: True
  details: ['使用方法（4 步）', '注意事项（3 条）']
  片段: 使用说明 | 协议注册 | 协议注册机（tools/agnes-reg） | 邮箱验证码即注册…
```

脚本：`tools/revscan-browser/verify_line_docs.py`

## 六、维护方式

加一条新线时：

1. 在 `src/line-docs.mjs` 里加一项（`displayName` / `tagline` / `registrar` / `usage` / `notes`）
2. 在 `src/server.mjs` 的 `/api/admin/lines` 里把这条线加进数组
3. 前端不用改——`describeLine` 会自动补上说明

没有登记的线不会报错，`docsOf()` 会返回一个空壳（`未登记`），
面板照常渲染，只是没有说明卡。

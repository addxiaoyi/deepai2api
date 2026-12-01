# protoreg —— 通用协议注册机 + 号池（spec 驱动，对齐 new-api / sub2api）

## 一、为什么这么设计

前 21 条线里，每条注册机都是**一个 Python 包**（`tools/*-reg/`）。加一条线的成本是：
写 `site.py` + `cli.py` + `session/runner` 适配 + 测试。

但对"纯 HTTP 能走完"的站点，这些代码 90% 是重复的——差异只在
**发哪个请求、带什么字段、从哪个路径取 token**。

所以 `protoreg` 把它们抽成**一份 JSON**：

```json
{
  "id": "agnes",
  "base": "https://platform-backend.agnes-ai.com",
  "apiBase": "https://api.agnes-ai.cn/v1",
  "steps": [
    {"name": "send_code", "method": "GET", "url": "{base}/api/verification",
     "query": {"email": "{email}", "purpose": "register", "ticket": "{captcha_ticket}"},
     "optional": true},
    {"name": "signup", "method": "POST", "url": "{base}/api/user/register",
     "json": {"email": "{email}", "password": "{password}", "code": "{code}"},
     "save": {"session": "data.token"}},
    {"name": "mint_key", "method": "POST", "url": "{base}/api/token",
     "headers": {"Authorization": "Bearer {session}"},
     "json": {"name": "dcg"}, "key": "data.key"}
  ]
}
```

**新增一条线 = 加一份 JSON**，不改代码。

## 二、spec 语法

| 字段 | 说明 |
| --- | --- |
| `id` / `name` | 线标识与显示名 |
| `base` / `apiBase` | 站点根 / OpenAI 兼容网关（导出时用 `apiBase`） |
| `steps[]` | 有序步骤 |
| `steps[].method` | GET/POST/PUT/PATCH/DELETE |
| `steps[].url` | 支持 `{base}` `{apiBase}` 与变量 |
| `steps[].json` / `form` / `query` / `headers` | 四种载荷，均支持变量 |
| `steps[].save` | `{变量名: 响应路径}`，如 `{"session": "data.token"}` |
| `steps[].key` | 响应里 Key 的路径；**命中即结束并成功** |
| `steps[].optional` | 失败也继续（用于"上游没公开的建 Key 步骤"） |
| `steps[].expect` | 允许的状态码，默认 `[200, 201]` |
| `captcha` | `{kind, sitekey, var}`，交给 `captchahub` |
| `pool` | `{models: [...], group}`，导出时填充 |

变量来源：

| 变量 | 谁提供 |
| --- | --- |
| `email` / `password` | CLI 参数 |
| `code` | `mailhub`（自动收码）或 `--code` 手填 |
| `captcha` | `captchahub`（浏览器 / 本地 solver / 外部）或 `--captcha-token` |
| 其它 | 上一步 `save` 产出 |

## 三、命令

```bash
python -m protoreg specs                 # 列出 spec
python -m protoreg validate              # 离线校验（不联网，报缺哪些变量）
python -m protoreg exporters             # 列出导出格式

# 跑一次（自动收码）
python -m protoreg run --site agnes --email you@dom.com --password 'Kq7#mZ2vLp9!aBx' \
  --mail '{"provider":"imap","host":"imap.your.host","user":"box@your.domain","password":"…","domain":"your.domain"}'

# 手工给码
python -m protoreg run --site agnes --email you@dom.com --password '…' --code 123456

# 看池子 / 导出
python -m protoreg pool
python -m protoreg export --format new-api --out out/newapi.json
python -m protoreg export --format sub2api --out out/sub2api.jsonl
python -m protoreg export --format plain --out out/keys.txt
```

## 三点五、直接推送到 new-api（不只是导文件）

```bash
python -m protoreg push --url http://127.0.0.1:3000 --token <管理员 access_token>   [--user-id 1] [--site agnes] [--group default] [--priority 0] [--weight 1]   [--skip-existing] [--dry-run]
```

### 两种请求体都兼容

new-api 各版本对建渠道的写法不一致，推送器**先发新版、422 再退回老版**，并把生效的写法记住：

| 形态 | 请求体 |
| --- | --- |
| 新版（带 mode） | `{"mode":"single","channel":{type,name,base_url,key,models,group,…}}` |
| 老版（one-api 血统） | 直接是渠道对象 |

鉴权：`Authorization: Bearer <token>`；部分版本还要 `New-Api-User: <id>`（给 `--user-id` 才带）。

### 去重

`--skip-existing` 会先 `GET /api/channel/?p=1&page_size=100` 拉现有渠道，按 `name` 匹配，
同名直接跳过——避免重复建渠道把额度算乱。

### 真机验证（本地起了一个最小 new-api 模拟器）

```
首次 push   → {"action":"created","status":200,"channelId":1}
再次 push   → {"action":"exists","status":409}
--skip-existing → exists（不发 POST）
错 token    → {"error":"鉴权失败：检查 --token / --user-id"}
```

返回结构：

```json
{"ok": true,
 "summary": {"total": 1, "created": 1, "exists": 0, "failed": 0},
 "results": [{"label":"agnes:a@b.c","action":"created","status":200,"channelId":1,"error":""}]}
```

## 三点八、从 new-api 反向拉渠道（接管已有部署）

```bash
python -m protoreg pull --url http://127.0.0.1:3000 --token <管理员 token> \
  [--user-id 1] [--site agnes] [--type 1] [--dry-run] [--db out/protoreg.sqlite3]
```

映射规则：

| 渠道字段 | 池记录 |
| --- | --- |
| `key`（可多行） | `apiKey`，**按行拆成多条记录** |
| `base_url` / `baseUrl` | `apiBase` |
| `models` | `models` |
| `name`（`site:email`） | 拆回 `site` + `email`；没有冒号就用 `newapi` 兜底 |
| `group` | `group` |

### 踩到并修掉的一个坑：多 key 渠道会互相覆盖

池的唯一键是 `(site, email)`，而 new-api 支持一个渠道挂多把 key。
第一版把多 key 拆成多条记录但 **email 相同** → 第二条把第一条覆盖了：

```
修复前：pull 后 accounts=2 withKey=2   ← kilo 的两把 key 只剩一把
修复后：pull 后 accounts=3 withKey=3   ← 第二把以 email#2 落库
```

所以多 key 的第 n 把会写成 `email#n`（如 `b@b.c#2`）——牺牲一点可读性，换"一把都不丢"。

## 三点九、双向对账（`sync`）：把漂移算出来

运维事故通常不是"推不上去"，而是**两边悄悄不一致**：有人在控制台手动加了渠道、
本地刚注册的号还没推、或者同一条渠道的 key 被换了。

```bash
# 只报告（有差异 exit 1，可进 CI）
python -m protoreg sync --url http://127.0.0.1:3000 --token <token>

# 收敛
python -m protoreg sync ... --apply                # 只补"远端有本地没有"
python -m protoreg sync ... --apply --prefer-local # key 冲突以本地为准（PUT 更新远端）
python -m protoreg sync ... --apply --prefer-remote# key 冲突以远端为准（覆盖本地）
python -m protoreg sync ... --apply --push-missing # 本地独有的推到远端
```

四种状态（主键 `(site, email)`）：

| 状态 | 含义 | 默认动作 |
| --- | --- | --- |
| `toPull` | 远端有、本地没有 | `--apply` 拉回 |
| `toPush` | 本地有、远端没有 | 只报告（`--push-missing` 才推） |
| `changed` | 两边都有但 key 不同 | **只报告**，必须显式选边 |
| `same` | 一致 | — |

key 冲突不自动选边是刻意的：本地可能是刚重新注册的新 key，远端可能是别人刚换的，
自动覆盖任何一方都会静默打断线上流量。

### 真机验证（本地 mock new-api）

```
① push 2 条            → created 2
② 控制台手动加 1 条 + 本地换 1 个 key（制造漂移）
③ sync                 → toPull 1 / changed 1 / clean false (exit 1)
④ --apply              → added 1（只补远端独有）
⑤ sync                 → 冲突仍在：changed 1
⑥ --apply --prefer-local → updated 1（PUT 改远端 key）
⑦ sync                 → clean true，same 3
```

## 四、号池与导出

池是 sqlite（`out/protoreg.sqlite3`），一条账号一行：`site / email / password / api_key / api_base / models / group / status`。

导出是**模板驱动**的（`exporters/*.json`），因为这两家的字段名会随版本变：

### new-api 渠道

```json
{
  "type": 1,
  "name": "{label}",
  "base_url": "{apiBase}",
  "key": "{apiKey}",
  "models": "{models}",
  "group": "default",
  "priority": 0,
  "weight": 1
}
```

`type: 1` = OpenAI 兼容渠道。字段名对不上你的版本时，**改这个 JSON 就行**。

### sub2api 账号（JSONL）

```json
{"provider":"{site}","email":"{email}","password":"{password}",
 "access_token":"{apiKey}","api_base":"{apiBase}","models":"{models}","status":"active"}
```

### plain（一行一个 key）

给只吃 key 列表的工具用。

## 四点五、这两个坑只有真机能发现

| 坑 | 现象 | 根因 | 修法 |
| --- | --- | --- | --- |
| **多 key 渠道被覆盖** | pull 后 accounts=2 而远端有 3 把 key | 池主键是 `(site,email)`，多 key 拆出的记录 email 相同 → 相互覆盖 | 第 n 把写成 `email#n` |
| **PUT 把旧 key 写回去** | `--prefer-local` 明明 `updated: 1`，再对账却还是 `changed` | `plan.changed` 的行是"远端记录 + localKey"，`apiKey` 仍是远端旧值 | 用 `channel_over_local()` 显式取 `localKey` |

两个都是**单元测试抓不到**的：第一个要真入库两次，第二个要真发 PUT 再回读。
所以端到端跑一遍 mock 是必须的，不是可选项。

## 五、和现有 21 条线的关系

| 场景 | 用哪个 |
| --- | --- |
| 纯 HTTP 能走完（Better Auth / 自定义 REST） | **protoreg**（加 JSON） |
| 要浏览器（Clerk、Turnstile 强风控、点图） | `keyreg`（浏览器 + 会话态） |
| 已有成熟 worker（aws / apple / amd / poe…） | 保留原 worker，不动 |

`protoreg` 不取代现有 worker，它覆盖"新站点、协议简单"的那一类。

## 六、失败分类

| kind | 含义 |
| --- | --- |
| `protoreg_bad_spec` | spec 本身有问题（缺 id/steps/key 步骤、method 非法） |
| `protoreg_code_required` | 需要邮箱验证码但没提供通道 |
| `protoreg_code_missing` | 取了但没取到 |
| `protoreg_captcha_required` / `_failed` | 需要/没解出验证码 |
| `protoreg_step_failed` | 某步非预期状态码（detail 带 body） |
| `protoreg_no_key` | 走完但响应里没有 Key |
| `protoreg_transport` | 网络错误 |

## 七、验证

```bash
python -m pytest tools/protoreg/tests -q     # 17 项
python -m protoreg validate                  # 两份示例 spec 均无 issue
```

覆盖：spec 校验（缺 id/steps/key 步骤）、变量渲染与保留未知、顺序化的 `missing_vars`、
三步全流程（验证码注入 + token 串接 + 取 Key）、步骤失败带 body、无 Key、
optional 步骤容错、三种导出格式渲染与落盘、池的 upsert/计数/失败记录。

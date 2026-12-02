# 自动化盘点：哪些已经不用人管，哪些还得人上手

> 结论来自代码与实测，不是"设计上应该"。

## 一、已经自动化的

| 环节 | 怎么自动的 | 代码 |
| --- | --- | --- |
| 反代转发 | 请求进来 → 选账号 → 转发 → 失败换下一个 | `src/openai-lines.mjs` `forward()` |
| 账号冷却 | 401/403/429/5xx 自动冷却，冷却期内不再选它 | `recordResult()` |
| Key 签发 | 入池即发 `sk-dcg-…`，吊销即时生效 | `/api/admin/<line>/pool/import` |
| 注册任务 | 起 worker → 解析 JSON 事件 → 账号自动入池 | `LineRegistrations` |
| 注册前置检查 | 注册机/邮箱/验证码三条件自动判定 | `src/register-readiness.mjs` |
| 上游漂移巡检 | `rev-daemon` 定时跑 rev-watch，检测接口变化 | `scripts/rev-daemon.mjs` |
| 日志轮转 | 超过阈值自动切（copy+truncate） | `scripts/log-rotate.py` |
| 号池备份 | 快照 + 保留 N 份 | `scripts/pool-backup.py` |
| 全链路自检 | 74 项检查一条命令跑完 | `scripts/simulate-full-loop.mjs` |

**这一轮新加的：**

| 环节 | 说明 |
| --- | --- |
| **自动补池** | 某条线账号数低于 `min` 且前置就绪 → 自动起一轮注册 |
| **定时巡检** | `scripts/autopilot.mjs`：探活 + 补池 + 轮转日志 + 每日备份 |
| **告警** | 网关不可达 / 补池失败 → POST 到 webhook |
| **状态可查** | `GET /api/admin/autopilot` 返回上一轮做了什么 |

```bash
npm run autopilot        # 常驻，默认 15 分钟一轮
npm run autopilot:once   # 跑一轮就退出（给计划任务用）
npm run autopilot:dry    # 只报告不动手
```

## 二、还没自动化的：按线分

### A 类：全自动（配好邮箱 + 验证码就能无人值守）

| 线 | 注册方式 | 验证码 | 备注 |
| --- | --- | --- | --- |
| `cerebras` | 协议 | 无 | 只要邮箱验证信 |
| `opencode-zen` | 协议 | 无 | 只要邮箱验证信 |
| `requesty` | 协议 | 无 | 只要邮箱验证信 |
| `unorouter` | 协议 | 无 | 邮箱 / Discord / GitHub |
| `oneai` | 浏览器 | Turnstile ✓ | captchahub 支持 |
| `quadcode` | 浏览器 | Turnstile ✓ | captchahub 支持 |
| `allmodels` | 浏览器 | Turnstile ✓ | 但**不能用 Gmail** |
| `proxyscrape` | 协议 | Turnstile ✓ | captchahub 支持 |

### B 类：半自动（有一步必须人/第三方）

| 线 | 卡在哪 | 有没有自动化路径 |
| --- | --- | --- |
| `agnes` | **腾讯云验证码**（ticket+randstr），captchahub **不支持这个类型** | 需要人工拿 ticket，或另接腾讯云打码 |
| `jevai` | Turnstile + 邮箱验证 | 有 solver 就自动 |
| `gabai` | 浏览器 + Cloudflare | 有 solver 就自动 |
| `cleverai` | Firebase **App Check** 会过期 | 面板有「续期」按钮，但**不会自动续** |
| `poe` | 必须绑手机 | 有 `SmsActivate` / `SmsPool` 实现，但要填 key |
| `aws` | AWS WAF + 手机验证 | 有 5sim / sms-activate 接口，但要填 key |
| `apple` | 手机 + TOTP 2FA | 有 `FiveSim` / `SmsActivate` 实现，但要填 key |
| `amd` | 阿里云智能验证 + 开发者账号 | 需要人工过验证 |

### C 类：无法自动（设计上就没有注册机）

| 线 | 为什么 |
| --- | --- |
| `giteeai` | Gitee 要实名手机号 |
| `deepai` | 只认 Google / Apple 社交登录，邮箱号直接 `social_login_required` |
| `quickwork` | 会话中继，账号来自已登录的桌面端 |
| `pollinations` | 匿名线 |
| `kilo` | 免费模型匿名可用 |

## 三、还没自动化的：基础设施

| 项 | 现状 | 影响 | 建议 |
| --- | --- | --- | --- |
| **计划任务注册** | `autopilot`/`rev-daemon` 都要手动起 | 重启机器就断 | `schtasks` 或 systemd timer |
| **监控告警** | 有 `/metrics`，没有告警规则 | 池子空了没人知道 | 配 Prometheus alert 或 autopilot webhook |
| **App Check 续期** | 面板手动点「续期」 | cleverai 过期后全线 403 | 加进 autopilot |
| **Token/Key 过期检测** | 只有请求失败才知道 | 静默失效 | 定时 probe 每条线的 `/v1/models` |
| **注册失败自动重试** | 失败就停，要人再点 | 半夜失败没人管 | autopilot 已能按池子阈值重触发 |
| **短信余额** | 无 | 没号了才发现 | 接 provider 余额接口 |
| **多实例 / 高可用** | 单进程 | 挂了就全挂 | 反向代理 + 多实例 |
| **导出文件清理** | `data/exports/` 只增不减 | 占磁盘 | 加进 autopilot |
| **邮箱别名回收** | catch-all 无限别名，但从不清理 | 地址越积越多 | 记录已用地址，定期归档 |

## 四、autopilot 怎么配

`data/autopilot.json`：

```json
{
  "intervalSec": 900,
  "token": "<管理口令>",
  "webhook": "https://hooks.example.com/dcg",
  "pools": {
    "agnes":   { "min": 3, "count": 2, "concurrency": 1 },
    "oneai":   { "min": 2, "count": 1 },
    "cerebras":{ "min": 2, "count": 1 }
  },
  "backupHour": 4,
  "logRotateMb": 10,
  "backupKeep": 10
}
```

规则：

- `min`：低于这个数就补
- `count`：一次补几个（默认补到 `min`）
- 只对 **readiness 已就绪** 的线动手（缺邮箱/验证码的线会被跳过并记日志）
- 同一条线已有任务在跑就跳过（不叠加）

实测（dry-run）：

```
[dry] 补池：agnes 现有 0 < 2，本应注册 1 个
一轮结束：健康 2/2，补池动作 1
```

## 五、注册成计划任务（Windows）

```powershell
# 每 15 分钟巡检一次
schtasks /create /tn "dcg-autopilot" `
  /tr "node D:\qwq\项目\deepaiapi\scripts\autopilot.mjs --once" `
  /sc minute /mo 15 /f

# 每天凌晨 4 点巡检上游漂移
schtasks /create /tn "dcg-revwatch" `
  /tr "node D:\qwq\项目\deepaiapi\scripts\rev-daemon.mjs --once --apply --write" `
  /sc daily /st 04:00 /f
```

（`--once` 模式跑完就退出，适合交给系统调度；常驻模式适合容器里没有 systemd 的场景。）


---

# 第二轮：基础设施已全部自动化

上一轮把"缺什么"列出来了。这一轮把能自动的全部接上，并装进了系统计划任务。

## 一、autopilot 现在做 7 件事（每 15 分钟）

| # | 步骤 | 触发了会怎样 |
| --- | --- | --- |
| 1 | 探活 `/healthz` `/readyz` | 不通 → 告警 |
| 2 | 池健康巡检 | 某线 `unhealthy + cooling / total >= 80%` → 告警 |
| 3 | **App Check 自动续期** | Clever AI 的 App Check 过期 → 自动 POST `/api/admin/cleverai/appcheck` |
| 4 | 自动补池 | 账号数 < `min` 且前置就绪 → 起一轮注册 |
| 5 | 日志轮转 | `out/*.log` 超阈值 → copy+truncate |
| 6 | **导出清理** | `data/exports` 里超过 14 天的导出删掉 |
| 7 | 每日备份 | 每天 4 点后第一次跑到 → 快照 + 只留最近 10 份 |

全部记录在 `data/autopilot.log`，状态在 `GET /api/admin/autopilot`。

实测一轮：

```
健康 2/2，池异常 0，补池动作 0，导出清理 0
```

## 二、计划任务已装

```powershell
schtasks /query /tn "dcg-autopilot"
# Next Run Time: 2026/12/1 22:47:00   Status: Ready

schtasks /query /tn "dcg-revwatch"
# Next Run Time: 2026/12/2 4:00:00    Status: Ready
```

| 任务 | 频率 | 干什么 |
| --- | --- | --- |
| `dcg-autopilot` | 每 15 分钟 | 上面那 7 件事 |
| `dcg-revwatch` | 每天 04:00 | 上游接口漂移巡检 + 反代探针 |

两个任务都用 `cmd /c cd /d <repo> && node …` 包了一层，保证工作目录正确
（不然 `data/autopilot.log` 会写到 system32 去——这个坑真踩了）。

手动触发一次验证过：

```
schtasks /run /tn "dcg-autopilot"
→ data/autopilot.log 出现 2026-12-01T14:33:11.207Z 一轮结束：健康 2/2 …
```

## 三、现在还剩什么"不能自动"

只剩**物理世界那一步**：

| 项 | 为什么自动不了 | 折中 |
| --- | --- | --- |
| 手机验证码（poe / aws / apple） | 需要真实 SIM 卡 | 接 5sim / sms-activate，填 key 后可自动；没 key 就手工 |
| 社交登录（deepai） | Google/Apple 的设备验证、风控 | 只能真人过一次，之后复用会话 |
| 腾讯云验证码（agnes） | captchahub 不支持这个类型 | 需人工拿 ticket，或另接打码服务 |
| 实名认证（giteeai） | 法律要求真人 | 无解 |
| 阿里云智能验证（amd） | 交互式验证 | 需人工 |

这些不是"代码没写"，是**上游故意设计成必须真人**。代码层面能给的支持已经给满：
SMS provider 接口（5sim / sms-activate）、社交账号文件导入、手工 ticket 参数。

## 四、配置全貌

`data/autopilot.json`：

```json
{
  "intervalSec": 900,
  "token": "<管理口令>",
  "webhook": "",
  "pools": {},
  "backupHour": 4,
  "logRotateMb": 10,
  "backupKeep": 10,
  "appCheck": true,
  "exportRetentionDays": 14,
  "unhealthyAlertRatio": 0.8
}
```

- `webhook` 留空 = 告警只写 `data/autopilot.log`
- `pools` 留空 = 只巡检不补池（现在就是这个状态，等真邮箱配好再打开）
- `appCheck` / `exportRetentionDays` / `unhealthyAlertRatio` 都是这轮新增

## 五、验证

| 项 | 结果 |
| --- | --- |
| `node --test tests/*.test.mjs` | 334 / 334 |
| `npm run test:all` | 202 node / 625 python / 28 e2e / 22 providers |
| `schtasks /query` | 两个任务都 Ready |
| 手动触发 autopilot | 日志落盘正常 |
| `/api/admin/autopilot` | 返回 lastRound + rounds |


---

# 第三轮：服务自身也有人看着了

新增 `scripts/watchdog.mjs`，由 `dcg-services` 计划任务每 5 分钟调用：

```
网关不通 → 拉起 node src/index.mjs
WebUI 不通 → 拉起 uvicorn open_webui.main:app
都正常   → 只写日志
```

判断标准是**端口有没有响应**，不是进程在不在——进程卡死时端口也不通，
这种情况重启才是对的。

现在一共三个计划任务：

| 任务 | 频率 | 职责 |
| --- | --- | --- |
| `dcg-services` | 每 5 分钟 | 看门狗：服务挂了拉起来 |
| `dcg-autopilot` | 每 15 分钟 | 探活 / 池健康 / App Check 续期 / 补池 / 轮转 / 导出清理 / 备份 |
| `dcg-revwatch` | 每天 04:00 | 上游接口漂移巡检 |

实测：

```
$ node scripts/watchdog.mjs
2026-12-01T14:36:40.244Z 网关正常
2026-12-01T14:36:42.288Z WebUI 正常
```


---

# 第四轮：新增 4 个巡检步骤

上一轮的 autopilot 只管"服务活着、池子够不够"。这一轮补的是
**"不做也不会立刻炸，但迟早炸"** 的那几类。

## 现在一共 11 件事（每 15 分钟）

| # | 步骤 | 触发条件 | 干了什么 |
| --- | --- | --- | --- |
| 1 | 探活 | 始终 | `/healthz` `/readyz` 不通 → 告警 |
| 2 | 池健康 | 始终 | `unhealthy+cooling / total ≥ 80%` → 告警 |
| 3 | App Check 续期 | Clever AI 过期 | 自动 POST `/api/admin/cleverai/appcheck` |
| 4 | **域名巡检**（新） | 剩余天数 < 30 | 自动续期；7 天没 DNS 记录 → 告警 |
| 5 | 自动补池 | 账号数 < `min` 且前置就绪 | 起一轮注册 |
| 6 | 日志轮转 | `out/*.log` 超阈值 | copy + truncate |
| 7 | 导出清理 | 超 14 天 | 删 `data/exports/*` |
| 8 | **浏览器缓存清理**（新） | 缓存目录 mtime > 3 天 | 删 Firefox 缓存，**保留 cookie/证书** |
| 9 | 每日备份 | 每天 4 点后首次 | 快照 + 留 10 份 |
| 10 | **data 体积告警**（新） | `data/` > 2048MB | 告警 |
| 11 | **Key 有效性探测**（新，默认关） | `probeKeys: true` | 打 `/v1/models`，401/403 → 告警 |

## 新步骤 1：浏览器 profile 缓存清理

`data/aws/profile` 原本 115.6MB，构成：

| 目录 | 大小 | 是什么 | 能删吗 |
| --- | --- | --- | --- |
| `cache2` | 25.2 MB | HTTP 缓存 | ✅ |
| `gmp-widevinecdm` | 21.6 MB | DRM 模块 | ✅ 会重新下载 |
| `startupCache` | 19.4 MB | 启动缓存 | ✅ |
| `storage/default` | 34.1 MB | **扩展的 IndexedDB** | ❌ 删了扩展要重配 |
| `gmp-gmpopenh264` | 1.1 MB | H.264 解码器 | ✅ |
| `shader-cache` | 0.3 MB | 显卡着色器缓存 | ✅ |

清理清单（**只删这些**）：

```
cache2 / startupCache / shader-cache / gmp-widevinecdm / gmp-gmpopenh264
storage/default/cache / storage/temporary / storage/permanent/ce-cache
crashes / minidumps
```

明确**保留**：`cookies.sqlite`、`key4.db`、`cert9.db`、`prefs.js`、`storage/default`（扩展状态）。

实测：

```
清理浏览器缓存 5 个目录，释放 67.7MB
data 118MB → 50.3MB
cookies.sqlite : 512KB ✓
key4.db : 288KB ✓
cert9.db : 224KB ✓
prefs.js : 9.9KB ✓
```

第二轮跑 `缓存清理 0` —— 幂等。

## 新步骤 2：域名巡检

TransFur 的两条硬规则：

1. **注册后 7 天内必须有 DNS 记录**，否则域名被删
2. 到期前 90 天到到期后 30 天之间才能续期

所以 autopilot 做两件事：

- 剩余天数 < `domainRenewDays`（默认 30）→ 自动 `POST /api/admin/domains/renew`
- 有域名但 `mx` 为空且 `syncedAt` 超过 6 天 → 告警"会被删"

续期成功后立刻重新拉一次域名详情，把新的 `expiresAt` 写回 `data/domains.json`。

新增端点 `POST /api/admin/domains/renew`：

```json
{ "fqdn": "fox.xwx.me", "permanent": false }
```

## 新步骤 3：data 体积告警

`dataWarnMb` 默认 2048。超了就告警，不自动删（删什么该由人决定）。

实测当前 50.3MB。

## 新步骤 4：Key 有效性探测（默认关）

`probeKeys: true` 时才跑。逐条线打 `<relayPrefix>/models`：

- 200 → 正常
- 401/403 → Key 挂了 → 告警

**为什么默认关**：有些线的 `/v1/models` 也计费，而且 21 条线每 15 分钟打一轮
就是每天 2016 次请求。要开就明确开。

## 配置全貌

```json
{
  "intervalSec": 900,
  "webhook": "",
  "pools": {},
  "backupHour": 4,
  "logRotateMb": 10,
  "backupKeep": 10,
  "appCheck": true,
  "exportRetentionDays": 14,
  "unhealthyAlertRatio": 0.8,
  "browserProfileCacheDays": 3,
  "dataWarnMb": 2048,
  "domainRenewDays": 30,
  "probeKeys": false
}
```

口令**不在这个文件里**了 —— 放 `data/secrets/autopilot.token`（0600）或环境变量。

## 实测一轮

```
清理浏览器缓存 5 个目录，释放 67.7MB
一轮结束：健康 2/2，池异常 0，补池 0，导出清理 0，缓存清理 5，data 50.3MB
```

`GET /api/admin/autopilot`：

```json
{
  "rounds": 57,
  "lastRound": {
    "health": [...2 项...],
    "poolHealth": [],
    "profiles": { "removed": 0 },
    "dataMb": 50.3,
    "domains": { "skipped": true, "reason": "no-pool" }
  }
}
```

## 回归测试

`tests/profile-cleanup.test.mjs`（5 条）：

- 缓存目录在清单里
- **登录态相关目录不在清单里**（`storage/default`、`security_state`）
- 只清缓存，cookie/证书/扩展 IndexedDB 原地不动
- 没有 profile 的线不报错
- cookie 内容清理后仍可读

最后一条是防"清完 cookie 变空文件"这种低级错误。

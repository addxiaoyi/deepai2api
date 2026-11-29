# 定时升级 / 自动逆向（上游漂移守护）

反代依赖的都是**上游前端 bundle 里的常量**：接口路径、Turnstile sitekey、必带 header、
客户端版本号。上游一改版，反代就静默 404/401 —— 之前 DeepAI 的机器指纹头就是这么断的。

这套东西把"发现上游改了"变成定时自动任务，而不是等人肉撞墙。

## 一、它到底做什么

```
抓入口页 + 页面引用的所有 .js bundle
   ↓ 抽信号（src/introspect.mjs）
   apis[]       /api/… /v1/… 路径
   sitekeys[]   0x4A… / 6L…
   headers[]    x-functions-key / x-firebase-appcheck …
   versions[]   12.2.0 这类版本常量
   hosts[]      上游主机
   ↓ 和上次快照 diff
新增接口      → 可自动：写进 data/introspect/<line>-overlay.json（worker 当候选端点读）
删除接口      → 需人工：反代里用到就会 404
sitekey 变化  → 需人工：注册机会一直 captcha_required
header 变化   → 需人工：反代可能要补/去某个头
版本常量变化  → 需人工：Version/X-Version 可能要跟
   ↓ 可选：打一次网关反代
反代探针      200=通 / 401没带Key=正常 / 401带Key=Key失效 / 404=断了 / 5xx=故障
```

**只自动做加法**：新增端点写 overlay，不动代码、不改已有配置。删除/改签名一律只报告。

## 二、用法

```bash
# 一轮巡检（全部线，只看报告）
node scripts/rev-watch.mjs

# 把安全动作落盘（overlay）+ 顺带探反代 + 写文档
node scripts/rev-watch.mjs --apply --probe-relay --write

# 只看某条线，机器可读
node scripts/rev-watch.mjs --line jevai --json

# 常驻守护（容器里没有 systemd 时用）
node scripts/rev-daemon.mjs --interval 21600 --apply --probe-relay --write
```

退出码：`0` 无漂移，`1` 有漂移（cron/告警可据此触发），`2` 参数或环境错误。

## 三、部署（两种，任选）

### A. systemd timer（推荐）

```bash
sudo cp deploy/deepai-revwatch.service deploy/deepai-revwatch.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now deepai-revwatch.timer

systemctl list-timers deepai-revwatch.timer     # 看下次几点跑
journalctl -u deepai-revwatch.service -n 50     # 看上一轮结果
```

- `OnBootSec=5min` + `OnUnitActiveSec=6h` + `RandomizedDelaySec=3min`，`Persistent=true` 补跑错过的轮次。
- `SuccessExitStatus=0 1`：有漂移不算"服务崩了"，但会记在 `systemctl --failed` 之外的 unit 状态里；
  想强制告警就把它删掉，让 exit 1 变成 failed。

### B. cron

```cron
17 */6 * * * cd /opt/deepai2api && DEEPAI_GATEWAY_DATA=/var/lib/deepai2api /usr/bin/node scripts/rev-watch.mjs --apply --probe-relay --write >> /var/lib/deepai2api/introspect/cron.log 2>&1
```

`--probe-relay` 要带管理口令时设 `DEEPAI_GATEWAY_TOKEN`（或 `--token`）。

## 四、产物

```
$DEEPAI_GATEWAY_DATA/introspect/
  <line>.json            最新快照（信号全集 + 来源 URL + 计数）
  <line>-drift.json      本次 diff + 动作清单（含 applied 记录）
  <line>-overlay.json    可自动应用的候选端点（worker 读它）
  daemon.log             常驻守护的日志
docs/DRIFT.md            人读的漂移报告（--write 生成）
```

overlay 的形状：

```json
{
  "schema": "dcg.introspect-overlay@1",
  "line": "jevai",
  "candidates": ["/api/keys", "/api/user/api-keys"],
  "updatedAt": "2026-11-27T…",
  "history": [{ "at": "…", "kind": "add-candidates", "endpoints": ["/api/keys"] }]
}
```

worker 侧读法（按需接）：把 `overlay.candidates` 追加到 `site.key_candidates` 之后，
仍然是"探测命中才用"，所以多加候选不会有副作用。

## 四点半、防误报：采集可信度（`assessSnapshot`）

一次网络抖动会让 bundle 全抓不到，信号集瞬间变空 —— 直接 diff 就会报"上游删掉了所有接口"。
cron 每 6 小时跑一次，这种误报会淹没真信号。所以判漂移之前先判**这次采集可信不可信**：

| 条件 | 判定 |
| --- | --- |
| 本次信号总数为 0 | ❔ 不可信（没抽到任何东西） |
| 抓取失败率 > 50% | ❔ 不可信（没抓全） |
| 信号比上次少 60% 以上 | ❔ 不可信（多半是漏抓） |
| 其余 | ✅ 可信，正常判漂移 |

不可信时：**不覆盖上一份好快照、不产生动作**，只在 stderr 和报告里标 `❔`。

实测价值：第一轮跑 `requesty` 时它显示 `-5 apis / -50 headers`（看着像上游大改），
加了这个守卫后重跑，首次快照拿到的是完整的 `5 apis / 50 headers` —— 那次是抓取抖动，不是漂移。

## 五、反代探针判定（`judgeRelay`）

| 状态 | 判定 | 含义 |
| --- | --- | --- |
| 200 | `ok` | 通 |
| 401/403（未带 Key） | `ok-gated` | 鉴权门，正常 |
| 401/403（带了 Key） | `auth-rejected` | 网关 Key 失效或鉴权写错 |
| 404 | `broken` | **反代路由没挂 / 上游路径改了** |
| 5xx | `upstream-error` | 上游或网关故障 |
| 0 | `unreachable` | 连不上网关 |

## 五点半、面板/监控可读：`GET /api/admin/introspect`

定时任务落盘的东西不需要登机器看，网关直接暴露只读接口：

```bash
curl -s -H "Authorization: Bearer $DEEPAI_GATEWAY_TOKEN" \
  localhost:8787/api/admin/introspect | jq '.drifted, .lines[] | select(.line=="jevai")'
```

返回：

```json
{
  "ok": true,
  "dir": "/var/lib/deepai2api/introspect",
  "drifted": ["requesty"],
  "lines": [
    {
      "line": "jevai",
      "snapshotAt": "2026-11-27T00:00:00Z",
      "counts": { "apis": 2, "headers": 12, "sitekeys": 0 },
      "changed": false,
      "actions": [],
      "applied": null,
      "candidates": ["/api/keys"]
    }
  ]
}
```

`?line=jevai` 可只取一条。没有快照的线返回 `snapshotAt: null`（不会 500），所以接监控时
可以直接按 `drifted[]` 做告警。

## 五点七、注册机自动逆向（registrar）

反代线盯的是"接口/sitekey/header"，注册机还要盯两样：**DOM 锚点**和**协议字段**。

```
抓注册页 + 只抓 signup 相关 chunk
  ↓
抽 apis / sitekeys / headers / versions / hosts / selectors / fields
  ↓ diff
新增锚点 → 自动写 overlay（worker 当备用选择器）
锚点消失 → 报警（向导改版，点不到按钮了）
字段消失 → 报警（提交体会被上游拒）
```

登记表在 `src/introspect.mjs` 的 `REGISTRAR_TARGETS`：

| 线 | 入口 | 契约字段 | 契约锚点 |
| --- | --- | --- | --- |
| `aws` | `signin.aws.amazon.com/signup` | emailAddress / accountName / otp / password / metadata1 / captchaStatusToken | collect-email-submit-button / verify-email-submit-button |
| `apple` | `appleid.apple.com/sign-in` | accountName / password / verificationCode | #account_name_text_field / #password_text_field / button#sign-in |

真实跑一轮（2026-11-28）：

```bash
$ npm run rev:registrar
aws    trusted=true  selectors=43  fields=10  applied: selectors 43 / fields 10
apple  trusted=true  selectors=8   fields=7   applied: selectors 8  / fields 7
```

**这一轮就自动发现了两个我没写过的选择器**：

```
[data-testid='create-password-submit-button']   密码页真正的提交键
[data-testid='email-validation-collect-email-form']
```

### worker 侧怎么消费：`tools/revcache`

`revcache.Overlay(data_dir, line)` 读 `data/introspect/<line>-overlay.json`：

```python
overlay = Overlay("data", "aws")
overlay.selector("create", "password", "submit")   # → [data-testid='create-password-submit-button']
overlay.selector("email", "submit", default="#old") # 找不到才用默认
overlay.field_missing("metadata1")                  # 上游删了字段？提前失败
overlay.stale(7*86400)                              # overlay 太久没更新
```

`aws_reg/browser.py` 已经接上：选择器链是 **overlay 命中值 → 代码默认值**，
所以上游改版后只要 `rev-watch` 跑一轮，worker 下次启动就自动用新锚点，不用改代码。

## 五点八、注册机全景扫描（rev-scan）

`rev-watch` 是按线盯反代；`rev-scan` 是一次性扫**所有注册机**，产出契约登记表：

```bash
npm run rev:scan            # 全扫，打印矩阵
npm run rev:scan:write      # 落 data/introspect/*.json + registry.json
```

真实跑一轮（2026-11-28，15 条线）：

```
线             锚点     字段     可信     契约     动作
aws           43     10     ✓      ✓      0
apple         8      7      ✓      ✓      0
gabai         160    2      ✓      ✓      0
proxyscrape   20     4      ✓      ✓      0
opencode      10     2      ✓      ✓      0
…（合计 249 个锚点，37 个字段）
```

登记表落在 `data/introspect/registry.json`：

```json
{
  "schema": "dcg.registrar-registry@1",
  "lines": {
    "aws": {
      "home": "https://signin.aws.amazon.com/signup?request_type=register",
      "trusted": true,
      "fields": ["accountName","amsAccessCode","captchaStatusToken","csrf","emailAddress", "…"],
      "selectors": ["[data-testid='create-password-submit-button']", "…"],
      "suggested": { "requiredFields": ["…"], "requiredSelectors": ["…"] },
      "docs": "docs/AWS-SIGNUP.md"
    }
  }
}
```

`--init` 会给出**建议契约**（哪些字段/锚点值得锁死），人工确认后写回
`REGISTRAR_TARGETS[line].requiredFields` —— 之后 `rev-scan` 就能判定"上下游契约破了"。

### 15 条线已登记

`REGISTRAR_TARGETS` 覆盖：aws、apple、kilo（待补）、jevai、agnes、cleverai、gabai、
opencode、requesty、unorouter、proxyscrape、amd、giteeai、cerebras、pollinations、quickwork。

## 六、覆盖的线

`jevai` / `agnes` / `amd` / `cleverai` / `gabai` / `opencode-zen` / `requesty` / `unorouter` / `proxyscrape`
（配置在 `scripts/rev-watch.mjs` 的 `LINE_TARGETS`；新增线只加一条目标即可）。

## 七、验证

```bash
node --test tests/introspect.test.mjs        # 11 项：抽取/diff/动作/overlay/反代判定
node scripts/rev-watch.mjs --json | head     # 真抓一轮
```

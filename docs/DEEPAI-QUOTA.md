# DeepAI Code 额度机制（实测）

> 2026-12 实测。结论：**没有签到接口**，免费模型不消耗额度。

## 一、额度端点

```
GET https://api.deepai.org/deepai_code/theos
Headers:
  api-key: <DeepAI API Key>
  X-DeepAI-Code-Theos: 1
  X-DeepAI-Code-Instance: <实例 ID>
  X-DeepAI-Code-Beacon: v=1;up=1;pi=1;focus=1
```

响应（Google OAuth 账号实测）：

```json
{
  "enabled": true,
  "balance": "214.00000",
  "purchased": "0.00000",
  "granted": "214.00000",
  "refresh_at": "2026-12-06T12:23:29+00:00",
  "lane_version": 8,
  "check_in": { "nonce": "2ef30a558fdbb0e4d5c4454d2533bf84", "seconds": 600 },
  "packages": [
    { "cents": 99, "theos": 50, "bonus": 0 },
    { "cents": 499, "theos": 340, "bonus": 34 }
  ]
}
```

### 字段含义

| 字段 | 含义 |
|---|---|
| `balance` | 当前可用额度（theos）|
| `granted` | 赠送/免费额度部分 |
| `purchased` | 付费购买部分 |
| `refresh_at` | 下次刷新时间（自动，无需操作）|
| `check_in` | **不是签到** —— 10 分钟有效的防重放 nonce |
| `packages` | 充值套餐价目 |

## 二、`check_in` 是什么

**它是防重放令牌，不是签到奖励。**

必须在后续请求里带上：

```
X-DeepAI-Code-Check-In: <nonce>
```

网关 `src/lane.mjs` 的实现：

```js
const noteCheckIn = (accountId, payload) => {
    const value = payload?.check_in;
    if (value && typeof value.nonce === "string" &&
        /^[0-9a-f]{32}$/.test(value.nonce) && typeof value.seconds === "number") {
      const entry = slotFor(accountId);
      entry.checkIn = { nonce: value.nonce, seconds: value.seconds };
      entry.checkedAt = Date.now();
    }
};
```

有效期是 `seconds`（600 秒），过期后需重新调 `/theos` 拿新 nonce。

## 三、签到端点探测结果：全部 404

试过 11 个候选端点，**全部不存在**：

```
POST /deepai_code/grant       404
POST /deepai_code/daily       404
POST /deepai_code/claim       404
POST /deepai_code/checkin     404
POST /deepai_code/check_in    404
GET  /deepai_code/grant       404
GET  /deepai_code/daily       404
POST /deepai_code/theos/grant 404
POST /deepai_code/theos/claim 404
GET  /deepai_code/balance     404
GET  /deepai_code/account     404
```

**结论：DeepAI Code 没有每日签到功能。额度靠 `granted` 按 `refresh_at` 自动刷新。**

## 四、真正的免费额度：11 个 0-theos 模型

`GET /deepai_code/models` 返回 31 个模型，其中 **11 个 `theosPerRequest: "0"`**：

| 模型 ID | 名称 |
|---|---|
| `glm-5.3-flash` | GLM 5.3 Flash |
| `deepseek-v4.1-flash` | DeepSeek V4.1 Flash |
| `qwen-3.8-flash` | Qwen 3.8 Flash |
| `minimax-m3.1-flash` | MiniMax M3.1 Flash |
| `muse-ember` | Muse Ember |
| `gpt-6-luna` | GPT-6 Luna |
| `claude-haiku-5-5` | Claude Haiku 5.5 |
| `mimo-2.6-pro` | MiMo 2.6 Pro |
| `inkling-2-mini` | Inkling 2 Mini |
| `glyph-cluster` | Glyph Cluster |
| `deepai-cyber` | DeepAI Cyber |

付费模型 20 个，2–40 theos/次：

| 模型 | theos | 备注 |
|---|---|---|
| `minimax-m3` | 2 | |
| `deepseek-v4.1-flash-fast` | 2 | |
| `ergo-1.0` | 2 | |
| `glm-5.3` | 3 | |
| `kimi-k3` | 3 | |
| `claude-sonnet-5-5` | 10 | |
| `claude-opus-5-5` | 15 | |
| `gpt-6.2-astra` | 40 | 最贵 |

## 五、消耗实测

### 免费模型：不扣额度

```
连发 8 次 gpt-6-luna
→ 8/8 返回 200
→ balance 214.00000 → 214.00000（不变）
```

### 付费模型：按实际用量扣

```
1 次 ergo-1.0（标称 2 theos）
→ balance 214.00000 → 213.97816（扣 0.02184）
```

**注意：不是扣标称值 2，而是按 token 用量折算。**

## 六、吞吐实测

```
40 个请求，并发 5，走 gpt-6-luna
→ 耗时 13.7 秒
→ 175 req/min
→ 全部 200，零失败
→ balance 不变
```

按此推算单账号容量：

| 时间 | 请求数 |
|---|---|
| 1 分钟 | 175 |
| 1 小时 | 10,500 |
| 1 天 | 252,000 |
| 30 天 | 7,567,883 |

## 七、关键前提：必须 Google/Apple OAuth 账号

邮箱密码注册的账号访问 `/deepai_code/theos` 会返回：

```json
403 {"error": {
  "message": "DeepAI Code is available to accounts signed in with Google or Apple. Sign in to DeepAI with Google or Apple to continue.",
  "type": "social_login_required",
  "code": "social_login_required"
}}
```

**所以：邮箱注册的号能拿 api_key，但没有任何 Code 权限。** 这是 `deepai-reg` 注册机产出不可用的根本原因。

官方定价页也印证：

> Free plan: "API access for our products **except DeepAI Code**"

## 八、调度器的坑

`src/scheduler.mjs`：

```js
const MAX_ATTEMPTS = 3;
```

候选排序是「健康度 → 最久未用」。如果池里混入大量不可用的邮箱号（从没用过），每次请求都会优先选中它们，占满 3 次尝试名额后全部失败 —— **导致唯一可用的 OAuth 号永远轮不到**。

修复：删除不可用账号，只保留 OAuth 号。

## 九、运营建议

| 项 | 建议 |
|---|---|
| 主力模型 | 走 11 个免费模型，额度零消耗 |
| 付费模型 | 只在必要时用，注意按 token 计费 |
| 账号数量 | 1 个 OAuth 号够用（175 req/min）；建议备 2 个防单点 |
| 监控 | `scripts/deepai_watch.py` 定时检查 `/theos` + 抽测出词 |
| 池子清理 | 定期删除非 OAuth 账号，避免调度器被污染 |

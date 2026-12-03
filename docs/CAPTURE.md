# 浏览器抓包（新线接入前的第一步）

> 上游：[duwqijlk/browser-capture](https://github.com/duwqijlk/browser-capture)

## 一、什么时候用它

接一条新线之前，先**抓一遍真实请求**。否则你写的 `src/line-xxx.mjs` 只是猜的：
猜错一个 header、猜漏一个 `X-CSRF`，注册流程就卡在第 3 步，而你要花两小时才发现。

```
抓包 → extractApiCandidates → 得到接口清单 → 照着写 line + 注册机 → 再抓一次验证
```

## 二、三档模式

| 模式 | 做什么 | 我们用不用 |
| --- | --- | --- |
| `stealth` | 零 `Runtime.enable`，避开 console getter 反调试 | 用 |
| `standard`（默认） | 常规 Network + Runtime 订阅 | 用 |
| `deep` | 全量 JS 源码 + WebSocket 帧 + 堆快照 | 按需 |

上游还有 `--strip-script-debugger`（响应层词法级去掉 `debugger`）—— **本项目不做**。
那是反调试对抗，抓包不需要它。

## 三、用法

```js
import { CaptureSession, extractApiCandidates, summarizeHar } from "./src/capture-bridge.mjs";

const session = new CaptureSession({ cdpUrl: "http://127.0.0.1:9222" });
await session.start({ url: "https://target.site/signup" });
// ...人工在浏览器里走一遍注册...
const stats = await session.stop();
// stats.dir → data/captures/cap-xxxx/
//   requests.jsonl   每个请求一行（敏感头已脱敏）
//   scripts/<sha>.js 去重后的 JS 源码
//   capture.har      可直接拖进 Chrome DevTools
```

## 四、产物

| 文件 | 内容 |
| --- | --- |
| `requests.jsonl` | `{ts, method, url, status, mimeType, requestHeaders, responseHeaders, size}` |
| `scripts/<sha256>.js` | 按内容去重的脚本源码 |
| `capture.har` | 标准 HAR 1.2 |

**Authorization / Cookie 的值一律打成 `***`**，只保留 key 名。抓包文件经常被共享，值不能留。

## 五、从抓到写

```js
const rows = extractApiCandidates(har.log.entries);
// [{ method:"POST", path:"/api/users/:id/verify", contentType:"application/json", count: 3, statuses:[200] }]
```

拿到清单后：

1. 数字段已经被归一成 `:id`，不用自己处理
2. 按 `count` 排序 —— 出现最多的通常就是主流程接口
3. `contentType` 是 `application/json` 的才是 API，静态资源已被过滤
4. 照着写 `src/line-<id>.mjs` 的 `apiBase` + 各端点

## 六、边界

- **只抓不改**：不改请求、不注入脚本、不做反调试对抗
- **不落凭据**：敏感头只留名字
- 抓不到东西时返回 0，不抛 —— 抓包失败不该让流程崩

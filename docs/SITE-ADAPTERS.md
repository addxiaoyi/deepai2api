# 站点适配器注册表

> 上游：[lxf746/any-auto-register](https://github.com/lxf746/any-auto-register)

## 一、它解决什么

加一条新线时，每次都要重新回答同样四个问题：

- 这个站是**协议**注册还是**浏览器**注册？
- 要不要**邮箱**？要不要**验证码**？要不要**手机号**？要不要**代理**？
- 注册分几步？第一步是什么？

以前这些答案散在代码里，新线接入时靠翻旧线抄。现在提到一张**可校验的表**上：
先填表，再写注册机。表是契约，代码是实现。

## 二、一张表长什么样

```js
{
  id: "kilo",                       // 必填，小写字母数字和 -
  name: "Kilo Code",
  domains: ["kilo.ai"],             // 必填，至少一个
  mode: "protocol",                 // protocol | browser | hybrid
  registerPath: "/signup",
  steps: ["open","email","code","password","done"],   // 首项必须是 open
  needs: { mail: true, captcha: false, phone: false, proxy: false },
  endpoints: { register: "", verify: "" },
  notes: ""
}
```

## 三、校验规则

| 规则 | 为什么 |
| --- | --- |
| `id` 匹配 `^[a-z0-9][a-z0-9-]{1,40}$` | id 会进 URL 和文件名，不能有特殊字符 |
| `domains` 是纯主机名 | 带协议/路径的域名匹配不上 |
| `steps` 首项必须是 `open` | 「先打开页面」是所有注册的起点，缺了说明写错了 |
| `steps` 不能重复 | 重复步骤通常是复制粘贴没改 |
| `needs` 只允许四个键 | 未知键多半是拼错，静默生效最难查 |
| **未知顶层字段直接报错** | 同上；`mode` 拼成 `mod` 会静默无效 |

## 四、内置适配器

| id | 模式 | 说明 |
| --- | --- | --- |
| `kilo` | protocol | 协议注册 |
| `agnes` | protocol | |
| `cerebras` | protocol | |
| `openai` | protocol | 需要手机号 |
| `claude` | hybrid | 年龄验证需要浏览器 |
| `croli` | browser | 无公开注册接口，走客户端登录态导入 |
| `builderid` | browser | AWS 地区环境模拟 |
| `muse` | hybrid | 注册后还要租工作区 |

## 五、API

```js
import { defineAdapter, validateAdapter, listAdapters, getAdapter, matchAdapter, registerAdapter, adaptersForMode } from "./src/site-adapters.mjs";

validateAdapter(spec)        // → { ok, errors[] }
defineAdapter(spec)          // 校验 + 补默认值 + 冻结
matchAdapter("https://api.kilo.ai/v1")   // → kilo 适配器（含子域）
adaptersForMode("browser")   // → [croli, builderid]
registerAdapter(spec)        // 运行期注册，重复 id 抛错
```

## 六、边界（重要）

**它只是元数据，不执行任何注册动作。**

没有派发、没有调度、没有浏览器控制。想要调度请找 `src/autopilot.mjs` 和 `tools/*-reg`。
这张表的价值在于「让新线接入有据可依」，不是「自动注册引擎」。

# 把"必须人工"的 5 步压缩成"填框 + 点一下"

> 这 5 步上游故意设计成必须真人，代码层面绕不过去。
> 但可以把**操作成本**从"翻文档、改代码、开 DevTools 找请求"降到"填个框"。

## 总览

| 原来 | 现在 | 省掉什么 |
| --- | --- | --- |
| 短信 key 写进环境变量/改代码 | 面板选平台 + 填 key + 查余额 | 改代码、重启 |
| DeepAI 社交登录要写 accounts 文件 | 面板粘贴 `email:password` → 一键开跑 | 建文件、找路径 |
| 腾讯云验证码要开 DevTools 抓 ticket | `npm run assist:captcha` 自动抓 | 手动翻网络面板 |
| Gitee 要手工调 import 接口 | 面板粘贴 token → 导入 | 拼 JSON、找接口 |
| AMD 阿里云验证要手抄参数 | 同一个 assist 脚本自动抓 | 手动翻网络面板 |

## 1. 短信通道（poe / aws / apple）

面板：「注册机 → 人工辅助 → 短信通道」

```
平台    [5sim.net ▾]
API Key [••••••••]        [保存]  [查余额]   余额 12.34 RUB
```

支持 4 家：

| provider | 字段 | 余额接口 |
| --- | --- | --- |
| `5sim` | api_key + country + operator | `GET /v1/user/profile` |
| `sms-activate` | api_key | `handler_api.php?action=getBalance` |
| `smspool` | api_key | `/request/balance` |
| `manual` | phone | 手工模式没有余额 |

配置落到 `data/smshub.json`（0600），key 只回显前 4 位。

**注册机怎么拿到**：`applySmsEnv()` 把配置翻译成 `APPLE_SMS_*` / `POE_SMS_*` / `AWS_SMS_*`
三套环境变量，Python worker 起来时自动带上——不用改各线 CLI。

## 2. DeepAI 社交登录

面板：「人工辅助 → DeepAI 社交登录」

```
类型   [Google ▾]
账号   me@gmail.com:password
       me2@gmail.com:password:JBSWY3DP...
                                  [开始社交注册]
```

一行一个 `email:password[:totp]`，和 `deepai-reg` 的 accounts 文件格式一致，
但不用建文件——直接 POST 给 `/api/admin/register/social`。

**为什么还是要"人过一次"**：Google 的设备验证/短信是 Google 那边的风控，
第一次登录可能要求确认。确认过一次后，这个账号的 session 就能复用，
后续换 Key 是纯协议、可以重试。

## 3. 腾讯云验证码（agnes）

```bash
npm run assist:captcha -- --line agnes --url https://agnes-ai.cn/register
```

它会：

1. 开一个**可见**的浏览器
2. 你在里面正常点验证码、填邮箱
3. 脚本旁路监听网络，看到 `ticket` / `randstr` 就存到
   `data/captcha-tickets/agnes.json`
4. 注册机读这个文件拿参数

为什么必须这样：腾讯云验证码带设备指纹，纯协议伪造无效。
但"抓参数"这件事可以自动，不用你开 DevTools 翻请求。

## 4. Gitee AI（实名）

面板：「人工辅助 → Gitee AI」

```
个人令牌 [••••••••]  [导入号池]
```

Gitee 要实名手机，没法自动注册。但拿到 token 后导入是一步的事——
不用记 `/api/admin/giteeai/pool/import` 怎么拼。

## 5. AMD 阿里云智能验证

```bash
npm run assist:captcha -- --line amd --url https://developer.amd.com/developer-program
```

同一个脚本。阿里云返回的是 `captchaVerifyParam`，脚本也认这个键名，
存到 `data/captcha-tickets/amd.json`。

## 新增的接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/admin/smshub/config` | 读短信配置（key 打码） |
| POST | `/api/admin/smshub/config` | 保存 |
| GET | `/api/admin/smshub/balance` | 查余额 |

Open WebUI 侧对应 `/api/v1/deepai/smshub/*`。

## 实测

面板渲染（Playwright）：

```
人工辅助: True
短信通道: True
DeepAI 社交: True
Gitee: True
查余额: True
```

短信接口：

```
GET /api/admin/smshub/config → 200
{
  "provider": null, "configured": false,
  "providers": [
    {"id":"5sim","label":"5sim.net","fields":["api_key","country","operator"]},
    {"id":"sms-activate","label":"sms-activate.org","fields":["api_key"]},
    {"id":"smspool","label":"smspool.net","fields":["api_key"]},
    {"id":"manual","label":"手工（自己提供号码和验证码）","fields":["phone"]}
  ]
}
```

## 还剩什么

| 项 | 能不能再简化 |
| --- | --- |
| 手机验证码 | 填了 key 就全自动，不用人 |
| 社交登录 | 第一次要人确认，之后复用 |
| 腾讯云验证码 | 每次注册要人点一次（无解，除非接打码平台） |
| 实名 | 无解 |
| 阿里云验证 | 每次要人点一次 |

真正"每次都躲不掉"的只剩腾讯云和阿里云这两个交互式验证。
如果这两条线要长期跑，建议接一个支持"腾讯云/阿里云"的打码服务——
目前 `captchahub` 的 7 种类型里不包含它们，加一个 provider 就能补上。

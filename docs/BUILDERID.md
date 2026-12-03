# AWS Builder ID 注册机

> 上游：[7836246/aws-builder-id](https://github.com/7836246/aws-builder-id)

## 一、这是什么

AWS Builder ID 是亚马逊的免费开发者账号，能访问 **Amazon Q / Kiro / CodeWhisperer**，不用绑卡。

它是**凭证**，不是 OpenAI 兼容接口 —— 所以这条线的 `kind` 是 `registrar`，`relayPrefix` 为空。
注册出来的号进池，由别的线（或人）去用，网关不替它转发。

## 二、流程

```
open → email → code → password → profile → done
```

| 步 | 做什么 | 失败码 |
| --- | --- | --- |
| `open` | 打开区域对应的注册页 | `BUILDERID_ERROR` |
| `email` | 填邮箱并提交 | 同上 |
| `code` | 等邮件验证码（默认 300s） | `CODE_TIMEOUT` |
| `password` | 设密码（16 位，含大小写+数字+符号） | `BUILDERID_ERROR` |
| `profile` | 填姓名（默认取邮箱前缀） | 同上 |

任何一步失败都会带 `step` 字段 —— 排障时一眼知道卡在哪。

## 三、地区

| 地区 | 语言 | 时区 |
| --- | --- | --- |
| `us` | en-US | America/New_York |
| `de` | de-DE | Europe/Berlin |
| `jp` | ja-JP | Asia/Tokyo |

其它值在**构造时**就抛 `BAD_REGION`，不等跑到一半才失败。

## 四、驱动接口

上游用 Selenium。本项目把驱动收窄到 4 个方法，流程逻辑可以离线测：

```python
driver.goto(url)
driver.fill(selector, value)
driver.click(selector)
driver.text(selector) -> str
```

生产实现自己包一层（Playwright / Selenium 都行），只要满足这 4 个方法。

```python
from builderid_reg import BuilderIdRegistrar

registrar = BuilderIdRegistrar(driver, mail=mailhub_provider, region="jp")
result = registrar.register(email="a@x.com")
# {"ok": True, "email": ..., "password": ..., "region": "jp", "steps": [...]}
```

## 五、状态

| 项 | 状态 |
| --- | --- |
| 注册流程 | 已实现（可离线测） |
| 驱动实现 | **未提供** —— 需要自己接 Playwright/Selenium |
| 挂到 `/api/admin/lines` | 未挂（没有反代面，不需要四件套） |
| 池文件 | `data/builderid-pool.json`（schema `dcg.pool/builderid@1`） |

## 六、验证码从哪来

走本项目的 mailhub：注册机构造时注入一个 `mail` 对象，提供
`wait_code(address, timeout) -> str`。不要在这里再写一套 IMAP。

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

## 五、驱动

驱动这一层单独放在 `builderid_reg/driver.py`，把「选浏览器 / 代理 / 地区环境」和「流程顺序」分开：

| 类 | 用途 |
| --- | --- |
| `StaticDriver` | 纯内存，不碰浏览器。离线跑流程、试跑、测试都用它 |
| `PlaywrightDriver` | 真实驱动，支持地区语言/时区、代理注入、UA、视口 |

Playwright 驱动启动时会传：

```python
context = launcher.new_context(
    user_agent=...,           # 按地区给的桌面 Chrome UA
    viewport={"width":1440,"height":900},
    locale=region_cfg["lang"],        # en-US / de-DE / ja-JP
    timezone_id=region_cfg["tz"],     # America/New_York / Europe/Berlin / Asia/Tokyo
    proxy={"server": ...},            # 取自 data/proxies.txt 第一条
)
```

**异常收敛**：驱动的任何异常统一抛 `DriverError(action, code)`，并且**保留内层 code**
（比如 `NOT_STARTED`）—— 外层不要用默认码把业务码覆盖掉。

驱动的错误最终会被 `registrar` 翻译成带 `step` 的 `BuilderIdError`。

## 六、命令行

```bash
python tools/builderid-reg/cli.py steps --region jp
python tools/builderid-reg/cli.py register --email a@x.com --region us --provider imap
```

| 参数 | 说明 |
| --- | --- |
| `--email` | 邮箱；走 pool 时可以留空，由 mailhub 池里领 |
| `--provider` | mailhub provider：`imap` / `outlook` / `duckmail` / … |
| `--pool-db` | 邮箱池路径，缺省读 `MAILHUB_POOL_DB` |
| `--pool-owner` | 邮箱租约的 owner 标记，默认 `builderid` |
| `--proxy` | 代理 URL；缺省读 `data/proxies.txt` 第一条（autopilot 每轮刷新） |
| `--driver` | `static`（离线）或 `playwright`（真实） |
| `--browser` / `--headed` | Playwright 启动参数 |

**输出只给 email / region / name / steps，密码和 token 不进日志。**

## 七、状态

| 项 | 状态 |
| --- | --- |
| 注册流程 | 已实现（11 条测试） |
| Playwright 驱动 | 已实现（16 条测试，含注入式假 page，不开真浏览器） |
| 命令行 | 已实现 |
| 挂到 `/api/admin/lines` | 未挂（没有反代面，不需要四件套；已进 `scripts/check-loop.mjs` 闭环表） |
| 池文件 | `data/builderid-pool.json`（schema `dcg.pool/builderid@1`） |
| 真实浏览器跑通 | **未验证** —— 需要本机 `playwright install chromium` 且能连 AWS 注册页 |

## 六、验证码从哪来

走本项目的 mailhub：注册机构造时注入一个 `mail` 对象，提供
`wait_code(address, timeout) -> str`。不要在这里再写一套 IMAP。

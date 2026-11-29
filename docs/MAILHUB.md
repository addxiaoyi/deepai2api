# mailhub —— 统一邮箱层（所有注册机共用）

三个上游仓库各自实现邮箱，来源高度重合。这里抽成一套，注册机只依赖一个接口：

```python
from mailhub import build

provider = build({"provider": "imap", "host": "imap.qq.com", "user": "box@dom.com", "password": "授权码"})
box  = provider.acquire("aws01")                     # → aws01@dom.com
code = provider.wait_code(box, kind="aws", keywords=["aws", "amazon"], timeout=300)
provider.release(box, ok=True)
```

## 一、支持的来源

| provider | 凭据 | 取码方式 | 稳定性 |
| --- | --- | --- | --- |
| `imap` | `host/user/password` | IMAP 轮询（catch-all） | ★★★★★ 最稳 |
| `outlook` | `email----password----clientId----refreshToken[----recovery]` | **Graph → Outlook REST → IMAP** 三级回退 | ★★★☆ |
| `cloudflare` | Worker base + `x-admin-auth` | `/api/domains` → `/admin/new_address` → `/api/mails` | ★★★★ |
| `duckmail` | `base`（默认 `api.duckmail.sbs`）+ 可选 key | `/domains` → `/accounts` → `/token` → `/messages` | ★★★ |
| `manual` | 现成地址 + 码 | 不取 | — |

Outlook 用 **Thunderbird 公共客户端** `9e5f94bc-e8a4-4e73-b8be-63364c29d753` 续 token；
scope 三套（Graph / Outlook REST / IMAP-POP-SMTP+EWS）可切——因为**新号 IMAP 默认是关的**，
必须走 Graph。

## 二、解析层踩过的坑（这是本模块最有价值的部分）

| 坑 | 现象 | 处理 |
| --- | --- | --- |
| **QP 软换行** | `839=\r\n201` → 拼起来才是 `839201` | 用 `quopri.decodestring` 解码后再匹配 |
| **base64 折行** | 76 字符一行，码被劈开 | `part.get_payload(decode=True)` 后按 charset 解码 |
| **HTML 拆 span** | `I6R</span>-<span>B2W` | `strip_html()` 先删标签，再把 `\s*-\s*` 收紧 |
| **CSS 类名误命中** | `sm-w-per-100` 里的字母 | xAI 码要求**全大写 + 带 `-`**；数字码排除 `19xx/20xx` |
| **RFC2047 主题** | `=?UTF-8?B?…?=` | `decode_header` + `make_header` |

```bash
python -m mailhub parse --file mail.eml --kind xai    # 离线验证解析
```

## 三、CLI

```bash
# 通道探活（只拿地址，不等待）
python -m mailhub probe --provider imap --host imap.qq.com --user box@dom.com --password '<授权码>'

# 等一封码
python -m mailhub wait --provider imap --host imap.qq.com --user box@dom.com --password '<授权码>' \
  --kind aws --keywords aws,amazon --prefix aws01 --timeout 300

# Outlook 池（一行一个）
python -m mailhub wait --provider outlook --accounts-file outlook.txt --kind microsoft

# 离线解析
python -m mailhub parse --file out.eml --kind aws
```

## 四、接进注册机

`tools/aws-reg/aws_reg/otp.py` 已桥接：

```python
provider = otp.build_provider(code="", mail_config={"provider": "imap", ...})
```

CLI：

```bash
# 方式 A：JSON
python -m aws_reg browser --provider catchall --domain dom.com --phone 13800000000 \
  --mail '{"provider":"imap","host":"imap.qq.com","user":"box@dom.com","password":"授权码"}'

# 方式 B：平铺参数
python -m aws_reg browser --phone 13800000000 \
  --mail-provider imap --mail-host imap.qq.com --mail-user box@dom.com --mail-pass '授权码'
```

优先级：`--otp`（手工码）→ `--mail*`（mailhub）→ 内置 IMAP 参数。

## 五、验证

```bash
python -m pytest tools/mailhub/tests -q     # 20 项：软换行/RFC2047/HTML 拆码/Outlook 三级回退/CF/DuckMail
python -m pytest tools/aws-reg/tests -q     # 47 项（桥接后不回归）
```
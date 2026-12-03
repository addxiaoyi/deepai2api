# Muse 协议网关线

> 上游：[lichao199208/muse2api](https://github.com/lichao199208/muse2api)
> 本项目的第 24 条线。与普通 OpenAI 兼容站的区别：**注册完还要租工作区**，**生视频是异步任务**。

## 一、它是什么

Muse 提供三类能力，共用一套号池：

| 模型 | 类型 | 接口 |
| --- | --- | --- |
| `muse-spark` | 聊天 | `POST /muse/v1/chat/completions`（SSE） |
| `muse-image` | 生图 | `POST /muse/v1/images/generations` |
| `muse-video` | 生视频 | `POST /muse/v1/videos/generations` → `GET /muse/v1/tasks/<id>` |

媒体（图片/视频成品）不直接给上游链接，统一走 `GET /muse/media/<hash>`。

## 二、号池四态

```
registered ──lease_workspace()──▶ available ──acquire()──▶ leased
     │                              │                        │
     │                              └──── release(ok=true) ◀─┘
     │                                       │
     └──────────── release(ok=false) ×3 ──▶ disabled
```

**为什么有 `registered` 这一态**：Muse 注册完的号还不能出图/出片，要先「租一个工作区」。
少这一步，注册完的号会被当成可用号派出去，然后全部 403。

`MuseRelay.acquire()` 只挑 `available`，`registered` 会被跳过 —— 这是刻意的。

## 三、诚实边界

| 项 | 说明 |
| --- | --- |
| **协议传输** | 上游用 Noise WebSocket + protobuf（`hatch_pb2.py`）。我们移植的是**简化 JSON 帧**版本：语义一致（chat.stream / image / video / task），传输层简化。上游换协议时要回去看 `protocol_client.py` |
| **视频** | 异步任务：提交 → 轮询 → 拿 URL。不是一次请求出片 |
| **卡池/兑换码** | `app/cards/` 没移植 |
| **R2 存储** | 没移植，媒体只在内存里存 30 分钟映射 |
| **管理台 UI** | 没移植，用本项目自己的面板 |

## 四、Python 侧

```
tools/muse/muse/
├── client.py     # MuseClient：chat / chat_stream / image / video / task
├── registrar.py  # MuseRegistrar：open → email → code → age → password → done
└── pool.py       # MusePool：四态 + 租工作区 + 租约
```

```python
from muse import MuseClient, MusePool, MuseRegistrar

client = MuseClient(base="https://api.muse.ai", token="...")
pool = MusePool("data/muse-pool.json")
registrar = MuseRegistrar(client, mailhub_provider)
registrar.register(email="a@x.com", birth_year=1995)   # → token
pool.add(email="a@x.com", token=token)                  # → registered
pool.lease_workspace(account.id)                        # → available
```

## 五、故障排查

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 503 `no_account` | 池里没有 `available` | 先 `lease_workspace`，或再注册几个 |
| 401 / 403 | token 过期，或号没租工作区 | 换号；确认状态是 `available` |
| 429 | 单号限流 | 池里多备号，relay 会自动换 |
| 任务超时 | 视频生成慢 | 调大 `timeoutMs`（默认 180s） |
| `/muse/media/...` 404 | 映射过期（30 分钟） | 重新生成一次 |

## 六、与上游的差异

| 能力 | muse2api | 本项目 |
| --- | --- | --- |
| 协议引擎 | Noise WS + protobuf | HTTP + JSON 帧（简化） |
| 卡池 | 有 | 无 |
| R2 对象存储 | 有 | 无（内存映射 30 分钟） |
| 管理台 | 自带 | 用本项目面板 |
| 号池状态 | registered/available | 同 + leased/disabled |
| 定时保活 | `jobs_keepalive.py` | 由 autopilot 统一调度 |

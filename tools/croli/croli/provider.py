"""Croli 号池：读取 + 选号 + 记账。

池文件由 `registrar.py` 写（`data/croli-pool.json`），schema 是 `dcg.pool/croli@1`。
这里只做四件事，边界划得很清楚：

    1. 读：把磁盘上的 JSON 变成内存里的 list[dict]（reload / accounts）
    2. 选：healthy() 给出「现在能打」的号，pick() 在里面轮询一个（healthy / pick）
    3. 记：一次请求的成败回写到号上（record_result）
    4. 存：tmp + os.replace 原子落盘（save）

为什么不在这里写 HTTP：
    选号和发请求是两个失败面。选号器只要能回答「下一个该用谁」，
    请求层（client.py）爱怎么重试就怎么重试。混在一起以后，
    一次 429 到底是「号坏了」还是「我们打太猛了」就分不清了。

为什么状态机照抄 `src/health.mjs`：
    网关侧（Node）和注册机侧（Python）看的是同一批号。如果两边对
    「一次失败算不算死」的判断不一致，就会出现 Python 说健康、
    Node 说隔离，运营看面板一头雾水。所以阶梯必须同源：
        0-4 healthy / 5-9 degraded / 10-19 quarantined / 20+ retired
    鉴权失败（401/403）权重 3 —— 「key 被吊销」和「临时限流」的可信度
    完全不同，前者两次就该降级，后者要五次。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

__all__ = [
    "CroliPool",
    "selection_rank",
    "SCHEMA",
    "DEGRADE_AT",
    "QUARANTINE_AT",
    "RETIRE_AT",
    "AUTH_WEIGHT",
]

# 池文件格式版本。registrar 写这个值，provider 只做兼容读取。
SCHEMA = "dcg.pool/croli@1"

# 状态常量：与 src/health.mjs 的 HEALTH_STATE 一一对应。
STATE_HEALTHY = "healthy"
STATE_DEGRADED = "degraded"
STATE_PROBATION = "probation"
STATE_QUARANTINED = "quarantined"
STATE_RETIRED = "retired"

# 阶梯阈值（连续失败权重和）。改这里必须同步改 src/health.mjs，
# 否则两端会对同一个号给出不同结论。
DEGRADE_AT = 5
QUARANTINE_AT = 10
RETIRE_AT = 20

# 鉴权失败权重 3：两次 401 就到 6，直接降级。临时故障权重 1。
AUTH_WEIGHT = 3
DEFAULT_WEIGHT = 1

# 默认冷却 60 秒：一次 429 不该把号判死，但也不该立刻再撞一次。
DEFAULT_COOLDOWN_MS = 60_000

# 排序权重：healthy 最优先，degraded 是「已知有点问题但还在服务」，
# probation 是「刚捞回来还没证明自己」，后面两个根本选不到（healthy() 已过滤）。
_RANK = {
    STATE_HEALTHY: 0,
    STATE_DEGRADED: 1,
    STATE_PROBATION: 2,
    STATE_QUARANTINED: 3,
    STATE_RETIRED: 4,
}

# 号不可用的两个状态（healthy() 里直接摘掉）
_DEAD_STATES = (STATE_QUARANTINED, STATE_RETIRED)

# 字段默认值。registrar 可能写半截对象（比如老版本没有 state/strikes），
# 这里补全，让下游不用到处 `get(..., 0)`。
_DEFAULTS: dict[str, Any] = {
    "id": "",
    "label": "",
    "apiKey": "",
    "uid": "",
    "endpoint": "https://ds.croli.net/v1",
    "models": [],
    "deviceId": "",
    "status": "active",
    "createdAt": None,
    "expiresAt": None,
    "requests": 0,
    "failures": 0,
    "healthy": True,
    "cooldownUntil": 0,
    "state": STATE_HEALTHY,
    "strikes": 0,
    "lastUsedAt": None,
    "lastError": None,
}

# 字符串形式的错误里找 401/403。\b 边界避免把 "14011" 之类的业务码误判。
_AUTH_IN_TEXT = re.compile(r"(?<!\d)(?:401|403)(?!\d)")

# 文字形式的鉴权失败。单独一个 \bAUTH\b 而不是裸子串匹配：
# 裸匹配会把 "AUTHORIZATION header missing" 之外的 "author" 类词也命中，
# 权重 3 的误判代价很高（两次就把好号降级）。
_AUTH_WORDS = re.compile(r"\bAUTH\b|\bauth_|unauthori[sz]ed|invalid[_ -]?api[_ -]?key", re.I)

# 时间单位判据：真实 epoch 秒在 1e8 以上（1973 年后），
# epoch 毫秒在 1e11 以上（1973 年后）。测试里手写的小整数（1000、5000）
# 落在 1e8 以下，按毫秒处理，不会被误当秒。
_SECONDS_FLOOR = 100_000_000
_MS_FLOOR = 100_000_000_000


# --------------------------------------------------------------------- 工具


def selection_rank(account: dict) -> int:
    """状态 → 排序权重。

    healthy=0, degraded=1, probation=2, quarantined=3, retired=4。

    没有 state 的老数据（registrar 早期版本只写 healthy 布尔）按
    health.mjs 的口径兜底：healthy is False → 当作隔离，否则当作健康。
    这样升级 provider 不会让老池子里的号全掉到最后一档。
    """
    acc = account or {}
    state = acc.get("state")
    if not state:
        state = STATE_QUARANTINED if acc.get("healthy") is False else STATE_HEALTHY
    return _RANK.get(str(state), 4)


def _now_ms(now: Any = None) -> int:
    """把外部传入的 now 归一成 epoch 毫秒。

    号池里所有时间戳（cooldownUntil / lastUsedAt）统一用毫秒整数：
    - 排序时不需要解析字符串；
    - 和 JS 的 Date.now() 直接对齐，跨语言对账不会差 1000 倍。

    now 允许三种写法：None（取当前）、datetime、数字（毫秒；真实 epoch 秒会自动换算）。
    """
    if now is None:
        return int(time.time() * 1000)
    if isinstance(now, datetime):
        dt = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    try:
        value = float(now)
    except (TypeError, ValueError):
        return int(time.time() * 1000)
    if value <= 0:
        return 0
    # 秒级时间戳（>1973 年）→ 毫秒。测试用的小整数按毫秒原样使用。
    if _SECONDS_FLOOR <= value < _MS_FLOOR:
        return int(value * 1000)
    return int(value)


def _as_ms(value: Any) -> int:
    """把池文件里的时间字段读成毫秒整数。

    历史数据可能是 null、数字、或者 ISO 字符串，三种都得认：
    读错一个字段就会让「冷却中」的号被当成可用，直接撞回 429。
    """
    if value is None or value == "":
        return 0
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _now_ms(value) if value > 0 else 0
    if isinstance(value, datetime):
        return _now_ms(value)
    text = str(value).strip()
    if not text:
        return 0
    # 纯数字字符串
    try:
        return _as_ms(float(text))
    except ValueError:
        pass
    try:
        return _now_ms(datetime.fromisoformat(text.replace("Z", "+00:00")))
    except ValueError:
        return 0


def _iso(ms: int) -> str:
    """毫秒 → ISO8601（UTC，Z 结尾）。registrar 的 createdAt 就是这个形状。"""
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _field(error: Any, *names: str) -> Any:
    """从 dict 或异常对象上按名取第一个非空字段。

    调用方传进来的「错误」有三种形状：dict、异常对象（httpx.HTTPStatusError
    之类，状态码挂在 `.status` 上）、以及纯字符串。统一成字段访问以后，
    后面的判断不用写三遍。
    """
    if isinstance(error, Mapping):
        for name in names:
            value = error.get(name)
            if value not in (None, ""):
                return value
        return None
    for name in names:
        value = getattr(error, name, None)
        if value not in (None, ""):
            return value
    return None


def _is_auth_error(error: Any) -> bool:
    """是不是鉴权失败。

    两种来源都要认：
    - 结构化的 `{"status": 401}` / `{"code": "AUTH"}`（client.py 抛的异常转 dict）；
    - 纯字符串 `"401 Unauthorized: invalid api key"`（日志里回灌的错误）。
    """
    status = _field(error, "status", "statusCode", "httpStatus", "status_code")
    try:
        if int(status or 0) in (401, 403):
            return True
    except (TypeError, ValueError):
        pass

    code = str(_field(error, "code") or "").strip()
    if code.upper() == "AUTH" or code.lower().startswith("auth_"):
        return True

    # 有些来源只把状态码/原因塞进 message，没有结构化字段
    text = str(_field(error, "message", "error", "detail") or "")
    if not text and not isinstance(error, Mapping):
        text = str(error or "")
    return bool(_AUTH_IN_TEXT.search(text)) or bool(_AUTH_WORDS.search(text))


def _error_text(error: Any) -> str:
    """错误 → 一行可读文本，截 200 字符（和 health.mjs 一致，防止日志被撑爆）。"""
    if error is None:
        return "unknown"
    if isinstance(error, Mapping):
        text = error.get("message") or error.get("error") or error.get("detail") or ""
        if not text:
            text = json.dumps(dict(error), ensure_ascii=False, default=str)
    else:
        text = str(error)
    text = " ".join(str(text).split())
    return text[:200] or "unknown"


def _failure_weight(error: Any) -> int:
    """一次失败的权重。

    默认 1（临时故障），鉴权失败 3。
    另外给调用方留了一个显式出口：`error={"weight": 0}` 表示「这次失败不赖号」
    （参数写错 400 / 端点配错 404），和 health.mjs 里 client/config 权重 0 同义。
    没有这个出口，调用方只能自己判断要不要记账，容易忘。
    """
    if isinstance(error, Mapping):
        raw = error.get("weight")
        if raw is not None:
            try:
                return max(0, int(raw))
            except (TypeError, ValueError):
                pass
    return AUTH_WEIGHT if _is_auth_error(error) else DEFAULT_WEIGHT


def _supports(account: Mapping[str, Any], model: str) -> bool:
    """号的 models 列表是否覆盖这个模型。

    支持三种写法，都是运维手改池文件时真实会写的：
    - 精确名 `claude-sonnet-4`
    - 通配 `*`（不挑模型的中转号）
    - 前缀 `claude-*`
    大小写不敏感：上游偶尔大小写不一致，为此把号排除掉不值得。
    """
    wanted = model.strip().lower()
    if not wanted:
        return True
    models = account.get("models") or []
    if isinstance(models, str):
        models = [models]
    for item in models:
        name = str(item or "").strip().lower()
        if not name:
            continue
        if name == "*" or name == wanted:
            return True
        if name.endswith("*") and wanted.startswith(name[:-1]):
            return True
    return False


def _state_for(strikes: int) -> str:
    """权重和 → 状态。阈值顺序必须从高到低，否则 20 会先命中 10。"""
    if strikes >= RETIRE_AT:
        return STATE_RETIRED
    if strikes >= QUARANTINE_AT:
        return STATE_QUARANTINED
    if strikes >= DEGRADE_AT:
        return STATE_DEGRADED
    return STATE_HEALTHY


# ------------------------------------------------------------------- 号池


class CroliPool:
    """一个 JSON 文件就是一个池。

    线程安全：网关是多线程的，选号 + 记账会被并发调用，
    所以所有公开方法都在同一把 RLock 下改内存，落盘也在锁内做，
    避免两个线程各写一份 tmp 然后互相覆盖。
    """

    def __init__(self, path: str, *, autosave: bool = True) -> None:
        """
        path:     池文件路径（不存在就当作空池，第一次 save 时创建）
        autosave: record_result 之后是否立刻落盘。默认 True —— 宁可多写几次
                  几 KB 的 JSON，也不要进程被 kill 时丢掉 strikes（丢了就等于
                  把「这个号已经失败 9 次」重置成 0，第二天又去打一个死号）。
                  批量记账的场景可以关掉，最后手动 save()。
        """
        self.path = Path(path)
        self.autosave = autosave
        self._lock = threading.RLock()
        self._accounts: list[dict] = []
        # 读盘失败的原因。不抛异常：号池读不出来时，服务应该降级成
        # 「没有可用号」而不是启动即崩 —— 崩了连面板都打不开。
        self.load_error: str | None = None
        self.schema: str = ""
        self.updated_at: str | None = None
        self.reload()

    # ------------------------------------------------------------- 读
    def reload(self) -> None:
        """从磁盘重读。

        三种坏情况都保留旧内存数据、只记 load_error：
        - 文件不存在 → 空池（首次运行，正常）
        - JSON 坏了 → 保留旧数据（可能是别人正在写，读到了半截）
        - accounts 不是数组 → 保留旧数据
        理由是「宁可继续用旧快照，也不要把 strikes 清零」。
        """
        with self._lock:
            try:
                raw = self.path.read_text(encoding="utf-8")
            except FileNotFoundError:
                self._accounts = []
                self.load_error = None
                return
            except OSError as exc:
                self.load_error = f"读取失败: {exc}"
                return

            if not raw.strip():
                self._accounts = []
                self.load_error = None
                return

            try:
                data = json.loads(raw)
            except json.JSONDecodeError as exc:
                self.load_error = f"JSON 解析失败: {exc}"
                return

            if not isinstance(data, dict):
                self.load_error = "池文件根节点不是对象"
                return

            rows = data.get("accounts")
            if not isinstance(rows, list):
                self.load_error = "缺少 accounts 数组"
                return

            self.schema = str(data.get("schema") or "")
            self.updated_at = data.get("updatedAt")
            self._accounts = [self._normalize(row) for row in rows if isinstance(row, dict)]
            self.load_error = None

    def accounts(self) -> list[dict]:
        """当前所有号（拷贝）。

        返回拷贝而不是引用：调用方（面板、CLI）拿到就随便改字段，
        不会静默改掉内存里的健康状态 —— 要改必须走 record_result。
        """
        with self._lock:
            return [dict(acc) for acc in self._accounts]

    def healthy(self, now: Any = None) -> list[dict]:
        """现在能打的号，按 selection_rank 升序、lastUsedAt 升序。

        四个条件缺一不可：
        - status == "active"：运营手动停用的号（status="retired"/"paused"）不再派发
        - healthy is not False：显式 False 的号跳过；None/缺失当作没判过
        - cooldownUntil <= now：冷却中的号不是坏号，只是「这会儿别打」
        - state 不在 (quarantined, retired)：隔离/下线的不出现在候选里
        """
        now_ms = _now_ms(now)
        with self._lock:
            rows = [dict(acc) for acc in self._accounts if self._selectable(acc, now_ms)]
        # 稳定排序：lastUsedAt 相同时保留池文件里的原顺序，
        # 这样「从没被用过」的一批号会按导入顺序轮流上，不会每次打乱。
        rows.sort(key=lambda acc: (selection_rank(acc), _as_ms(acc.get("lastUsedAt"))))
        return rows

    def pick(
        self,
        *,
        model: str = "",
        exclude: Iterable[str] = (),
        now: Any = None,
        cursor: int = 0,
    ) -> dict | None:
        """在 healthy() 里挑一个，cursor % len 轮询。

        为什么用 cursor 而不是内部自增：调用方（调度器）可能同时跑多条线路，
        各自有自己的进度；把游标交给调用方，重试时可以直接 +1 换下一个号，
        不用等选号器内部状态。
        model 为空表示不按模型过滤（中转号通常什么模型都能吃）。
        exclude 里放已经试过并失败的 id，避免同一请求反复撞同一个号。
        """
        wanted = (model or "").strip()
        # exclude 同时匹配 id 和 label：调用方手上有什么就传什么，
        # 不用为了排除一个号先查一遍 id。
        banned = {str(x) for x in (exclude or ()) if x}
        candidates = [
            acc
            for acc in self.healthy(now)
            if str(acc.get("id") or "") not in banned and str(acc.get("label") or "") not in banned
        ]
        if wanted:
            candidates = [acc for acc in candidates if _supports(acc, wanted)]
        if not candidates:
            return None
        index = int(cursor or 0) % len(candidates)
        return candidates[index]

    # ------------------------------------------------------------- 写
    def record_result(
        self,
        account_id: str,
        *,
        ok: bool,
        error: Any = None,
        cooldown_ms: int = 0,
        now: Any = None,
    ) -> dict | None:
        """把一次请求的结果记到号上，返回更新后的号（找不到返回 None）。

        成功：直接清零。能正常返回就说明号活着，没道理继续记账
              （health.mjs 的 nextHealth 同一个口径）。
        失败：strikes += 权重，按 5/10/20 阶梯推状态；
              cooldownUntil 单独算 —— 状态是长期判断，冷却是短期避让。
              一次 429 的结果是 state 仍 healthy、strikes=1、冷却 60 秒。
        retired 时顺手把 status 也改成 "retired"，让 healthy() 的
        status=="active" 条件把它挡掉 —— 状态字段和 status 字段说的是同一件事，
        只改一个就会出现「state=retired 但 status=active」的半死状态。
        """
        now_ms = _now_ms(now)
        with self._lock:
            acc = self._find(account_id)
            if acc is None:
                return None

            # requests 是「用过多少次」，成功失败都算；failures 只数失败。
            acc["requests"] = int(acc.get("requests") or 0) + 1
            acc["lastUsedAt"] = now_ms

            if ok:
                acc["state"] = STATE_HEALTHY
                acc["strikes"] = 0
                acc["healthy"] = True
                acc["cooldownUntil"] = 0
                acc["lastError"] = None
                # 复活：被「自动下线」的号（有 retiredAt 戳）探活成功后必须把 status
                # 拉回 active，否则它永远进不了 healthy() —— 恢复流程就断了。
                # 但运营手动停用（status=retired 却没有 retiredAt）的号不动：
                # 那是人的决定，一次请求成功不该把它推翻。
                if str(acc.get("status") or "") == STATE_RETIRED and acc.get("retiredAt"):
                    acc["status"] = "active"
                    acc["retiredAt"] = None
            else:
                weight = _failure_weight(error)
                strikes = int(acc.get("strikes") or 0) + weight
                state = _state_for(strikes)
                acc["strikes"] = strikes
                acc["state"] = state
                acc["healthy"] = state in (STATE_HEALTHY, STATE_DEGRADED)
                acc["failures"] = int(acc.get("failures") or 0) + 1
                acc["cooldownUntil"] = now_ms + int(cooldown_ms or DEFAULT_COOLDOWN_MS)
                # 权重 0 的失败（调用方参数错）不该覆盖上一次真实错误，
                # 否则面板上会被一堆 400 洗掉真正的原因。
                if weight > 0:
                    acc["lastError"] = _error_text(error)
                if state == STATE_RETIRED:
                    acc["status"] = STATE_RETIRED
                    acc["retiredAt"] = _iso(now_ms)

            if self.autosave:
                self._save_locked()
            return dict(acc)

    def stats(self, now: Any = None) -> dict:
        """面板用的四个桶，互斥且总和等于 total。

        healthy   现在能派发
        cooling   号是好的，只是冷却中（一次 429 之后的样子）
        unhealthy 隔离 / healthy=False / 被运营停用
        retired   已下线
        分成互斥桶而不是各算各的，是因为面板上要显示「总数 = 各状态之和」，
        否则运营会怀疑数据丢了。
        """
        now_ms = _now_ms(now)
        counts = {"total": 0, "healthy": 0, "cooling": 0, "unhealthy": 0, "retired": 0}
        with self._lock:
            for acc in self._accounts:
                counts["total"] += 1
                state = str(acc.get("state") or STATE_HEALTHY)
                if state == STATE_RETIRED or str(acc.get("status") or "") == STATE_RETIRED:
                    counts["retired"] += 1
                elif not self._usable(acc):
                    counts["unhealthy"] += 1
                elif _as_ms(acc.get("cooldownUntil")) > now_ms:
                    counts["cooling"] += 1
                else:
                    counts["healthy"] += 1
        return counts

    def save(self) -> None:
        """原子落盘：同目录 tmp → fsync → os.replace。

        不用 `open(path, "w")` 直接写：写到一半断电/进程被杀，
        池文件就变成半截 JSON，下次启动整个号池读不出来。
        os.replace 在同一分区上是原子的，读到的要么是旧文件要么是新文件。
        """
        with self._lock:
            self._save_locked()

    # ----------------------------------------------------------- 内部
    def _save_locked(self) -> None:
        payload = {
            "schema": SCHEMA,
            "accounts": [dict(acc) for acc in self._accounts],
            "updatedAt": _iso(_now_ms()),
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(
            dir=str(self.path.parent), prefix=f".{self.path.name}.", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self.path)
        except BaseException:
            # 失败就把 tmp 清掉，别在 data/ 里留一地半截文件
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
        self.updated_at = payload["updatedAt"]

    def _find(self, account_id: str) -> dict | None:
        """按 id 找，找不到再按 label 找。

        面板/CLI 里人看到的是 label（croli-xxxx），脚本里用的是 id；
        两种都收，省得调用方自己维护映射。
        """
        key = str(account_id or "").strip()
        if not key:
            return None
        for acc in self._accounts:
            if str(acc.get("id") or "") == key:
                return acc
        for acc in self._accounts:
            if str(acc.get("label") or "") == key:
                return acc
        return None

    @staticmethod
    def _usable(acc: Mapping[str, Any]) -> bool:
        """不管冷却，只看「这个号本身还能不能用」。"""
        if str(acc.get("status") or "") != "active":
            return False
        if acc.get("healthy") is False:
            return False
        return str(acc.get("state") or STATE_HEALTHY) not in _DEAD_STATES

    def _selectable(self, acc: Mapping[str, Any], now_ms: int) -> bool:
        """能不能现在就派发 = 本身可用 + 不在冷却。"""
        if not self._usable(acc):
            return False
        return _as_ms(acc.get("cooldownUntil")) <= now_ms

    @staticmethod
    def _normalize(row: Mapping[str, Any]) -> dict:
        """补齐字段 + 修正类型。

        注册机和 provider 是两个进程，写进来的数据不能全信：
        数字可能是字符串、models 可能是逗号串、state 可能是拼错的值。
        在入口一次修正，后面的代码就不用到处防御。
        """
        acc: dict[str, Any] = dict(_DEFAULTS)
        acc.update(dict(row))

        # models：兼容 "a,b" 字符串写法
        models = acc.get("models")
        if isinstance(models, str):
            models = [m.strip() for m in models.split(",") if m.strip()]
        elif isinstance(models, (list, tuple)):
            models = [str(m).strip() for m in models if str(m or "").strip()]
        else:
            models = []
        acc["models"] = models

        # 数值字段：脏数据归零比抛异常好，一次坏记录不该让整个池读不出来
        for key in ("requests", "failures", "strikes"):
            try:
                acc[key] = max(0, int(acc.get(key) or 0))
            except (TypeError, ValueError):
                acc[key] = 0
        acc["cooldownUntil"] = _as_ms(acc.get("cooldownUntil"))
        acc["lastUsedAt"] = _as_ms(acc.get("lastUsedAt")) or None

        # state：拼错的值退回 healthy，但保留 healthy=False 的语义
        state = str(acc.get("state") or "").strip().lower()
        if state not in _RANK:
            state = STATE_QUARANTINED if acc.get("healthy") is False else STATE_HEALTHY
        acc["state"] = state

        # healthy：没写就按 state 推，别让 None 被当成「不健康」误伤
        if acc.get("healthy") is None:
            acc["healthy"] = state in (STATE_HEALTHY, STATE_DEGRADED)
        else:
            acc["healthy"] = bool(acc.get("healthy"))

        acc["status"] = str(acc.get("status") or "active")
        acc["id"] = str(acc.get("id") or "").strip()
        if not acc["id"]:
            # 没有 id 就没法记账。用 key/label/uid 的哈希生成一个稳定 id，
            # 保证同一个号每次 reload 得到同一个值（不能用随机数，
            # 否则重启后 record_result 找不到原来的记录）。
            seed = f"{acc.get('apiKey') or ''}|{acc.get('label') or ''}|{acc.get('uid') or ''}"
            acc["id"] = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:16]

        return acc

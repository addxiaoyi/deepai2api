"""Croli「注册机」——实际是账号接入机。

前提（必须看清楚，别被文件名骗了）：
    Croli 的账号创建走 Clerk 网页 + 邮箱验证，**没有公开注册接口，不能批量注册**。
    所以这一线的「注册机」不是造号器，它只做一件事：把**已有**的 Croli 账号接进来——
    读本机官方客户端的登录态（auth.json），由 importer 换成网关 Key（csk_），
    再落进号池。这里没有、也不假装有「凭空生成账号」的能力。

为什么拆成 registrar / importer / signing：
    importer  负责「登录态 → csk_」的交换（网络、JWT 解析、错误分类）；
    signing   负责本机设备身份（device_id + 私钥签名），只取一个 device_id 记进号池；
    registrar 只做纯数据转换与号池落盘，不碰 HTTP，也**不 import client.py**。
    这样 client.py → provider.py 的运行时链路不会反向依赖注册工具，避免循环导入；
    号池管理脚本没装 cryptography 也能单独跑。

落盘约定：
    池文件是 {"schema": "dcg.pool/croli@1", "accounts": [...], "updatedAt": ISO}。
    写入必须用同目录 tmp + os.replace：os.replace 在同一分区上是原子的，读到的
    要么是旧文件、要么是新文件；直接 open("w") 写一半断电就会留下半截 JSON，
    下次启动整个号池都读不出来。
    「读 → 改 → 写」全程拿 <pool>.lock（O_EXCL）做跨进程互斥。锁只保护毫秒级
    写窗口，不做业务互斥；被占时按 20ms 轮询重试到 lock_timeout，超时才抛——
    并发导入两个账号时绝不能静默丢掉一个。

去重口径：
    apiKey 相同视为同一个账号（Croli 的 csk_ Key 与账号一一对应）。
    重复导入走「更新」而不是「新增」：保留原 id / createdAt / 健康记账字段，
    只刷新凭据与描述信息，避免运营面板上同一个号出现两行。
"""

from __future__ import annotations

import inspect
import json
import os
import re
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .importer import CroliImportError, import_desktop_account
from .signing import DeviceKeyMissing, load_device_identity

__all__ = [
    "CroliRegistrarError",
    "add_account",
    "import_local_accounts",
    "make_account",
    "mask_key",
]

# 号池格式版本。provider.py 只做兼容读取，写入口径以这里为准。
SCHEMA = "dcg.pool/croli@1"

# 锁轮询间隔：号池写入是毫秒级操作，20ms 足够细，也不会把 CPU 打满。
_LOCK_POLL_SECONDS = 0.02

# 锁的回收阈值。和 src/lock.mjs 的 staleMs=30s 对齐：只有「够老 + 持有进程已死」
# 两个条件同时满足才敢删，避免把另一个进程刚 O_EXCL 创建、还没来得及写内容的活锁删掉。
_LOCK_STALE_MS = 30_000

# 纯数字字符串（epoch 秒/毫秒）判据，用来区分 "1765000000" 和 "2026-01-01T..."。
_NUMERIC_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")

# epoch 秒与毫秒的分界：1e11（约 1973 年之后的毫秒值都会超过它）。
_MS_FLOOR = 100_000_000_000


class CroliRegistrarError(RuntimeError):
    """号池读写的可预期失败。

    带 ``code`` 是为了让 CLI/面板不用解析中文句子：import_cli.py 里
    ``getattr(exc, "code", "FAILED")`` 直接把它回给前端。
    """

    def __init__(self, message: str, *, code: str = "FAILED") -> None:
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# 时间 / 字段归一
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    """当前 UTC 时间，ISO8601 + Z 结尾（和 provider._iso 同一种形状）。"""
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _coerce_iso(value: Any) -> str | None:
    """把 importer 的 expires_at / createdAt 归一成 ISO8601 或 None。

    importer 可能返回三种写法（都见过）：
      - ISO 字符串（JWT 的 exp 被解出来之后常见）；
      - epoch 秒（JWT 原始 exp）；
      - epoch 毫秒（JS 侧 Date.now() 口径）。
    不归一的话，provider 的 _as_ms 虽然也能读，但号池文件里同一列会同时出现
    数字和字符串，人看面板会犯迷糊；统一成 Z 结尾的 ISO 最省事。
    解析不了就原样保留——丢字段比留一个非标准字符串更糟（至少排障时还能看到原值）。
    """
    if value is None or value == "" or isinstance(value, bool):
        return None

    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

    if isinstance(value, (int, float)):
        seconds = float(value)
        if seconds <= 0:
            return None
        if seconds >= _MS_FLOOR:
            seconds /= 1000.0
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat().replace("+00:00", "Z")
        except (OverflowError, OSError, ValueError):
            return None

    text = str(value).strip()
    if not text:
        return None
    if _NUMERIC_RE.match(text):
        return _coerce_iso(float(text))

    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _coerce_models(value: Any) -> list[str]:
    """models 统一成字符串列表。

    importer 正常返回 list，但旧版本/测试里可能是 "a,b" 逗号串；provider 读取时
    也做了同样的兼容，这里提前归一，保证写进池子的类型稳定。
    """
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item or "").strip()]
    return []


def _normalize_account(account: dict) -> dict:
    """校验并补齐直接传进 add_account 的条目（make_account 之外的第二道闸）。"""
    if not isinstance(account, dict):
        raise CroliRegistrarError("账号条目必须是对象", code="BAD_ACCOUNT")

    row = dict(account)
    api_key = str(row.get("apiKey") or "").strip()
    if not api_key:
        raise CroliRegistrarError("账号条目缺少 apiKey", code="BAD_ACCOUNT")
    row["apiKey"] = api_key
    row["id"] = str(row.get("id") or "").strip() or uuid.uuid4().hex
    row["label"] = str(row.get("label") or "").strip()
    row["uid"] = str(row.get("uid") or "").strip()
    row["endpoint"] = str(row.get("endpoint") or "").strip()
    row["models"] = _coerce_models(row.get("models"))
    row["deviceId"] = str(row.get("deviceId") or "").strip()
    row["status"] = str(row.get("status") or "active").strip() or "active"
    row["createdAt"] = _coerce_iso(row.get("createdAt")) or _now_iso()
    row["source"] = str(row.get("source") or "")
    row["expiresAt"] = _coerce_iso(row.get("expiresAt"))
    return row


# ---------------------------------------------------------------------------
# 对外：账号条目构造
# ---------------------------------------------------------------------------


def make_account(imported: dict, *, label: str = "", device_id: str = "") -> dict:
    """把 importer 的结果转成号池条目（纯转换，不读写磁盘）。

    ``imported`` 的契约（由 importer.py 保证）：
        {"key", "endpoint", "uid", "expires_at", "models", "source"}

    label 规则：
        显式 label > ``croli-{uid 前 8 位}`` > ``croli-unknown``。
        先 strip 再判空，避免 ``--label "  "`` 在面板上显示成一格空白。
    """
    if not isinstance(imported, dict):
        raise CroliRegistrarError("importer 返回的结果不是对象", code="BAD_IMPORT")

    api_key = str(imported.get("key") or "").strip()
    if not api_key:
        raise CroliRegistrarError("importer 结果缺少 key（csk_ 网关 Key）", code="BAD_IMPORT")

    uid = str(imported.get("uid") or "").strip()
    endpoint = str(imported.get("endpoint") or "").strip()
    if not endpoint:
        raise CroliRegistrarError("importer 结果缺少 endpoint", code="BAD_IMPORT")

    label_text = str(label or "").strip()
    if not label_text:
        label_text = f"croli-{uid[:8]}" if uid else "croli-unknown"

    return {
        "id": uuid.uuid4().hex,
        "label": label_text,
        "apiKey": api_key,
        "uid": uid,
        "endpoint": endpoint,
        "models": _coerce_models(imported.get("models")),
        "deviceId": str(device_id or "").strip(),
        "status": "active",
        "createdAt": _now_iso(),
        "source": str(imported.get("source") or ""),
        "expiresAt": _coerce_iso(imported.get("expires_at")),
    }


def _merge_account(existing: dict, incoming: dict) -> dict:
    """重复 apiKey 的合并规则：凭据刷新，身份和健康记账保留。

    为什么保留 status/state/strikes/requests/failures 等字段：
        这些是 provider.py 的运行时记账。一次重新导入（用户重新登录客户端）
        不代表一个刚被隔离的号就复活了；把它拉回 active 只会让它继续撞 429。
        真要复活，交给 provider 的 record_result：成功一次自然清零。
    为什么 id / createdAt 保留：
        面板上的历史记录（lastUsedAt、审计）都挂在 id 上，换 id 等于号池里
        突然多出一个「新号」、旧号失踪。
    """
    merged = dict(existing)
    merged["id"] = str(existing.get("id") or "").strip() or incoming["id"]
    merged["createdAt"] = _coerce_iso(existing.get("createdAt")) or incoming["createdAt"]

    # 描述字段以最新导入为准（label 允许运营在 CLI 用 --label 覆盖）。
    for field in ("label", "uid", "endpoint", "apiKey"):
        value = str(incoming.get(field) or "").strip()
        if value:
            merged[field] = value

    if isinstance(incoming.get("models"), list):
        merged["models"] = list(incoming["models"])

    # 设备号/来源/过期时间只在本次确实拿到时才更新：设备私钥临时读不到时
    # 不能把之前记录的好 deviceId 擦成空串。
    for field in ("deviceId", "source"):
        value = str(incoming.get(field) or "").strip()
        if value:
            merged[field] = value
    if incoming.get("expiresAt"):
        merged["expiresAt"] = incoming["expiresAt"]

    if not merged.get("status"):
        merged["status"] = incoming.get("status") or "active"
    return merged


# ---------------------------------------------------------------------------
# 对外：号池写入
# ---------------------------------------------------------------------------


def add_account(pool_path: str, account: dict, *, lock_timeout: float = 30.0) -> dict:
    """读池 → 按 apiKey 去重（相同则更新）→ 原子写回。

    返回 ``{"added": bool, "account": {...}, "total": int}``。
    """
    path_text = str(pool_path or "").strip()
    if not path_text:
        raise CroliRegistrarError("号池路径为空", code="BAD_POOL_PATH")
    path = Path(os.path.expanduser(path_text))
    incoming = _normalize_account(account)

    with _pool_lock(path, lock_timeout):
        data = _read_pool(path)
        accounts: list[dict] = data["accounts"]

        api_key = incoming["apiKey"]
        saved: dict | None = None
        added = True
        for index, row in enumerate(accounts):
            if str(row.get("apiKey") or "").strip() == api_key:
                saved = _merge_account(row, incoming)
                accounts[index] = saved
                added = False
                break
        if saved is None:
            saved = incoming
            accounts.append(saved)

        data["schema"] = SCHEMA
        data["updatedAt"] = _now_iso()
        _atomic_write_json(path, data)

    return {"added": added, "account": dict(saved), "total": len(accounts)}


def import_local_accounts(
    pool_path: str,
    *,
    auth_files: Iterable[str] | str | None = None,
    transport: Any = None,
) -> dict:
    """批量导入本机 Croli 登录态。

    对每个 auth.json 走一遍 ``import_desktop_account → make_account → add_account``。
    单个文件失败只记进 ``failed``，不拖垮整批：本机可能同时装了稳定版/内测版，
    其中一个 auth.json 过期不该让另一个能用的号也导不进来。

    参数：
        auth_files: 显式文件列表；None 时按官方客户端路径自动发现（见
                    _candidate_auth_files），都找不到就把空路径交给 importer，
                    让它抛出带「找过哪些路径」的完整报错。
        transport:  注入给 importer 的 HTTP 传输层（测试/代理用），原样透传。

    返回 ``{"imported": n, "skipped": n, "failed": [{"file","error"}], "total": int}``。
    skipped 指 apiKey 已在池里（重复导入）的文件数。
    """
    plan = _resolve_auth_files(auth_files)
    device_id = _load_device_id()

    imported_count = 0
    skipped = 0
    failed: list[dict[str, str]] = []
    total: int | None = None

    for file_text, optional in plan:
        if file_text:
            path = Path(os.path.expanduser(file_text))
            if not path.is_file():
                if optional:
                    continue
                failed.append({"file": file_text, "error": "文件不存在"})
                continue
        else:
            path = None

        try:
            document = _call_importer(str(path) if path else "", transport)
            account = make_account(document, device_id=device_id)
        except CroliImportError as exc:
            failed.append({"file": file_text, "error": str(exc)})
            continue
        except CroliRegistrarError as exc:
            failed.append({"file": file_text, "error": str(exc)})
            continue
        except Exception as exc:  # noqa: BLE001 - 单文件失败不能中断整批
            failed.append({"file": file_text, "error": f"{type(exc).__name__}: {exc}"})
            continue

        # 号池级错误（锁超时、文件损坏）不在这里吞：继续导下一个文件只会
        # 在同一个 30s 超时上再撞一次，让调用方立刻看到根因更有用。
        saved = add_account(pool_path, account)
        total = int(saved["total"])
        if saved["added"]:
            imported_count += 1
        else:
            skipped += 1

    if total is None:
        total = _pool_total(pool_path)

    return {
        "imported": imported_count,
        "skipped": skipped,
        "failed": failed,
        "total": total,
    }


def mask_key(key: str) -> str:
    """日志/面板用的 Key 掩码：保留前 8 位与后 4 位。

    前 8 位足够认出 ``csk_`` 前缀和渠道，后 4 位方便和号池文件核对；
    中间全部隐去。太短的 Key 直接全星号，避免「掩了个寂寞」。
    """
    text = str(key or "").strip()
    if not text:
        return ""
    if len(text) <= 8:
        return "*" * len(text)
    return f"{text[:8]}…{text[-4:]}"


# ---------------------------------------------------------------------------
# 内部：读取 / 写入 / 锁
# ---------------------------------------------------------------------------


def _read_pool(path: Path) -> dict:
    """读号池；不存在/空文件按空池处理，损坏则报错而不是覆盖。

    为什么坏 JSON 不自动重建空池：
        那会把用户已有的几十个号一次清空。正确做法是报 POOL_CORRUPT，
        让人先备份/修复；注册机不能当「格式化工具」。
    """
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"schema": SCHEMA, "accounts": [], "updatedAt": None}
    except OSError as exc:
        raise CroliRegistrarError(f"读取号池失败：{path}（{exc}）", code="POOL_READ") from exc

    if not raw.strip():
        return {"schema": SCHEMA, "accounts": [], "updatedAt": None}

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CroliRegistrarError(f"号池不是合法 JSON：{path}（{exc}）", code="POOL_CORRUPT") from exc

    if not isinstance(data, dict):
        raise CroliRegistrarError(f"号池根节点不是对象：{path}", code="POOL_CORRUPT")

    schema = str(data.get("schema") or "").strip()
    if schema and schema != SCHEMA:
        raise CroliRegistrarError(
            f"号池 schema 不匹配：期望 {SCHEMA}，实际 {schema}（{path}）",
            code="POOL_SCHEMA",
        )

    rows = data.get("accounts")
    if rows is None:
        rows = []
    if not isinstance(rows, list):
        raise CroliRegistrarError(f"号池 accounts 不是数组：{path}", code="POOL_CORRUPT")
    if any(not isinstance(row, dict) for row in rows):
        # 直接丢弃非对象行会在下一次写盘时永久删掉它们，宁可报错让人来看。
        raise CroliRegistrarError(f"号池 accounts 里有非对象条目：{path}", code="POOL_CORRUPT")

    data["schema"] = SCHEMA
    data["accounts"] = rows
    return data


def _pool_total(pool_path: str) -> int:
    """读当前号数（只读，不建文件）。读不出来时按 0 报，避免状态查询把 CLI 打崩。"""
    try:
        return len(_read_pool(Path(os.path.expanduser(str(pool_path))))["accounts"])
    except (CroliRegistrarError, OSError):
        return 0


def _atomic_write_json(path: Path, payload: dict) -> None:
    """同目录 tmp → fsync → os.replace；失败清掉 tmp，不留半截文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


@contextmanager
def _pool_lock(pool_path: Path, timeout: float):
    """``<pool>.lock`` 跨进程互斥，O_EXCL 创建，超时抛 POOL_LOCKED。

    锁文件内容固定是 ``{"pid": <int>, "at": <epoch 毫秒>}``：pid 用来判断持有者
    是否还活着（崩溃残留可回收），at 让别的进程不用相信本机时钟之外的 mtime 精度。
    """
    try:
        timeout_s = max(0.0, float(timeout))
    except (TypeError, ValueError):
        timeout_s = 30.0

    lock_path = Path(f"{pool_path}.lock")
    pool_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout_s

    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            # 先看看是不是崩溃残留；是就回收后立刻重试，不是就睡 20ms 再来。
            if _reclaim_stale_lock(lock_path):
                continue
            if time.monotonic() >= deadline:
                raise CroliRegistrarError(
                    f"号池被其他进程占用，等待 {timeout_s:g}s 超时：{lock_path}",
                    code="POOL_LOCKED",
                )
            time.sleep(_LOCK_POLL_SECONDS)
            continue
        except OSError as exc:
            raise CroliRegistrarError(f"创建号池锁失败：{lock_path}（{exc}）", code="POOL_LOCK_FAILED") from exc

        try:
            payload = json.dumps({"pid": os.getpid(), "at": int(time.time() * 1000)}, separators=(",", ":"))
            os.write(fd, payload.encode("utf-8"))
            os.fsync(fd)
        except BaseException:
            # 写不进 pid 的锁是废锁，清掉再上抛，别让下一次调用白等 30 秒。
            try:
                os.unlink(lock_path)
            except OSError:
                pass
            raise
        finally:
            os.close(fd)
        break

    try:
        yield
    finally:
        try:
            os.unlink(lock_path)
        except FileNotFoundError:
            pass
        except OSError:
            # 释放失败不该掩盖已经成功的写入结果；最坏情况是留一把 30s 后可回收的锁。
            pass


def _reclaim_stale_lock(lock_path: Path) -> bool:
    """回收「够老且持有进程已死」的锁；返回 True 表示已删、可以立即重试。"""
    try:
        raw = lock_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return True
    except OSError:
        return False

    try:
        info = json.loads(raw)
        pid = int(info.get("pid") or 0)
        at_ms = float(info.get("at") or 0)
    except (AttributeError, ValueError, TypeError, json.JSONDecodeError):
        # 空文件/半截 JSON 可能是持有者刚 O_EXCL 创建、还没 write 的那几微秒。
        # 读不出来不等于崩溃残留，只有 mtime 确实超过阈值才敢删（锁误删会导致丢账号）。
        try:
            age_ms = (time.time() - lock_path.stat().st_mtime) * 1000.0
        except OSError:
            return True
        if age_ms <= _LOCK_STALE_MS:
            return False
        try:
            lock_path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            return False
        return True

    age_ms = (time.time() * 1000.0 - at_ms) if at_ms > 0 else float("inf")
    if age_ms <= _LOCK_STALE_MS:
        return False
    if _pid_alive(pid):
        return False
    try:
        lock_path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        return False
    return True


def _pid_alive(pid: int) -> bool:
    """判断 pid 是否还活着（跨平台，且绝不能在 Windows 上误杀进程）。

    注意：Windows 上不能用 ``os.kill(pid, 0)``——Python 会把它翻译成
    TerminateProcess，等于把别人进程杀了。这里用 OpenProcess + GetExitCodeProcess。
    """
    if pid <= 0:
        return False

    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        process_query_limited_information = 0x1000
        still_active = 259
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

        handle = kernel32.OpenProcess(process_query_limited_information, False, int(pid))
        if not handle:
            # ACCESS_DENIED 说明进程存在但不是我们能打开的；其余错误按不存在处理。
            return ctypes.get_last_error() == 5
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == still_active
        finally:
            kernel32.CloseHandle(handle)

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


# ---------------------------------------------------------------------------
# 内部：auth 文件发现与 importer 调用
# ---------------------------------------------------------------------------


def _candidate_auth_files() -> list[str]:
    """官方客户端 auth.json 的候选路径（对齐 Node 侧 defaultCroliAuthFiles）。

    顺序：APPDATA（Windows）→ macOS Application Support → XDG_CONFIG_HOME/~/.config，
    每层都试 Croli / croli 两种目录名（Windows 文件系统大小写不敏感，但 Linux 敏感）。
    """
    roots: list[Path] = []
    appdata = os.environ.get("APPDATA", "").strip()
    if appdata:
        roots.append(Path(appdata))
    if sys.platform.startswith("darwin"):
        roots.append(Path.home() / "Library" / "Application Support")
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    roots.append(Path(xdg) if xdg else Path.home() / ".config")

    files: list[str] = []
    seen: set[str] = set()
    for root in roots:
        for name in ("Croli", "croli"):
            candidate = str(root / name / "auth.json")
            fingerprint = os.path.normcase(os.path.abspath(candidate))
            if fingerprint not in seen:
                seen.add(fingerprint)
                files.append(candidate)
    return files


def _resolve_auth_files(auth_files: Iterable[str] | str | None) -> list[tuple[str, bool]]:
    """把 auth_files 参数归一成 [(路径, 是否必填)]。

    - None：自动发现；找到几个导几个，全没找到就交空路径给 importer 报完整错误。
    - 显式列表：每个都算必填，文件不存在计入 failed（多半是 --auth-file 写错了）。
    """
    if auth_files is None:
        env_file = os.environ.get("CROLI_AUTH_FILE", "").strip()
        if env_file:
            # 环境变量是显式覆盖，找不到就该报错，而不是悄悄去猜别的路径。
            return [(env_file, False)]
        found = [candidate for candidate in _candidate_auth_files() if Path(candidate).is_file()]
        if found:
            # 自动发现的候选路径是可选的：某个安装目录没装客户端很正常，跳过即可。
            return [(candidate, True) for candidate in found]
        return [("", False)]

    if isinstance(auth_files, (str, os.PathLike)):
        auth_files = [auth_files]

    plan: list[tuple[str, bool]] = []
    for item in auth_files:
        text = str(item or "").strip()
        if text:
            plan.append((text, False))
    return plan


def _call_importer(auth_file: str, transport: Any) -> dict:
    """调用 importer，兼容它可能还没有 transport 参数的过渡期。

    用 inspect 而不是 try/except TypeError：后者会把 importer 内部真正的 TypeError
    也当成「签名不匹配」吞掉，排障时找不到北。
    """
    kwargs: dict[str, Any] = {}
    if auth_file:
        kwargs["auth_file"] = auth_file
    if transport is not None:
        try:
            params = inspect.signature(import_desktop_account).parameters
        except (TypeError, ValueError):
            # 有些包装器（C 扩展/部分 mock）拿不到签名；此时宁可不传 transport，
            # 也不要因为反射失败把整批导入打断。
            params = {}
        accepts_transport = "transport" in params or any(
            param.kind is inspect.Parameter.VAR_KEYWORD for param in params.values()
        )
        if accepts_transport:
            kwargs["transport"] = transport
    return import_desktop_account(**kwargs)


def _load_device_id() -> str:
    """读本机设备 id；读不到就空串。

    设备身份是请求签名用的，不是「导入账号」的前置条件：号池条目先记下来，
    真正发请求时 client.py 会自己再 load_device_identity，缺了会给出可操作报错。
    这里如果因为没装客户端就整批导入失败，反而把「换 Key」这件事也堵死了。
    """
    try:
        identity = load_device_identity()
    except (DeviceKeyMissing, OSError):
        return ""
    except Exception:  # noqa: BLE001 - 设备身份是可选增强，不能阻断导入
        return ""
    return str(getattr(identity, "device_id", "") or "").strip()

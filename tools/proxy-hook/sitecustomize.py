"""代理使用结果自动上报（sitecustomize 注入）。

为什么用 sitecustomize：
    注册机有二十多个 Python 包，一个个人工加 `report()` 既慢又容易漏。
    Python 启动时会自动 import `sitecustomize`（只要它在 sys.path 上），
    所以把这层挂在 PYTHONPATH 里，**所有**子进程自动生效，注册机一行都不用改。

做什么：
    给 `httpx.Client.send` 打一个薄壳：请求成功/失败时，如果这个 client
    真的配了代理，就把结果追加到 `PROXY_REPORT_FILE`。
    这正是代理池缺的那一路信号 —— 「目标站到底认不认这条出口 IP」。

什么时候不生效：
    · 没设 `PROXY_REPORT_FILE`（默认关，避免影响测试和交互式使用）
    · 没装 httpx
    · client 没配代理（没配就没有可上报的东西）

边界：
    只旁听，不改请求、不改响应、不重试。异常一律吞掉 ——
    上报失败绝不能把注册流程带崩。
"""

from __future__ import annotations

import json
import os
import threading
import time

_LOCK = threading.Lock()
_PATCHED = False


def _report_path() -> str:
    return os.environ.get("PROXY_REPORT_FILE", "").strip()


def _mask_proxy(value: str) -> str:
    return value


def _write(row: dict) -> None:
    path = _report_path()
    if not path:
        return
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with _LOCK:
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _install() -> None:
    global _PATCHED
    if _PATCHED or not _report_path():
        return

    try:
        import httpx
    except Exception:  # noqa: BLE001 - 没装 httpx 就没什么可做的
        return

    original_init = httpx.Client.__init__
    original_send = httpx.Client.send

    def patched_init(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        # httpx 0.28 起 `client.proxy` 不再保留构造参数（代理藏在 transport 里），
        # 所以必须在这里把用户传的 proxy 记下来，否则 send 时根本不知道用的哪条线。
        proxy = kwargs.get("proxy", None)
        if proxy is None and "proxies" in kwargs:
            proxy = kwargs.get("proxies")
        try:
            setattr(self, "_dcg_proxy", str(proxy) if proxy else "")
        except Exception:  # noqa: BLE001
            pass
        return original_init(self, *args, **kwargs)

    def send(self, request, **kwargs):  # type: ignore[no-untyped-def]
        proxy = ""
        try:
            proxy = str(getattr(self, "_dcg_proxy", "") or "")
            if not proxy:
                # 兼容老版本 httpx（<=0.27 会把字符串留在 client.proxy 上）
                proxy = str(getattr(self, "proxy", "") or "")
        except Exception:  # noqa: BLE001
            proxy = ""

        try:
            response = original_send(self, request, **kwargs)
        except Exception as exc:  # noqa: BLE001 - 连不上是最强的失败信号
            if proxy:
                _write(
                    {
                        "ts": time.time(),
                        "proxy": proxy,
                        "ok": False,
                        "status": 0,
                        "line": os.environ.get("LINE_ID", ""),
                        "error": f"{exc.__class__.__name__}: {exc}"[:200],
                    }
                )
            raise

        if proxy:
            status = int(getattr(response, "status_code", 0) or 0)
            # 只有 403/407 是「这条出口被拒了」——目标站封 IP、或代理要认证。
            # 401/429 是线路自己的事；4xx 其余（404/422…）和 5xx 都是目标站的行为，
            # 代理不可能造成这些，算在它头上会误伤。
            ok = status not in (403, 407)
            _write(
                {
                    "ts": time.time(),
                    "proxy": proxy,
                    "ok": ok,
                    "status": status,
                    "line": os.environ.get("LINE_ID", ""),
                    "error": "" if ok else f"HTTP {status}",
                }
            )
        return response

    httpx.Client.__init__ = patched_init  # type: ignore[assignment]
    httpx.Client.send = send  # type: ignore[assignment]
    _PATCHED = True


try:
    _install()
except Exception:  # noqa: BLE001 - sitecustomize 抛异常会让 Python 启动失败，必须兜住
    pass
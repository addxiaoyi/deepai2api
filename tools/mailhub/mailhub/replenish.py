"""邮箱池自动补货：低于阈值就从可造号的 provider 拉一批。

为什么要自动补：
    注册机一次跑几十个号，池里几百个邮箱看着多，实际两三天就见底。
    手工 import 的结果就是「跑到一半 POOL_EMPTY」——整批任务白跑。

两种补货模式（差别在于「凭据从哪来」）：

    static   provider 的密码是全局的（IMAP / Cloudflare catch-all），
             池里只需要地址；用的时候从配置里取同一个密码。
    per-address  provider 每个地址一个随机密码（DuckMail / mail.tm），
             密码写进旁边的 secrets 文件（0600），按地址反查。

为什么不把密码塞进池的 meta：
    pool.py 刻意让明文密码不进 SQL（只存 sha256 指纹）。补货这条路径如果
    把密码塞回去，等于把那个设计从后门破坏了。
"""

from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from .pool import MailPool, MailPoolError

DEFAULT_TARGET = 50
DEFAULT_BATCH = 20


class ReplenishError(RuntimeError):
    def __init__(self, message: str, *, code: str = "REPLENISH_FAILED") -> None:
        super().__init__(message)
        self.code = code


def secrets_path_for(db_path: str | Path) -> Path:
    """per-address 密码文件跟库放同一个目录，名字带 .secrets 后缀。"""
    return Path(str(db_path)).with_suffix(".secrets.json")


def _load_secrets(path: Path) -> dict[str, dict[str, str]]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_secrets(path: Path, rows: dict[str, dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f"{path.suffix}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def replenish(
    db_path: str | Path,
    *,
    mint: Callable[[], dict[str, Any]],
    target: int = DEFAULT_TARGET,
    batch: int = DEFAULT_BATCH,
    provider: str = "duckmail",
    dry_run: bool = False,
) -> dict[str, Any]:
    """把池补到 target 个可用号。

    `mint()` 每次返回 ``{"address": "...", "password": "..."}`` —— 由调用方
    决定怎么造（DuckMail 打 API、IMAP 拼域名）。这样这个函数不依赖任何 provider。
    """
    pool = MailPool(db_path)
    try:
        stats = pool.stats()
        available = int(stats.get("available", 0)) + int(stats.get("leased", 0))
        need = max(0, int(target) - available)
        if need <= 0:
            return {"ok": True, "needed": 0, "minted": 0, "added": 0, "skipped": 0, "stats": stats}
        if dry_run:
            return {"ok": True, "needed": need, "minted": 0, "added": 0, "skipped": 0, "dryRun": True, "stats": stats}

        want = min(need, max(1, int(batch)))
        secrets_file = secrets_path_for(db_path)
        secrets = _load_secrets(secrets_file)

        minted = 0
        added = 0
        skipped = 0
        errors: list[str] = []

        for _ in range(want):
            try:
                row = mint()
            except Exception as exc:  # noqa: BLE001 - provider 的异常类型各异
                errors.append(str(exc)[:160])
                # 连续失败就别硬撑了：一次拿不到可能是限流，拿五次都拿不到是坏了
                if len(errors) >= 3:
                    break
                continue

            address = str(row.get("address") or "").strip()
            if not address:
                errors.append("mint 返回了空地址")
                continue
            minted += 1

            password = str(row.get("password") or "")
            if password:
                secrets[address.lower()] = {"password": password, "provider": provider}

            try:
                pool.add(address, provider=provider, meta={"minted": True, "mintedAt": time.time()})
                added += 1
            except MailPoolError as exc:
                # DUPLICATE_ADDRESS 是正常情况（撞名），不算错误
                if getattr(exc, "code", "") == "DUPLICATE_ADDRESS":
                    skipped += 1
                else:
                    errors.append(f"{address}: {exc}")

        if secrets:
            _save_secrets(secrets_file, secrets)

        return {
            "ok": True,
            "needed": need,
            "minted": minted,
            "added": added,
            "skipped": skipped,
            "errors": errors[:5],
            "stats": pool.stats(),
        }
    finally:
        pool.close()


def secret_for(db_path: str | Path, address: str) -> str:
    """按地址取 per-address 密码（供 provider 构造时用）。"""
    rows = _load_secrets(secrets_path_for(db_path))
    return str(rows.get(str(address).lower(), {}).get("password") or "")

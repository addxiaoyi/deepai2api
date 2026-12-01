"""protoreg — 通用协议注册机 + 号池（spec 驱动）。"""

from __future__ import annotations

__version__ = "0.1.0"

from . import engine, exporters, spec  # noqa: F401
from .engine import RunError, RunResult, dig, dry_run, render, run  # noqa: F401
from .exporters import Exporter, export, load_exporters  # noqa: F401
from .spec import SiteSpec, SpecError, Step, load_dir, load_spec  # noqa: F401
from .pull import NewApiPuller, normalize_channel, pull_into  # noqa: F401
from .push import NewApiPusher, PushError, PushResult, channel_from_record  # noqa: F401
from .store import Pool  # noqa: F401
from .sync import SyncPlan, apply_pull, plan  # noqa: F401

__all__ = [
    "__version__",
    "Exporter",
    "NewApiPuller",
    "NewApiPusher",
    "Pool",
    "SyncPlan",
    "apply_pull",
    "PushError",
    "PushResult",
    "channel_from_record",
    "RunError",
    "RunResult",
    "SiteSpec",
    "SpecError",
    "Step",
    "dig",
    "dry_run",
    "engine",
    "export",
    "exporters",
    "normalize_channel",
    "plan",
    "pull_into",
    "load_dir",
    "load_exporters",
    "load_spec",
    "render",
    "run",
    "spec",
]

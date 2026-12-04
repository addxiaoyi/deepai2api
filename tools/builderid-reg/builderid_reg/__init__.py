"""AWS Builder ID 注册机。"""

from .driver import BaseDriver, DriverError, PlaywrightDriver, StaticDriver, build_driver
from .registrar import (
    REGIONS,
    STEPS,
    BuilderIdError,
    BuilderIdRegistrar,
    build_steps,
    generate_password,
)

__all__ = [
    "BuilderIdRegistrar",
    "BuilderIdError",
    "build_steps",
    "generate_password",
    "REGIONS",
    "STEPS",
    "BaseDriver",
    "DriverError",
    "StaticDriver",
    "PlaywrightDriver",
    "build_driver",
]

__version__ = "0.2.0"

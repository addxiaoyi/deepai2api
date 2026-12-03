"""AWS Builder ID 注册机。"""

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
]

__version__ = "0.1.0"

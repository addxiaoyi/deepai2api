"""aws_reg — AWS 账号注册机（signup REST v1.0 + hCaptcha + 手机验证）。"""

from __future__ import annotations

__version__ = "0.1.0"

from .api import (  # noqa: F401
    ACCOUNT_CENTER,
    SIGNUP_API,
    SIGNUP_PAGE,
    AwsError,
    AwsSignup,
    Capability,
    SignupRequest,
    capability,
    probe,
)
from .identity import Identity, make_identity, make_password, parse_identities  # noqa: F401
from .store import Store  # noqa: F401

__all__ = [
    "__version__",
    "ACCOUNT_CENTER",
    "SIGNUP_API",
    "SIGNUP_PAGE",
    "AwsError",
    "AwsSignup",
    "Capability",
    "Identity",
    "SignupRequest",
    "Store",
    "capability",
    "make_identity",
    "make_password",
    "parse_identities",
    "probe",
]

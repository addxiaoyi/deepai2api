"""Poe GraphQL operation templates observed on the live signup flow (2026-11-25).

Poe posts a named operation plus a content hash; the hash is per-deployment, so it
lives here as data and can be overridden from config without touching code. If a
hash goes stale the server answers `OPERATION_HASH_MISMATCH` and the runner
re-captures it from the site's own request (see `protocol.capture_templates`).
"""

from __future__ import annotations

SEND_CODE = "MainSignupLoginSection_sendVerificationCodeMutation_Mutation"
SIGNUP_CODE = "SignupOrLoginWithCodeSection_signupWithVerificationCodeMutation_Mutation"

TEMPLATES: dict[str, dict] = {
    SEND_CODE: {
        "hash": "1dd8b92bf3739a39e34d06d5b673ec25870b9727354f3f9b26361eba2430a452",
        "variables": {
            "emailAddress": "",
            "phoneNumber": None,
            "recaptchaToken": "",
        },
    },
    SIGNUP_CODE: {
        "hash": "bed7d65dacf2bc72c6c94c4718fbb7edf2f2629c4efa604575a8e0f7e5e9fb86",
        "variables": {
            "verificationCode": "",
            "emailAddress": "",
            "phoneNumber": None,
            "subscriptions": [],
        },
    },
}

# Statuses the sendVerificationCode mutation can answer with, and what they mean.
SEND_CODE_STATUS = {
    "user_with_confirmed_email_not_found": "signup",   # good: no account yet, code sent
    "user_with_unconfirmed_email": "signup",           # resend on a half-finished signup
    "user_exists": "exists",                           # already registered -> login path
    "invalid_email": "invalid",
    "automated_request_detected": "automated",
}


def build(query_name: str, **variables) -> dict:
    template = TEMPLATES[query_name]
    merged = dict(template["variables"])
    merged.update(variables)
    return {
        "queryName": query_name,
        "variables": merged,
        "extensions": {"hash": template["hash"]},
    }


def overlay_gql_ops() -> dict[str, list[str]]:
    """上游快照里的 GraphQL operation 名单（自动逆向产出）。"""
    try:
        import sys
        from pathlib import Path as _Path

        root = _Path(__file__).resolve().parents[2] / "revcache"
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from revcache.adapters import gql_ops  # type: ignore import-not-found

        return gql_ops("poe")
    except Exception:  # noqa: BLE001
        return {"ops": [], "hashes": []}


def _local_operation_names() -> list[str]:
    """本文件里定义的 operation 名（用于和上游对比）。"""
    import re as _re
    from pathlib import Path as _Path

    try:
        text = _Path(__file__).read_text(encoding="utf-8")
    except Exception:  # noqa: BLE001
        return []
    return sorted(set(_re.findall(r"(?:query|mutation)\s+([A-Za-z][A-Za-z0-9_]{2,48})", text)))


def overlay_gql_diff() -> dict[str, list[str]]:
    """本地模板 vs 上游快照：`missingUpstream` 非空说明模板要改。"""
    try:
        import sys
        from pathlib import Path as _Path

        root = _Path(__file__).resolve().parents[2] / "revcache"
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from revcache.adapters import gql_diff  # type: ignore import-not-found

        return gql_diff("poe", _local_operation_names())
    except Exception:  # noqa: BLE001
        return {"missingUpstream": [], "unknownLocal": []}

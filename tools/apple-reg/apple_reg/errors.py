"""Apple 路线的失败分类。批量跑的时候按 kind 决定"重试/换号/停下"。"""

from __future__ import annotations

# —— Apple 登录侧 ——
KIND_LOGIN_FAILED = "apple_login_failed"        # 账号密码不对
KIND_2FA = "apple_2fa_required"                 # 要 6 位码但没 secret / 码不对
KIND_DISABLED = "apple_disabled"                # Apple ID 被停用
KIND_LOCKED = "apple_locked"                    # -20209：账号被锁，要去 iForgot 解锁
KIND_BLOCKED = "apple_blocked"                  # 尝试次数过多 / 设备验证
KIND_CODE_MISSING = "apple_code_missing"        # 授权走完但没拿到 code

# —— 换 Key / 校验 ——
KIND_NO_API_KEY = "deepai_no_api_key"           # exchange 没给 api_key
KIND_SOCIAL_ONLY = "social_login_required"      # 上游说"必须社交登录"（邮箱号的典型错误）
KIND_NO_CREDIT = "deepai_no_credit"             # 号在但没有额度

# 这些错误"换个号"才有意义，不该对同一个号重试
FATAL = {KIND_LOGIN_FAILED, KIND_DISABLED, KIND_BLOCKED, KIND_2FA, KIND_SOCIAL_ONLY, KIND_LOCKED}


class AppleError(RuntimeError):
    kind = "apple_error"

    def __init__(self, message: str, *, kind: str = "", detail: object = None) -> None:
        super().__init__(message)
        if kind:
            self.kind = kind
        self.detail = detail

    @property
    def retryable(self) -> bool:
        return self.kind not in FATAL

"""把「注册前置」和「邮箱配置」接到 Open WebUI 后端路由。

后端是网关的薄代理，所以每个端点都是一行 gw()。加四个：

    GET  /api/v1/deepai/register/readiness
    GET  /api/v1/deepai/mailhub/config
    POST /api/v1/deepai/mailhub/config
    POST /api/v1/deepai/mailhub/probe
"""

from __future__ import annotations

import shutil
from pathlib import Path

ROUTER = Path("vendor/open-webui/backend/open_webui/routers/deepai.py")
PATCHED = Path("patches/files/backend/open_webui/routers/deepai.py")

BLOCK = '''

# ---------------------------------------------------------------------------
# 注册前置 / 邮箱配置
#
# 这两组是"能不能开始注册"的前置条件。以前只能改 data/mailhub.json，
# 或者点一次注册失败看日志；现在面板上有状态和表单。
# ---------------------------------------------------------------------------


class MailhubConfigForm(BaseModel):
    provider: str = ""
    host: str = ""
    user: str = ""
    password: str = ""
    domain: str = ""
    base: str = ""
    admin_auth: str = ""
    api_key: str = ""
    accounts_file: str = ""


@router.get("/register/readiness")
async def register_readiness(user=Depends(get_admin_user)):
    """每条线离"能注册"还差什么：注册机 / 邮箱 / 验证码。"""
    return await gw("/api/admin/register/readiness", timeout=30)


@router.get("/mailhub/config")
async def mailhub_config(user=Depends(get_admin_user)):
    """读邮箱配置。密码只回显"有没有配"，不回显明文。"""
    return await gw("/api/admin/mailhub/config", timeout=30)


@router.post("/mailhub/config")
async def mailhub_config_save(form_data: MailhubConfigForm, user=Depends(get_admin_user)):
    body = {
        "provider": form_data.provider,
        "host": form_data.host,
        "user": form_data.user,
        "password": form_data.password,
        "domain": form_data.domain,
        "base": form_data.base,
        "admin_auth": form_data.admin_auth,
        "api_key": form_data.api_key,
        "accounts_file": form_data.accounts_file,
    }
    return await gw("/api/admin/mailhub/config", method="POST", json_body=body, timeout=30)


@router.post("/mailhub/probe")
async def mailhub_probe(user=Depends(get_admin_user)):
    """真去跑一次 mailhub probe（拿地址，不发信）。"""
    return await gw("/api/admin/mailhub/probe", method="POST", json_body={}, timeout=90)
'''


def patch(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    if "/mailhub/config" in text:
        print("已存在，跳过:", path)
        return
    text = text.rstrip() + "\n" + BLOCK
    path.write_text(text, encoding="utf-8")
    print("已追加邮件配置路由:", path)


if ROUTER.exists():
    patch(ROUTER)
if PATCHED.exists():
    patch(PATCHED)
if ROUTER.exists():
    shutil.copy2(ROUTER, PATCHED)
    print("已同步 patches")

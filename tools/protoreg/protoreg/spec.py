"""声明式注册协议：一个站点 = 一份 JSON，不用写代码。

设计目标（对齐 new-api / sub2api 的用法）：

* **协议优先**：能用 HTTP 走完的，就别开浏览器；
* **步骤可组合**：`发码 → 注册 → 换 token → 建 key`，每步只声明 method/url/body/取值路径；
* **变量流转**：上一步响应里的值可以存成变量，下一步用 `{var}` 引用；
* **可导出**：池里的账号能直接渲染成 new-api 渠道 JSON 或 sub2api 账号行。

一个 spec 长这样：

```json
{
  "id": "agnes",
  "name": "Agnes AI",
  "apiBase": "https://api.agnes-ai.cn/v1",
  "base": "https://platform.agnes-ai.com",
  "steps": [
    {"name": "send", "method": "GET", "url": "{base}/api/verification",
     "query": {"email": "{email}", "purpose": "register"}, "save": {"ticket": "ticket"}},
    {"name": "signup", "method": "POST", "url": "{base}/api/user/register",
     "json": {"email": "{email}", "password": "{password}", "code": "{code}"},
     "save": {"session": "data.token"}},
    {"name": "mint", "method": "POST", "url": "{base}/api/token",
     "headers": {"Authorization": "Bearer {session}"},
     "json": {"name": "dcg"}, "key": "data.key"}
  ]
}
```

`code` 变量由邮箱层（mailhub）提供；需要验证码时用 `"captcha": {"kind": "turnstile", "sitekey": "...", "var": "captcha"}`。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ALLOWED_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}


class SpecError(RuntimeError):
    def __init__(self, message: str, *, kind: str = "protoreg_bad_spec", detail: Any = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.detail = detail


@dataclass(slots=True)
class Step:
    name: str
    method: str = "POST"
    url: str = ""
    json_body: dict[str, Any] | None = None
    form_body: dict[str, Any] | None = None
    query: dict[str, Any] | None = None
    headers: dict[str, str] = field(default_factory=dict)
    save: dict[str, str] = field(default_factory=dict)  # 变量名 -> 响应取值路径
    key: str = ""  # 响应里 key 的路径（有就说明这步产出 Key）
    expect: tuple[int, ...] = (200, 201)
    optional: bool = False  # 失败也继续（比如可选的开通步骤）

    @classmethod
    def from_dict(cls, payload: dict[str, Any], index: int) -> "Step":
        name = str(payload.get("name") or f"step{index}")
        method = str(payload.get("method") or "POST").upper()
        if method not in ALLOWED_METHODS:
            raise SpecError(f"步骤 {name} 的 method 不合法：{method}")
        url = str(payload.get("url") or "")
        if not url:
            raise SpecError(f"步骤 {name} 缺 url")
        return cls(
            name=name,
            method=method,
            url=url,
            json_body=payload.get("json"),
            form_body=payload.get("form"),
            query=payload.get("query"),
            headers={str(k): str(v) for k, v in (payload.get("headers") or {}).items()},
            save={str(k): str(v) for k, v in (payload.get("save") or {}).items()},
            key=str(payload.get("key") or ""),
            expect=tuple(int(x) for x in (payload.get("expect") or (200, 201))),
            optional=bool(payload.get("optional")),
        )


@dataclass(slots=True)
class SiteSpec:
    id: str
    name: str
    api_base: str
    base: str = ""
    steps: list[Step] = field(default_factory=list)
    captcha: dict[str, Any] | None = None
    pool: dict[str, Any] = field(default_factory=dict)
    docs: str = ""
    note: str = ""
    requires: tuple[str, ...] = ("email", "password")

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "SiteSpec":
        sid = str(payload.get("id") or "").strip()
        if not sid:
            raise SpecError("spec 缺 id")
        steps = [Step.from_dict(row, index + 1) for index, row in enumerate(payload.get("steps") or [])]
        if not steps:
            raise SpecError(f"{sid} 没有 steps")
        if not any(step.key for step in steps):
            raise SpecError(f"{sid} 没有任何步骤产出 Key（缺 key 字段）")
        return cls(
            id=sid,
            name=str(payload.get("name") or sid),
            api_base=str(payload.get("apiBase") or payload.get("api_base") or ""),
            base=str(payload.get("base") or ""),
            steps=steps,
            captcha=payload.get("captcha"),
            pool=payload.get("pool") or {},
            docs=str(payload.get("docs") or ""),
            note=str(payload.get("note") or ""),
            requires=tuple(payload.get("requires") or ("email", "password")),
        )

    def validate(self) -> list[str]:
        """返回问题列表（空 = 通过）。"""
        issues: list[str] = []
        if not self.api_base.startswith("http"):
            issues.append("apiBase 必须是 http(s) URL")
        if self.captcha:
            kind = str((self.captcha or {}).get("kind") or "")
            if not kind:
                issues.append("captcha 缺 kind")
        names = [step.name for step in self.steps]
        if len(names) != len(set(names)):
            issues.append("步骤名重复")
        return issues

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "apiBase": self.api_base,
            "base": self.base,
            "requires": list(self.requires),
            "captcha": self.captcha,
            "steps": [
                {
                    "name": s.name,
                    "method": s.method,
                    "url": s.url,
                    "key": s.key,
                    "optional": s.optional,
                }
                for s in self.steps
            ],
            "docs": self.docs,
            "note": self.note,
        }


def load_spec(path: str | Path) -> SiteSpec:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    return SiteSpec.from_dict(payload)


def load_dir(directory: str | Path) -> dict[str, SiteSpec]:
    """加载一个目录下所有 *.json spec。坏文件跳过并记录原因。"""
    out: dict[str, SiteSpec] = {}
    base = Path(directory)
    if not base.exists():
        return out
    for path in sorted(base.glob("*.json")):
        try:
            spec = load_spec(path)
            out[spec.id] = spec
        except (SpecError, ValueError):
            continue
    return out


def dump_spec(spec: SiteSpec, path: str | Path) -> str:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(spec.as_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return str(target)

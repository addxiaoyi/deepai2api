"""把补丁里的 `$lib/stores` token 取值改成这个 fork 的 `localStorage.token`。

上游 Open WebUI 导出 `token` store；这个 fork 没导出，全仓都用 `localStorage.token`
（见 DeepAI.svelte / Evaluations.svelte）。所以补丁要跟着改，否则 vite build 直接失败：

    "token" is not exported by "src/lib/stores/index.ts"
"""

from pathlib import Path

ROOTS = [
    Path("patches/files/src"),
    Path("vendor/open-webui/src"),
]

IMPORT_LINE = "import { token } from '$lib/stores';"
REPLACEMENT = "const token = () => localStorage.token ?? '';"

changed: list[str] = []

for root in ROOTS:
    if not root.exists():
        continue
    for path in root.rglob("*.svelte"):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if IMPORT_LINE not in text:
            continue
        # 只替换 token 的 import；同一行可能还导入别的，先看是否整行只有 token
        lines = text.splitlines(keepends=True)
        out: list[str] = []
        for line in lines:
            stripped = line.strip()
            if stripped == IMPORT_LINE:
                out.append(line.replace(IMPORT_LINE, REPLACEMENT))
                continue
            if "$lib/stores" in line and "token" in line and "import" in line:
                # 混着别的导入：把 token 摘掉，再补一个本地函数
                inner = stripped[len("import {") : stripped.index("}")]
                rest = [part.strip() for part in inner.split(",") if part.strip() and part.strip() != "token"]
                indent = line[: len(line) - len(line.lstrip())]
                if rest:
                    out.append(f"{indent}import {{ {', '.join(rest)} }} from '$lib/stores';\n")
                out.append(f"{indent}{REPLACEMENT}\n")
                continue
            out.append(line)
        new_text = "".join(out)
        if new_text != text:
            path.write_text(new_text, encoding="utf-8")
            changed.append(str(path))

print(f"改写 {len(changed)} 个文件：")
for row in changed:
    print("  ·", row)
if not changed:
    print("  （没有需要改的）")

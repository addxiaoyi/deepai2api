"""从 source map 恢复的原始 DeepAI.svelte 出发，用**内容锚点**拆分 Poe / MoonAI。

上一版按行号切片把文件切坏了（差 12 行，`</script>` 和页头一起被吃掉）。
这次改用内容锚点，不依赖任何行号。

锚点（都是唯一的）：
  Poe script   从 `// ---- poe pool` 到 `</script>` 之前
  Poe template 从 `<!-- poe pool -->` 到 `<!-- api keys -->` 之前
  MoonAI       从 `<!-- MoonAI 号池` 到其容器结束
"""

from __future__ import annotations

import shutil
from pathlib import Path

SRC = Path(r"M:\quadcode\recovered-DeepAI.svelte")
VENDOR = Path("vendor/open-webui/src/lib/components/admin/Settings/DeepAI.svelte")
PATCHED = Path("patches/files/src/lib/components/admin/Settings/DeepAI.svelte")
PANEL = VENDOR.parent / "PoePanel.svelte"

text = SRC.read_text(encoding="utf-8")
assert text.count("</script>") == 1, "script 标签不唯一"

# ---------------------------------------------------------------- 切 Poe script
poe_head = "\t// ------------------------------------------------------------- poe pool"
i_poe_script = text.index(poe_head)
i_script_end = text.index("</script>")
poe_script = text[i_poe_script:i_script_end].rstrip() + "\n"
print(f"Poe script: {len(poe_script.splitlines())} 行")

# ---------------------------------------------------------------- 切 Poe template
poe_tpl_head = "\t<!-- poe pool -->"
poe_tpl_tail = "\t<!-- api keys -->"
i_tpl = text.index(poe_tpl_head)
i_tpl_end = text.index(poe_tpl_tail)
poe_template = text[i_tpl:i_tpl_end].rstrip() + "\n"
print(f"Poe template: {len(poe_template.splitlines())} 行")

# ---------------------------------------------------------------- 切 MoonAI
moon_head = "\t<!-- MoonAI 号池"
i_moon = text.index(moon_head)
# 容器是一个 <div ...> ... </div>，从锚点往后找第一个只有一层缩进的 </div>
rest = text[i_moon:]
close = "\n\t</div>\n"
i_close = rest.index(close) + len("\n\t</div>")
moonai = rest[:i_close]
print(f"MoonAI: {len(moonai.splitlines())} 行")

# ---------------------------------------------------------------- 组装 PoePanel
panel = f'''<script lang="ts">
	import {{ onMount, onDestroy, getContext }} from 'svelte';
	import {{ toast }} from 'svelte-sonner';
	import {{
		getPoeAccounts,
		deletePoeAccount,
		setPoeAccountStatus,
		getPoeRegister,
		startPoeRegister,
		stopPoeRegister,
		downloadPoeLog
	}} from '$lib/apis/deepai';

	// 从 DeepAI.svelte 抽出来的独立面板。
	//
	// 为什么抽：Poe 是**另一条线**，池子、注册流程、凭据类型（p-b cookie）全都不一样。
	// 放在 DeepAI Code 页里会让人以为它们是一回事，而且一屏塞十几张卡片根本找不到。
	const i18n = getContext('i18n');
	const token = () => localStorage.token ?? '';
	let busy = '';

	const formatDuration = (seconds: number | null | undefined) => {{
		if (seconds === null || seconds === undefined) return '—';
		const total = Math.max(0, Math.round(seconds));
		const minutes = Math.floor(total / 60);
		const rest = total % 60;
		return minutes > 0 ? `${{minutes}} 分 ${{rest}} 秒` : `${{rest}} 秒`;
	}};

{poe_script}</script>

<div class="flex flex-1 min-h-0 flex-col gap-5 overflow-y-auto scrollbar-hover pr-1.5 text-sm">
{poe_template}</div>
'''

PANEL.write_text(panel, encoding="utf-8")
shutil.copy2(PANEL, PATCHED.parent / "PoePanel.svelte")
print("生成 PoePanel.svelte:", len(panel.splitlines()), "行")

# ---------------------------------------------------------------- 从 DeepAI 删除
out = text
for chunk, label in ((poe_script, "Poe script"), (poe_template, "Poe template"), (moonai, "MoonAI")):
    assert chunk in out, f"{label} 未命中"
    out = out.replace(chunk, "", 1)
    print("已删除", label)

# 清掉只服务于 Poe 的 import
for name in [
    "\t\tgetPoeAccounts,\r\n",
    "\t\tdeletePoeAccount,\r\n",
    "\t\tsetPoeAccountStatus,\r\n",
    "\t\tgetPoeRegister,\r\n",
    "\t\tstartPoeRegister,\r\n",
    "\t\tstopPoeRegister,\r\n",
    "\t\tdownloadPoeLog\r\n",
    "\t\tgetPoeAccounts,\n",
    "\t\tdeletePoeAccount,\n",
    "\t\tsetPoeAccountStatus,\n",
    "\t\tgetPoeRegister,\n",
    "\t\tstartPoeRegister,\n",
    "\t\tstopPoeRegister,\n",
    "\t\tdownloadPoeLog\n",
]:
    out = out.replace(name, "")

# onMount / onDestroy 里的 poe 调用
for stub in ["\t\tloadPoe();\r\n", "\t\tloadPoe();\n", "\t\tstopPoePoller();\r\n", "\t\tstopPoePoller();\n"]:
    out = out.replace(stub, "")

# 未使用 import
for line in [
    "\timport MoonAI from '$lib/components/admin/Settings/MoonAI.svelte';\r\n",
    "\timport Pools from '$lib/components/admin/Settings/Pools.svelte';\r\n",
    "\timport LinePools from '$lib/components/admin/Settings/LinePools.svelte';\r\n",
    "\timport MoonAI from '$lib/components/admin/Settings/MoonAI.svelte';\n",
    "\timport Pools from '$lib/components/admin/Settings/Pools.svelte';\n",
    "\timport LinePools from '$lib/components/admin/Settings/LinePools.svelte';\n",
]:
    out = out.replace(line, "")

VENDOR.write_text(out, encoding="utf-8")
shutil.copy2(VENDOR, PATCHED)
print("DeepAI.svelte:", len(out.splitlines()), "行（原", len(text.splitlines()), "行）")

# MoonAI 单独存起来，给页签用
MOON = VENDOR.parent / "MoonAIPanel.svelte"
MOON.write_text(
    '<script lang="ts">\n\t// MoonAI 是独立的一条线（tools/moonai-reg + /p/moonai/v1）。\n'
    "\t// 它原本挂在 DeepAI Code 页底部，现在单独一个设置页签，语义上不再混在一起。\n"
    "\timport MoonAI from '$lib/components/admin/Settings/MoonAI.svelte';\n</script>\n\n"
    '<div class="flex flex-1 min-h-0 flex-col overflow-y-auto pr-1">\n\t<MoonAI />\n</div>\n',
    encoding="utf-8",
)
shutil.copy2(MOON, PATCHED.parent / "MoonAIPanel.svelte")
print("生成 MoonAIPanel.svelte")
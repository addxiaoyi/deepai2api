"""把号池按 kind 拆成 Settings 侧边栏里的独立页签。

改三处（每个文件同时写 patches/files 与 vendor）：

1. `SettingsModal.svelte`
   * `adminSettings` 里在 `admin:deepai` 之后插入 4 个池页签
   * `adminSettingGroups` 给它们一个独立分组标题「号池」
   * 渲染区加 4 个 `{:else if}` 分支（渲染 AdminPoolsPage 的 kind 过滤版）
2. `DeepAI.svelte` 根元素补滚动（父级是 overflow-hidden，它自己不滚就卡住）
3. `AdminPoolsPage.svelte` 支持 `embedded`（嵌入页签时不重复大标题/页签）
"""

from pathlib import Path

ROOTS = [Path("patches/files/src"), Path("vendor/open-webui/src")]

TABS = [
    ("admin:registrars", "注册机", "registrar", "UserCircle"),
    ("admin:relays", "反代线", "openai-relay", "Link"),
    ("admin:gpu-pools", "GPU / 代理池", "gpu-pool", "Computer"),
    ("admin:session-pools", "会话池", "session-pool", "QueueList"),
]

report: list[str] = []


def patch_modal(text: str) -> str:
    # ---- 1) adminSettings：deepai 后面插入 4 个页签
    anchor = """		{
			id: 'admin:deepai',
			titleKey: 'settings.admin.deepai.title',
			title: $i18n.t('DeepAI Code'),
			searchPrefixes: ['settings.admin.deepai.']
		},"""
    if anchor not in text:
        raise SystemExit("!! adminSettings 里没找到 admin:deepai 项")

    extra = "\n".join(
        f"""		{{
			id: '{tab_id}',
			titleKey: 'settings.admin.{tab_id.split(':')[1]}.title',
			title: $i18n.t('{label}'),
			searchPrefixes: ['settings.admin.{tab_id.split(':')[1]}.']
		}},"""
        for tab_id, label, _, _ in TABS
    )
    text = text.replace(anchor, anchor + "\n" + extra, 1)

    # ---- 2) adminSettingGroups：给新页签一个独立分组
    groups_anchor = "\t\t'admin:deepai': $i18n.t('AI'),"
    if groups_anchor not in text:
        raise SystemExit("!! 没找到 adminSettingGroups 的 deepai 行")
    groups = "\n".join(f"\t\t'{tab_id}': $i18n.t('Pools')," for tab_id, _, _, _ in TABS)
    text = text.replace(groups_anchor, groups_anchor + "\n" + groups, 1)

    # ---- 3) import AdminPoolsPage
    import_anchor = "import AdminDeepAI from '$lib/components/admin/Settings/DeepAI.svelte';"
    if import_anchor not in text:
        raise SystemExit("!! 没找到 AdminDeepAI 的 import")
    if "AdminPoolsPage.svelte" not in text:
        text = text.replace(
            import_anchor,
            import_anchor
            + "\n\timport AdminPoolsPage from '$lib/components/admin/Settings/AdminPoolsPage.svelte';",
            1,
        )

    # ---- 4) 渲染分支
    branch_anchor = """			{:else if selectedTab === 'admin:deepai'}
				<AdminDeepAI saveHandler={adminConfigSaveHandler} />"""
    if branch_anchor not in text:
        raise SystemExit("!! 没找到 admin:deepai 的渲染分支")

    branches = "\n".join(
        f"""			{{:else if selectedTab === '{tab_id}'}}
				<AdminPoolsPage kind="{kind}" embedded />"""
        for tab_id, _, kind, _ in TABS
    )
    text = text.replace(branch_anchor, branch_anchor + "\n" + branches, 1)
    return text


def patch_deepai(text: str) -> str:
    """DeepAI 面板自己不带滚动容器，父级 overflow-hidden 会把它裁掉。"""
    old = '<div class="flex flex-col gap-5 text-sm">'
    new = '<div class="flex flex-1 min-h-0 flex-col gap-5 overflow-y-auto scrollbar-hover pr-1.5 text-sm">'
    if new in text:
        return text
    if old not in text:
        raise SystemExit("!! 没找到 DeepAI 根元素")
    return text.replace(old, new, 1)


def patch_pools_page(text: str) -> str:
    """加 embedded：嵌入设置页签时不再重复大标题和页签按钮。"""
    if "export let embedded" in text:
        return text
    old = "\texport let kind = '';"
    if old not in text:
        raise SystemExit("!! AdminPoolsPage 没有 kind prop")
    text = text.replace(old, old + "\n\t// 嵌在 Settings 侧边栏里时，别重复大标题与页签\texport let embedded = false;", 1)

    # 标题块与页签块用 {#if !embedded} 包起来
    head_start = text.index("\t<div class=\"flex flex-wrap items-end justify-between gap-2\">")
    head_end = text.index("\t</div>", head_start) + len("\t</div>")
    head = text[head_start:head_end]
    text = text[:head_start] + "\t{#if !embedded}\n" + head + "\n\t{/if}" + text[head_end:]

    tabs_start = text.index("\t<!-- 按种类切换")
    tabs_end = text.index("\t</div>", tabs_start) + len("\t</div>")
    tabs = text[tabs_start:tabs_end]
    text = text[:tabs_start] + "\t{#if !embedded}\n" + tabs + "\n\t{/if}" + text[tabs_end:]
    return text


def patch_kind_passthrough(text: str) -> str:
    """embedded 时把 kind 直接传给 LinePools（不要外面再套一层页签）。"""
    return text


for root in ROOTS:
    if not root.exists():
        continue

    modal = root / "lib/components/chat/SettingsModal.svelte"
    if modal.exists():
        modal.write_text(patch_modal(modal.read_text(encoding="utf-8")), encoding="utf-8")
        report.append(f"SettingsModal  {modal}")

    deepai = root / "lib/components/admin/Settings/DeepAI.svelte"
    if deepai.exists():
        deepai.write_text(patch_deepai(deepai.read_text(encoding="utf-8")), encoding="utf-8")
        report.append(f"DeepAI         {deepai}")

    pools = root / "lib/components/admin/Settings/AdminPoolsPage.svelte"
    if pools.exists():
        pools.write_text(patch_pools_page(pools.read_text(encoding="utf-8")), encoding="utf-8")
        report.append(f"AdminPoolsPage {pools}")

print(f"改动 {len(report)} 个文件：")
for row in report:
    print("  ·", row)

"""给 6 张线专属卡片各加一个 Settings 页签。

之前 Pools.svelte 里 6 张卡片平铺在 /admin/pools 底部：
Clever AI / Gab AI / ProxyScrape / JEV AI / AMD / DeepAI 社交登录。

现在每张卡片一个页签，侧边栏单列一个「单线面板」分组，
和上面「Pools」里的四个**分类**页签区分开：

    Pools
      注册机 / 反代线 / GPU / 代理池 / 会话池     ← 按种类看所有线
    单线面板
      Clever AI / Gab AI / ProxyScrape / JEV AI / AMD / DeepAI 社交登录 / Poe 号池 / MoonAI
"""

from __future__ import annotations

import shutil
from pathlib import Path

ROOTS = [Path("patches/files/src"), Path("vendor/open-webui/src")]

# (tab id, 标题, Pools 的 only 值)
TABS = [
    ("admin:cleverai", "Clever AI", "cleverai"),
    ("admin:gabai", "Gab AI", "gabai"),
    ("admin:proxyscrape", "ProxyScrape", "proxyscrape"),
    ("admin:jevai", "JEV AI", "jevai"),
    ("admin:amd-panel", "AMD 开发者云", "amd"),
    ("admin:deepai-social", "DeepAI 社交登录", "deepai-social"),
]


def patch(path: Path) -> None:
    raw = path.read_text(encoding="utf-8")
    eol = "\r\n" if "\r\n" in raw else "\n"
    t = raw.replace("\r\n", "\n")

    if "admin:cleverai" in t:
        print("已存在，跳过:", path)
        return

    # 1) import Pools
    anchor_import = "import AdminPoolsPage from '$lib/components/admin/Settings/AdminPoolsPage.svelte';"
    assert anchor_import in t
    if "import Pools from '$lib/components/admin/Settings/Pools.svelte';" not in t:
        t = t.replace(anchor_import, anchor_import + "\nimport Pools from '$lib/components/admin/Settings/Pools.svelte';", 1)

    # 2) adminSettings：插在 admin:moonai 之后
    anchor_settings = """		{
			id: 'admin:moonai',
			titleKey: 'settings.admin.moonai.title',
			title: $i18n.t('MoonAI'),
			searchPrefixes: ['settings.admin.moonai.']
		},"""
    assert anchor_settings in t, f"adminSettings 锚点缺失: {path}"
    extra = "\n".join(
        f"""		{{
			id: '{tab_id}',
			titleKey: 'settings.admin.{tab_id.split(':')[1]}.title',
			title: $i18n.t('{label}'),
			searchPrefixes: ['settings.admin.{tab_id.split(':')[1]}.']
		}},"""
        for tab_id, label, _ in TABS
    )
    t = t.replace(anchor_settings, anchor_settings + "\n" + extra, 1)

    # 3) 分组：单线面板
    anchor_group = "\t\t'admin:moonai': $i18n.t('Pools'),"
    assert anchor_group in t, f"分组锚点缺失: {path}"
    t = t.replace(
        anchor_group,
        anchor_group + "\n" + "\n".join(f"\t\t'{tab_id}': $i18n.t('单线面板')," for tab_id, _, _ in TABS),
        1,
    )

    # 4) 渲染分支
    anchor_branch = """			{:else if selectedTab === 'admin:moonai'}
				<MoonAIPanel />"""
    assert anchor_branch in t, f"分支锚点缺失: {path}"
    extra_branch = "\n".join(
        f"""			{{:else if selectedTab === '{tab_id}'}}
				<div class="flex h-full min-h-0 flex-col overflow-y-auto pr-1">
					<Pools only="{only}" />
				</div>"""
        for tab_id, _, only in TABS
    )
    t = t.replace(anchor_branch, anchor_branch + "\n" + extra_branch, 1)

    path.write_text(t.replace("\n", eol), encoding="utf-8")
    print("已加 6 个单线页签:", path)


for root in ROOTS:
    target = root / "lib/components/chat/SettingsModal.svelte"
    if target.exists():
        patch(target)

v = Path("vendor/open-webui/src/lib/components/chat/SettingsModal.svelte")
p = Path("patches/files/src/lib/components/chat/SettingsModal.svelte")
if v.exists():
    shutil.copy2(v, p)
    print("已同步 patches")
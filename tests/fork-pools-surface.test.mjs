// Fork 表面检查（第二条）：号池总览 + Clever AI / Gab AI 的接线。
//
// 与 `moonai-fork-surface.test.mjs` 同一思路：不还原 vendor 也能抓住"路由拼错、
// 组件导入了不存在的函数、面板没挂载"这类错误。Svelte 语法本身由
// `scripts/validate-svelte.mjs` 负责（真实编译器）。
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";

const root = process.cwd();
const read = (rel) => readFileSync(join(root, rel), "utf8");

const ROUTER = "patches/files/backend/open_webui/routers/deepai.py";
const API = "patches/files/src/lib/apis/deepai/index.ts";
const PAGE = "patches/files/src/lib/components/admin/Settings/DeepAI.svelte";
const POOLS = "patches/files/src/lib/components/admin/Settings/Pools.svelte";

const routesOf = (source) =>
  [...source.matchAll(/@router\.(get|post|delete)\("([^"]+)"/g)].map((m) => `${m[1].toUpperCase()} ${m[2]}`);

const exportsOf = (source) => new Set([...source.matchAll(/export const (\w+)/g)].map((m) => m[1]));

test("router: 总览 + Clever AI + Gab AI 的透传路由都在", () => {
  const routes = routesOf(read(ROUTER));
  for (const expected of [
    "GET /pools",
    "GET /cleverai/status",
    "POST /cleverai/register",
    "POST /cleverai/register/stop",
    "GET /cleverai/pool",
    "POST /cleverai/pool/import",
    "POST /cleverai/pool/export",
    "DELETE /cleverai/pool/{account_id}",
    "GET /cleverai/keys",
    "POST /cleverai/appcheck",
    "GET /cleverai/connect",
    "GET /gabai/status",
    "POST /gabai/register",
    "POST /gabai/register/stop",
    "GET /gabai/pool",
    "POST /gabai/pool/import",
    "POST /gabai/pool/{account_id}/mint",
    "POST /gabai/pool/export",
    "DELETE /gabai/pool/{account_id}",
    "GET /gabai/connect",
    "GET /proxyscrape/status",
    "POST /proxyscrape/register",
    "POST /proxyscrape/register/stop",
    "GET /proxyscrape/pool",
    "GET /proxyscrape/proxies",
    "POST /proxyscrape/pool/export",
    "GET /proxies",
    "POST /proxies/apply",
    "GET /lines",
    "GET /lines/{line}/status",
    "POST /lines/{line}/register",
    "POST /lines/{line}/register/stop",
    "GET /lines/{line}/pool",
    "POST /lines/{line}/pool/import",
    "POST /lines/{line}/pool/export",
    "GET /lines/{line}/keys",
    "POST /lines/{line}/apply",
    "GET /lines/{line}/connect",
    "DELETE /lines/{line}/pool/{account_id}",
    "GET /amd/status",
    "GET /amd/pool",
    "POST /amd/pool/import",
    "GET /amd/courses",
    "POST /amd/study",
    "POST /amd/study/stop",
    "POST /amd/exam",
    "POST /amd/vouchers",
    "POST /amd/exchange",
    "POST /amd/models",
    "POST /amd/consolidate",
    "GET /register/social/status",
    "POST /register/social",
    "POST /register/social/stop",
    "POST /amd/apply",
    "GET /jevai/status",
    "POST /jevai/register",
    "POST /jevai/register/stop",
    "GET /jevai/pool",
    "GET /jevai/keys",
    "POST /jevai/apply",
    "GET /jevai/connect",
    "POST /jevai/checkin",
    "GET /proxies/formats",
    "GET /proxies/export",
    "POST /proxies/check",
    "GET /proxies/shares",
    "POST /proxies/share",
    "DELETE /proxies/shares/{token}",
  ]) {
    assert.ok(routes.includes(expected), `缺少路由 ${expected}`);
  }
  // 既有路由不能被顶掉
  for (const legacy of ["GET /status", "POST /register", "GET /providers", "GET /poe/accounts"]) {
    assert.ok(routes.includes(legacy), `既有路由丢失：${legacy}`);
  }
});

test("router: 表单用 snake_case，转发到网关时转 camelCase", () => {
  const source = read(ROUTER);
  assert.match(source, /class CleveraiRegisterForm\(BaseModel\)/);
  assert.match(source, /class GabaiRegisterForm\(BaseModel\)/);
  for (const field of [
    "browser_stack",
    "mail_provider",
    "mail_domains",
    "appcheck",
    "captcha_key",
    "appcheck_token",
    "create_api_key",
  ]) {
    assert.ok(source.includes(field), `表单字段缺失：${field}`);
  }
  for (const wire of ['"browserStack"', '"mailProvider"', '"appcheckToken"', '"createApiKey"']) {
    assert.ok(source.includes(wire), `请求体缺少 ${wire}`);
  }
});

test("router: /pools 覆盖八条线且字段与 /health 对齐", () => {
  const source = read(ROUTER);
  for (const line of ['"deepai"', '"allmodels"', '"poe"', '"cleverai"', '"gabai"']) {
    assert.ok(source.includes(line), `/pools 少了 ${line}`);
  }
  // /health 的字段名
  for (const field of ["healthy_accounts", "allmodels", "poe", "providers", "cleverai", "gabai"]) {
    assert.ok(source.includes(field), `/pools 没读 health.${field}`);
  }
  // 反代前缀要能直接给下游用
  for (const prefix of ["/v1", "/p/", "/cleverai/v1", "/gab/v1"]) {
    assert.ok(source.includes(prefix), `/pools 缺少前缀 ${prefix}`);
  }
});

test("frontend: API 客户端导出了组件用到的每个函数", () => {
  const exported = exportsOf(read(API));
  const used = new Set(
    [...read(POOLS).matchAll(/import\s*\{([^}]+)\}\s*from\s*'\$lib\/apis\/deepai'/gs)]
      .flatMap((m) => m[1].split(","))
      .map((s) => s.trim())
      .filter(Boolean),
  );
  assert.ok(used.size > 10, "组件应该从 $lib/apis/deepai 引入接口");
  for (const name of used) {
    assert.ok(exported.has(name), `index.ts 没导出 ${name}（组件会 import 失败）`);
  }
  assert.ok(exported.has("getPoolsOverview"), "缺总览接口");
});

test("panel: 号池独立成页，不再挤在 DeepAI 设置里", () => {
  // 新的挂载点：独立的号池中心页面
  const hub = read("patches/files/src/lib/components/admin/Settings/AdminPoolsPage.svelte");
  assert.match(hub, /import Pools from '\$lib\/components\/admin\/Settings\/Pools\.svelte'/);
  assert.match(hub, /import LinePools from '\$lib\/components\/admin\/Settings\/LinePools\.svelte'/);
  assert.equal((hub.match(/<Pools\s*\/>/g) ?? []).length, 1, "Pools 在号池中心只挂一次");
  assert.equal((hub.match(/<LinePools[^>]*\/>/g) ?? []).length, 1, "LinePools 在号池中心只挂一次");

  // DeepAI 设置页里不应再内嵌号池，只保留一个指路卡片
  const page = read(PAGE);
  assert.equal((page.match(/<Pools\s*\/>/g) ?? []).length, 0, "DeepAI 设置页不应再挂 Pools");
  assert.equal((page.match(/<LinePools[^>]*\/>/g) ?? []).length, 0, "DeepAI 设置页不应再挂 LinePools");
  assert.ok(page.includes("#/pools"), "DeepAI 设置页要指向号池中心");

  // MoonAI 已拆到独立页签（Pools → MoonAI），DeepAI 页里不该再有它
  assert.equal((page.match(/<MoonAI\s*\/>/g) ?? []).length, 0, "MoonAI 应已迁出 DeepAI 页");

  // 路由：/admin/pools 与 /admin/pools/[line]
  const overview = join(root, "patches/files/src/routes/(app)/admin/pools/+page.svelte");
  const perLine = join(root, "patches/files/src/routes/(app)/admin/pools/[line]/+page.svelte");
  assert.ok(existsSync(overview), "缺少 /admin/pools 页面");
  assert.ok(existsSync(perLine), "缺少 /admin/pools/[line] 页面");
  assert.ok(readFileSync(perLine, "utf8").includes("segment()"), "每条线/每个种类要从 URL 解析出来");
});

test("panel: 两条线都有启动/停止/导入/导出入口", () => {
  const card = read(POOLS);
  for (const fn of [
    "startCleveraiRegister",
    "stopCleveraiRegister",
    "importCleveraiAccount",
    "downloadCleveraiPool",
    "refreshCleveraiAppCheck",
    "startGabaiRegister",
    "stopGabaiRegister",
    "importGabaiAccount",
    "mintGabaiKey",
    "downloadGabaiPool",
    "startProxyscrapeRegister",
    "stopProxyscrapeRegister",
    "applySharedProxies",
    "downloadProxyscrapeProxies",
  ]) {
    assert.ok(card.includes(`${fn}(`), `面板缺少 ${fn} 调用`);
  }
  // 轮询要能停：onDestroy 必须清 timer
  assert.ok(card.includes("onDestroy"), "组件没有清理定时器");
  assert.match(card, /clearInterval/);
});

test("panel: 六条线各有独立页面（LinePools）", () => {
  const file = join(root, "patches/files/src/lib/components/admin/Settings/LinePools.svelte");
  assert.ok(existsSync(file), "缺少 LinePools.svelte");
  const card = readFileSync(file, "utf8");

  for (const fn of [
    "getLinesOverview",
    "getLineStatus",
    "startLineRegister",
    "stopLineRegister",
    "getLinePool",
    "getLineKeys",
    "applyLine",
    "getLineConnect",
    "downloadLineKeys",
    "deleteLineAccount"
  ]) {
    assert.ok(card.includes(fn), `LinePools 缺少 ${fn}`);
  }
  // 左栏 = 号池列表，等于侧边栏入口
  assert.ok(card.includes("group.rows as row"), "缺分组列表渲染");
  assert.match(card, /select\(row\.id\)/);
  // 轮询要能停
  assert.match(card, /clearInterval/);
  assert.ok(card.includes("onDestroy"), "组件没有清理定时器");

  // 每条线有独立地址（#/pools/<id>），可收藏/分享
  assert.ok(card.includes("syncHash"), "缺 hash 同步：每条线要能独立寻址");
  assert.ok(card.includes("#/pools"), "缺独立地址前缀 #/pools");
  assert.ok(card.includes("hashLine"), "缺 hash 恢复：刷新后要回到同一条线");

  // 非反代线（注册机 / GPU 池 / 会话池）不能显示"注册+Key"表单
  assert.ok(card.includes("kindLabel"), "缺 kind 标签");
  for (const kind of ["registrar", "gpu-pool", "session-pool"]) {
    assert.ok(card.includes(`'${kind}'`), `LinePools 缺少 ${kind} 分支`);
  }

  // 独立页面里挂它（不是 DeepAI 设置页）
  const hub = read("patches/files/src/lib/components/admin/Settings/AdminPoolsPage.svelte");
  assert.match(hub, /<LinePools initial=\{line\} \{kind\} \/>/, "号池中心要以 initial + kind 传入");
});

// ------------------------------------------------ 分组侧边栏 + 滚动

test("panel: 号池按种类分组，左栏自己滚动", () => {
  const card = readFileSync(join(root, "patches/files/src/lib/components/admin/Settings/LinePools.svelte"), "utf8");
  // 分组渲染
  assert.ok(card.includes("KIND_ORDER"), "缺种类顺序");
  assert.ok(card.includes("KIND_LABEL"), "缺种类中文名");
  assert.match(card, /groups as group/, "左栏要按 group 渲染");
  assert.ok(card.includes("data-group={group.id}"), "每个分组要有可断言的标记");
  assert.ok(card.includes("data-testid=\"pool-group-rail\""), "缺左栏测试标记");
  // 左栏可滚动 + 栅格允许收缩（否则父容器滚不动）
  assert.match(card, /max-h-\[60vh\][^"]*overflow-y-auto/, "左栏没有滚动容器");
  assert.ok(card.includes("min-h-0"), "grid 容器缺 min-h-0，子元素会撑破父级");
});

test("panel: 号池中心有种类页签，且根容器可滚动", () => {
  const hub = readFileSync(join(root, "patches/files/src/lib/components/admin/Settings/AdminPoolsPage.svelte"), "utf8");
  assert.ok(hub.includes("KIND_TABS"), "缺种类页签");
  assert.ok(hub.includes("data-testid=\"pool-kind-tabs\""), "缺页签标记");
  assert.ok(hub.includes("#/pools/${tab.id}"), "页签要能深链到某个种类");
  assert.match(hub, /overflow-y-auto/, "号池中心根容器必须自己能滚");
  assert.ok(hub.includes("<LinePools initial={line} {kind} />"), "要把 kind 传给 LinePools");
});

test("panel: /admin/pools/<kind> 直接打开某个种类", () => {
  const page = readFileSync(join(root, "patches/files/src/routes/(app)/admin/pools/[line]/+page.svelte"), "utf8");
  assert.ok(page.includes("KINDS"), "缺种类白名单");
  assert.ok(page.includes("isKind"), "要区分线 id 与种类");
  assert.ok(page.includes("<AdminPoolsPage {line} {kind} />"), "要把 kind 传下去");
});

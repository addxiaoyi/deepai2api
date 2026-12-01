// 每条线的「名字 / 使用方法 / 注意事项 / 注册机↔号池联动」元数据。
//
// 为什么单开一个文件：这些是**给人看的**说明，和运行逻辑无关。
// 放在 server.mjs 里会把 4000 行的路由文件再撑大，改文案还要碰路由代码。
//
// 结构：
//   displayName  带中文的名字（面板、日志、导出都用它）
//   tagline      一句话定位
//   registrar    注册机：类型、入口、命令、对应 keyreg target
//   usage[]      上手步骤（照抄能跑）
//   notes[]      坑与限制（都是实测踩出来的）
//   pool         号池 schema / 管理面
//   relay        反代前缀（没有就空）
//   docs         详细文档

export const LINE_DOCS = {
  agnes: {
    displayName: 'Agnes AI',
    tagline: '邮箱验证码即注册，注册完直接出 Key',
    registrar: {
      type: 'protocol',
      label: '协议注册机（tools/agnes-reg）',
      command: 'cd tools/agnes-reg && python -m agnes_reg register --count 3',
      target: 'agnes',
    },
    usage: [
      '在「注册机」或本页点「开始注册」，填数量与并发',
      '需要邮箱通道（mailhub）：IMAP / DuckMail / Outlook 任一',
      '注册完自动入池，回本页能看到账号与 Key',
      '用网关 Key 调 /agnes/v1/chat/completions',
    ],
    notes: [
      '发码接口要腾讯云验证码 ticket+randstr，纯协议不带票会 400',
      '同域名注册有频率限制（too many registration from this domain），worker 会自动换域名',
      '不需要手机号、不需要绑卡',
    ],
    pool: { schema: 'dcg.pool/agnes@1', adminPath: '/api/admin/agnes' },
    relay: '/agnes/v1/',
    docs: 'docs/AGNES-POOL.md',
  },

  kilo: {
    displayName: 'Kilo Code',
    tagline: '免费模型匿名可用，不需要注册也不需要 Key',
    registrar: {
      type: 'none',
      label: '无需注册（匿名线）',
      command: '',
      target: '',
    },
    usage: [
      '直接用：模型名带 :free 后缀即可，例如 kilo-auto/free',
      '基址 https://ai-gateway.kilo.ai/api/v1（或本网关 /kilo/v1/）',
      '不需要任何 Key，网关会按 IP 转发',
    ],
    notes: [
      '免费额度按 IP 计：约 200 请求/小时',
      'kilo-auto/free 会自动路由到别家的免费模型，模型名不固定',
      '这条线没有"注册机"，号池是空的也正常',
    ],
    pool: { schema: 'dcg.pool/kilo@1', adminPath: '/api/admin/kilo' },
    relay: '/kilo/v1/',
    docs: 'docs/KILO-POOL.md',
  },

  oneai: {
    displayName: 'One AI API Key',
    tagline: '$10 赠额 + 每日 100 次 + 47 个免费模型',
    registrar: {
      type: 'browser',
      label: '浏览器注册机（keyreg target=oneai）',
      command: 'python -m keyreg signup --target oneai --mail "<imap 配置>" --headful',
      target: 'oneai',
    },
    usage: [
      '注册页 https://oneaiapikey.com/console/sign-up（字段 email/code/username/password）',
      '过 Turnstile → 收邮箱验证码 → 落地 /console',
      '建 Key 只能走控制台 UI：/console/keys 点「Create key」',
      '拿到 sk-… 后用 /oneai/v1/ 反代',
    ],
    notes: [
      '网关只代理模型路径：/v1/keys 是 404，建 Key 必须走控制台',
      '一次性邮箱大概率被拒，需要自有域 catch-all',
      '免费额度：注册送 $10 + 每日 100 次请求',
    ],
    pool: { schema: 'dcg.pool/oneai@1', adminPath: '/api/admin/oneai' },
    relay: '/oneai/v1/',
    docs: 'docs/ONEAI-POOL.md',
  },

  quadcode: {
    displayName: 'Quadcode AI',
    tagline: '桌面应用型：注册要 Turnstile，登录走协议，反代进本地口',
    registrar: {
      type: 'browser',
      label: '浏览器注册机（keyreg target=quadcode）',
      command: 'python -m keyreg signup --target quadcode --promo <码> --mail "<imap>" --headful',
      target: 'quadcode',
    },
    usage: [
      '注册：首页点 Start for free → 填名/姓/邮箱/密码（可带促销码）→ Turnstile',
      '登录走协议：POST https://api.neteragen.ai/engine/v1/login {login, password} → bearer',
      '已登录的桌面应用会开本地口 127.0.0.1:47823（ping / instances / sse / ws）',
      '模型能力在应用进程里，反代目标是本地口而不是云网关',
    ],
    notes: [
      'api.neteragen.ai 只提供 /engine/v1/health 与更新下载，不是模型网关',
      '注册按钮在 Turnstile 通过前是 disabled，纯协议注册走不通',
      '促销码在注册时或 /profile/plans 兑换，不要硬编码',
    ],
    pool: { schema: 'dcg.pool/quadcode@1', adminPath: '/api/admin/quadcode' },
    relay: '/quadcode/v1/',
    docs: 'docs/QUADCODE-POOL.md',
  },

  cerebras: {
    displayName: 'Cerebras',
    tagline: 'Better Auth 注册，免费档 RPM 较大',
    registrar: {
      type: 'protocol',
      label: '协议注册机（tools/cerebras-reg）',
      command: 'cd tools/cerebras-reg && python -m cerebras_reg register --count 2',
      target: 'cerebras',
    },
    usage: [
      '协议注册：POST /api/auth/sign-up/email（Better Auth）',
      '注册成功拿会话 token，再尝试建 Key',
      '用 /cerebras/v1/ 反代',
    ],
    notes: [
      '建 Key 路径上游未公开，spec 里标 optional：拿不到 Key 只留账号',
      '同一邮箱重复注册会 409',
    ],
    pool: { schema: 'dcg.pool/cerebras@1', adminPath: '/api/admin/cerebras' },
    relay: '/cerebras/v1/',
    docs: 'docs/CEREBRAS-POOL.md',
  },

  'opencode-zen': {
    displayName: 'OpenCode Zen',
    tagline: 'OpenCode 官方网关，Key 型',
    registrar: {
      type: 'protocol',
      label: '协议注册机（tools/opencode-zen-reg）',
      command: 'cd tools/opencode-zen-reg && python -m opencode_zen_reg register',
      target: 'opencode-zen',
    },
    usage: ['注册拿 Key', '用 /opencode-zen/v1/ 反代'],
    notes: ['需要有邀请或公开注册窗口，取决于上游当时策略'],
    pool: { schema: 'dcg.pool/opencode-zen@1', adminPath: '/api/admin/opencode-zen' },
    relay: '/opencode-zen/v1/',
    docs: 'docs/OPENCODE-ZEN-POOL.md',
  },

  requesty: {
    displayName: 'Requesty',
    tagline: '多provider 路由，Key 型',
    registrar: {
      type: 'protocol',
      label: '协议注册机（tools/requesty-reg）',
      command: 'cd tools/requesty-reg && python -m requesty_reg register',
      target: 'requesty',
    },
    usage: ['注册拿 Key', '用 /requesty/v1/ 反代'],
    notes: ['免费额度按账号计，超了要在上游控制台看用量'],
    pool: { schema: 'dcg.pool/requesty@1', adminPath: '/api/admin/requesty' },
    relay: '/requesty/v1/',
    docs: 'docs/REQUESTY-POOL.md',
  },

  unorouter: {
    displayName: 'UnoRouter',
    tagline: '聚合路由，同时提供 Anthropic 兼容面',
    registrar: {
      type: 'protocol',
      label: '协议注册机（tools/unorouter-reg）',
      command: 'cd tools/unorouter-reg && python -m unorouter_reg register',
      target: 'unorouter',
    },
    usage: ['注册拿 Key', 'OpenAI 面 /unorouter/v1/，Anthropic 面 /unorouter/v1/messages'],
    notes: ['anthropic=true：/v1/messages 走 Anthropic 协议，不是 OpenAI 格式'],
    pool: { schema: 'dcg.pool/unorouter@1', adminPath: '/api/admin/unorouter' },
    relay: '/unorouter/v1/',
    docs: 'docs/UNOROUTER-POOL.md',
  },

  giteeai: {
    displayName: 'Gitee AI',
    tagline: '国内直连，不需要"注册"这一步',
    registrar: {
      type: 'external',
      label: '无自动注册：用已有 Gitee 账号的 token',
      command: '',
      target: '',
    },
    usage: [
      '在 Gitee 控制台拿个人令牌',
      '把 token 导入号池（pool/import）',
      '用 /giteeai/v1/ 反代',
    ],
    notes: [
      '没有注册机：Gitee 注册要实名手机号，自动化性价比低',
      'token 前缀不是 sk-，别按 sk- 校验',
    ],
    pool: { schema: 'dcg.pool/giteeai@1', adminPath: '/api/admin/giteeai' },
    relay: '/giteeai/v1/',
    docs: 'docs/GITEEAI-POOL.md',
  },

  pollinations: {
    displayName: 'Pollinations',
    tagline: '匿名线：不需要 Key，按 IP 限速',
    registrar: {
      type: 'none',
      label: '无需注册（匿名线）',
      command: '',
      target: '',
    },
    usage: ['直接调 /pollinations/v1/models', '不需要任何 Key'],
    notes: [
      '限速 10 RPM / 500 RPD（按 IP）',
      'anonymous=true：网关不会给这条线发 Key',
    ],
    pool: { schema: 'dcg.pool/pollinations@1', adminPath: '/api/admin/pollinations' },
    relay: '/pollinations/v1/',
    docs: 'docs/POLLINATIONS-POOL.md',
  },

  cleverai: {
    displayName: 'Clever AI',
    tagline: 'Firebase 鉴权 + App Check，注册要浏览器',
    registrar: {
      type: 'browser',
      label: '浏览器注册机（tools/cleverai-reg）',
      command: 'cd tools/cleverai-reg && python -m cleverai_reg register --count 2',
      target: 'cleverai',
    },
    usage: [
      '进 https://cleverai.app/login（Firebase key 在这里）',
      '注册后拿 idToken，App Check 需要真实浏览器环境',
      '用 /cleverai/v1/ 反代',
    ],
    notes: [
      '版本头是软坑：不带 Version/X-Version 时上游回 HTTP 200，但正文是 "please update" 的假回答',
      'App Check 会过期，面板上有「续期」按钮',
    ],
    pool: { schema: 'dcg.pool/cleverai@1', adminPath: '/api/admin/cleverai' },
    relay: '/cleverai/v1/',
    docs: 'docs/CLEVERAI-POOL.md',
  },

  gabai: {
    displayName: 'Gab AI',
    tagline: '会话亲和：多轮工具调用要粘同一个账号',
    registrar: {
      type: 'browser',
      label: '浏览器注册机（tools/gabai-reg）',
      command: 'cd tools/gabai-reg && python -m gabai_reg register --count 2',
      target: 'gabai',
    },
    usage: ['浏览器注册', '用 /gabai/v1/ 反代'],
    notes: [
      'X-Session-Affinity / x-gab-session-id 可粘住同一账号（多轮工具调用必须）',
      '不粘会话时多轮工具调用会串账号',
    ],
    pool: { schema: 'dcg.pool/gabai@1', adminPath: '/api/admin/gabai' },
    relay: '/gabai/v1/',
    docs: 'docs/GABAI-POOL.md',
  },

  jevai: {
    displayName: 'JEV AI',
    tagline: '注册 + 每日签到赚额度',
    registrar: {
      type: 'browser',
      label: '浏览器注册机（tools/jevai-reg）',
      command: 'cd tools/jevai-reg && python -m jevai_reg register --count 2',
      target: 'jevai',
    },
    usage: ['浏览器注册', '面板上点「签到」领额度', '用 /jevai/v1/ 反代'],
    notes: [
      'POST /api/user/get-credit-status 是 POST（不是 GET），写成 GET 会 405',
      '签到有每日上限，多账号按顺序跑',
    ],
    pool: { schema: 'dcg.pool/jevai@1', adminPath: '/api/admin/jevai' },
    relay: '/jevai/v1/',
    docs: 'docs/JEVAI-POOL.md',
  },

  allmodels: {
    displayName: 'AllModels MCP',
    tagline: 'MCP 聚合线，靠 cookies 复用登录态',
    registrar: {
      type: 'browser',
      label: '浏览器注册机（tools/allmodels-reg）',
      command: 'cd tools/allmodels-reg && python -m allmodels_reg register --count 2',
      target: 'allmodels',
    },
    usage: ['浏览器注册', '用 /allmodels/v1/ 反代'],
    notes: [
      'cookies[] 让「登录态复用」不需要重新过 Turnstile',
      '池里保留 cookies 字段，删了就要重登',
    ],
    pool: { schema: 'dcg.pool/allmodels@1', adminPath: '/api/admin/allmodels' },
    relay: '/allmodels/v1/',
    docs: 'docs/ALLMODELS-POOL.md',
  },

  poe: {
    displayName: 'Poe',
    tagline: 'p-b cookie 池；没有短信供应商时只能到 email_verified',
    registrar: {
      type: 'browser',
      label: '浏览器注册机（Poe 面板）',
      command: '面板「开始注册」，或 POST /api/admin/poe/register',
      target: 'poe',
    },
    usage: [
      '邮箱验证码 → Verify',
      '有短信供应商时继续绑手机；没有就停在 email_verified',
      '用 p-b cookie 走 /poe/v1/ 反代',
    ],
    notes: [
      'Poe 只给「最近验证过手机号」的会话建号，没有短信供应商就到不了可用状态',
      '凭据是 p-b cookie，和 DeepAI 的 api_key 池完全隔离',
    ],
    pool: { schema: 'dcg.pool/poe@1', adminPath: '/api/admin/poe' },
    relay: '/poe/v1/',
    docs: 'docs/POE-POOL.md',
  },

  proxyscrape: {
    displayName: 'ProxyScrape 代理池',
    tagline: '出口代理：自动给其它注册机配代理',
    registrar: {
      type: 'protocol',
      label: '协议抓取（无需注册）',
      command: 'POST /api/admin/proxyscrape/register',
      target: 'proxyscrape',
    },
    usage: [
      '抓代理 → 检测可用性 → 存池',
      '其它注册机可以从这里取代理（代理池联动）',
      '外部设备用 GET /proxy/<token> 拉订阅（不需要管理口令）',
    ],
    notes: [
      'proxy_key 是去重键，必须带',
      '免费代理存活率低，用前先检测',
    ],
    pool: { schema: 'dcg.pool/proxyscrape@1', adminPath: '/api/admin/proxyscrape' },
    relay: '',
    docs: 'docs/PROXYSCRAPE-POOL.md',
  },

  deepai: {
    displayName: 'DeepAI Code',
    tagline: '桌面端 loopback + PKCE；邮箱注册是死路',
    registrar: {
      type: 'browser',
      label: '浏览器注册机（Google 社交登录路线）',
      command: 'POST /api/admin/register/social',
      target: 'deepai',
    },
    usage: [
      '用 Google/Apple 社交登录（不是邮箱注册）',
      'loopback + PKCE 拿 code → 换 api_key',
      '用 /v1/ 反代（这条线是主网关）',
    ],
    notes: [
      '不是 token 拿不到，是账号被标记成「必须社交登录」，邮箱注册机在这条线上是死路',
      'Google 那一侧需要真实浏览器（指纹/风控），换 Key 不需要，可重试',
    ],
    pool: { schema: '（state 内）', adminPath: '/api/admin' },
    relay: '/v1/',
    docs: 'docs/DEEPAI-GOOGLE.md',
  },

  amd: {
    displayName: 'AMD 开发者云',
    tagline: 'GPU 实例 + 自动刷课换 Devpoints',
    registrar: {
      type: 'protocol',
      label: '协议注册机（tools/amd-reg）',
      command: 'POST /api/admin/amd/study 或 python -m amd_reg run',
      target: 'amd',
    },
    usage: [
      '导入账号（cookie 形式）',
      '跑「刷课」拿 Devpoints',
      '用 Devpoints 换 GPU 小时',
    ],
    notes: [
      '接口字段是 PascalCase，StudyTime 是「本次增量」不是总时长',
      '交卷前会校验每题都有答案，自动答题必须每题都填',
    ],
    pool: { schema: 'dcg.pool/amd@1', adminPath: '/api/admin/amd' },
    relay: '',
    docs: 'docs/AMD-POOL.md',
  },

  quickwork: {
    displayName: 'AWS Quick（会话中继）',
    tagline: '复用已登录会话转发，不产出 API Key',
    registrar: {
      type: 'none',
      label: '没有注册机（会话来自已登录的桌面端）',
      command: '',
      target: '',
    },
    usage: ['从桌面端导出会话', '导入池（要带 outpost）', '按会话转发'],
    notes: [
      '池里必须存 outpost：会话线得知道「往哪发」',
      '没有注册机，账号只能手工导入',
    ],
    pool: { schema: 'dcg.pool/quickwork@1', adminPath: '/api/admin/quickwork' },
    relay: '',
    docs: 'docs/QUICKWORK-REVERSE.md',
  },

  aws: {
    displayName: 'AWS 账号注册机',
    tagline: 'signup 协议 + 浏览器向导，卡在 AWS WAF 与手机验证',
    registrar: {
      type: 'browser',
      label: '浏览器注册机（tools/aws-reg）',
      command: 'cd tools/aws-reg && python -m aws_reg signup --count 1 --headful',
      target: 'aws',
    },
    usage: [
      '打开 https://signin.aws.amazon.com/signup?request_type=register',
      '填邮箱 → 收 OTP → 填密码与姓名',
      '过 AWS WAF「Security check」→ 手机验证',
    ],
    notes: [
      '真正的拦路虎是 AWS WAF（aws-waf-token），不是 hCaptcha',
      '手机验证对同号码频率限制很严，一个号一次',
      'metadata1 设备指纹是浏览器专属，纯协议伪造无效',
    ],
    pool: { schema: 'dcg.registrar/aws@1', adminPath: '/api/admin/registrars/aws' },
    relay: '',
    docs: 'docs/AWS-SIGNUP.md',
  },

  apple: {
    displayName: 'Apple ID / iCloud',
    tagline: 'TOTP 2FA + 服务错误分类',
    registrar: {
      type: 'browser',
      label: '浏览器注册机（tools/apple-reg）',
      command: 'cd tools/apple-reg && python -m apple_reg signup --count 1',
      target: 'apple',
    },
    usage: [
      '注册 Apple ID（要手机号接码）',
      '绑定 TOTP 2FA，池里存 secret',
      '导出时按 email----password----totp 一行一个',
    ],
    notes: [
      'serviceErrors 要分类处理，别一律当密码错',
      '账号行格式 email----password----totp，日志里要整段打码（密码可能含 -）',
    ],
    pool: { schema: 'dcg.registrar/apple@1', adminPath: '/api/admin/registrars/apple' },
    relay: '',
    docs: 'docs/APPLE-POOL.md',
  },
};

/** 取一条线的说明；没有就返回一个安全的空壳，避免前端崩。 */
export function docsOf(id) {
  return (
    LINE_DOCS[id] ?? {
      displayName: id,
      tagline: '',
      registrar: { type: 'unknown', label: '未登记', command: '', target: '' },
      usage: [],
      notes: [],
      pool: {},
      relay: '',
      docs: '',
    }
  );
}

/** 给列表用：把说明拍平成前端好渲染的结构。 */
export function describeLine(id, base = {}) {
  const doc = docsOf(id);
  return {
    ...base,
    displayName: doc.displayName,
    tagline: doc.tagline,
    registrar: doc.registrar,
    usage: doc.usage,
    notes: doc.notes,
    docs: doc.docs,
    pool: doc.pool,
  };
}

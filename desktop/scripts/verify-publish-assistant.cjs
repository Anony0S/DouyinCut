const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vue = require('vue')
const ts = require('typescript')
const { parse, compileScript } = require('vue/compiler-sfc')
const { createPinia, setActivePinia } = require('pinia')

const src = path.resolve(__dirname, '../src')
const cache = new Map()
const calls = []
const router = {
  useRoute: () => vue.reactive({ query: {} }),
  useRouter: () => ({ push: async () => {} }),
  RouterLink: { setup: (_props, { slots }) => () => vue.h('a', slots.default?.()) },
}
const vShow = {
  beforeMount(el, { value }) { el.hidden = !value },
  updated(el, { value }) { el.hidden = !value },
}

function load(file) {
  file = path.resolve(src, file)
  if (cache.has(file)) return cache.get(file).exports
  let source = fs.readFileSync(file, 'utf8')
  if (file.endsWith('.vue')) {
    source = compileScript(parse(source).descriptor, { id: file, inlineTemplate: true }).content
  }
  source = source.replace("import.meta.env.VITE_SESSION_TOKEN || ''", "'isolated-local-session'")
  const module = { exports: {} }
  cache.set(file, module)
  const code = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText
  new Function('require', 'module', 'exports', code)(name => {
    // The in-memory renderer has no DOM classList or CSS transition events.
    if (name === 'vue') return { ...vue, Transition: vue.BaseTransition, vModelText: {}, vModelCheckbox: {}, vModelSelect: {}, vShow }
    if (name === 'vue-router') return router
    if (!name.startsWith('.')) return require(name)
    const dep = path.resolve(path.dirname(file), name)
    return load(path.extname(dep) ? dep : dep + '.ts')
  }, module, module.exports)
  return module.exports
}

const node = type => ({
  type,
  props: {},
  children: [],
  parent: null,
  text: '',
  open: false,
  showModal() { this.open = true },
  close() { this.open = false },
  focus() {},
  getBoundingClientRect() { return { bottom: 44, right: 300, height: 340 } },
})
const body = node('body')
const renderer = vue.createRenderer({
  createElement: node,
  createComment: node,
  createText: text => Object.assign(node('text'), { text }),
  setText: (el, text) => { el.text = text },
  setElementText: (el, text) => { el.text = text },
  patchProp: (el, key, _old, value) => { el.props[key] = value },
  insert(el, parent, anchor) {
    if (el.parent) this.remove(el)
    const index = parent.children.indexOf(anchor)
    parent.children.splice(index < 0 ? parent.children.length : index, 0, el)
    el.parent = parent
  },
  remove(el) {
    if (el.parent) el.parent.children.splice(el.parent.children.indexOf(el), 1)
    el.parent = null
  },
  parentNode: el => el.parent,
  nextSibling: el => el.parent?.children[el.parent.children.indexOf(el) + 1],
  querySelector: () => body,
})

const all = (root, predicate) => [
  ...(predicate(root) ? [root] : []),
  ...root.children.flatMap(child => all(child, predicate)),
]
const text = root => root.text + root.children.map(text).join('')
const buttonsByLabel = (root, label) =>
  all(root, el => el.type === 'button' && (text(el).trim() === label || el.props['aria-label'] === label))
const button = (root, label) => buttonsByLabel(root, label)[0]
const settle = async () => {
  for (let i = 0; i < 30; i++) {
    await Promise.resolve()
    await vue.nextTick()
  }
}
const deferred = () => {
  let resolve
  const promise = new Promise(r => { resolve = r })
  return { promise, resolve }
}
const click = async el => {
  assert.ok(el, 'Expected button element to exist')
  assert.ok(!el.props.disabled, `Expected button "${text(el).trim()}" to be enabled`)
  const result = el.props.onClick?.({
    currentTarget: el,
    target: el,
    stopPropagation() {},
    preventDefault() {},
  })
  await settle()
  return result
}

let respond

async function mount(file, props = {}) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const root = node('root')
  const Target = load(file).default
  const { provideWorkspace } = load('workspace.ts')
  const Wrapper = {
    setup() {
      provideWorkspace({ openProject: async () => {} })
      return () => vue.h(Target, props)
    },
  }
  const app = renderer.createApp(Wrapper)
  app.use(pinia)
  app.mount(root)
  await settle()
  return { root, app, session: load('stores/session.ts').useSessionStore(pinia) }
}

function makeOverview() {
  return {
    accounts: [
      {
        id: 'acc_main',
        name: '女装主号',
        color: '#3b82f6',
        monitor_ids: ['mon_1'],
        monitor_names: ['小美直播间'],
        created: 1700000000,
        updated: 1700000000,
      },
    ],
    folders: [
      {
        id: 'dir_1',
        name: '剪映导出',
        path: 'C:\\Exports',
        exists: true,
        default_account_id: 'acc_main',
        default_account_name: '女装主号',
        default_monitor_id: 'mon_1',
        default_monitor_name: '小美直播间',
        video_count: 2,
        created: 1700000000,
        updated: 1700000000,
      },
    ],
    monitors: [{ id: 'mon_1', name: '小美直播间', live_state: 'offline' }],
    videos: [
      {
        file_key: 'c:\\exports\\dc_a1_p1_r2_1001.mp4',
        path: 'C:\\Exports\\DC_a1_p1_r2_1001.mp4',
        filename: 'DC_a1_p1_r2_1001.mp4',
        relative_path: 'DC_a1_p1_r2_1001.mp4',
        size_bytes: 12_500_000,
        modified_at: 1700001000,
        folder_id: 'dir_1',
        folder_name: '剪映导出',
        matched_draft: true,
        draft_name: 'DC_a1_p1_r2_1001',
        asset_id: 'asset_1',
        plan_id: 'plan_1',
        revision: 2,
        product_name: '法式显瘦碎花连衣裙',
        product_cart: {
          platform: 'xingdongli',
          platform_label: '星动力',
          product_id: '3855794617198969469',
          promotion_url: 'https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=3855794617198969469',
          matched_title: '法式显瘦碎花连衣裙（春季新款）',
        },
        title_suggestions: [],
        title_suggestions_updated: null,
        monitor_id: 'mon_1',
        monitor_name: '小美直播间',
        cover_id: null,
        cover_url: null,
        cover_path: null,
        draft_duration_us: 25_000_000,
        matched_account_id: 'acc_main',
        matched_account_name: '女装主号',
        matched_account_color: '#3b82f6',
        candidate_account_ids: ['acc_main'],
        account_match_source: 'monitor',
        status: 'pending',
        reexported_after_publish: false,
        published_account_id: null,
        published_account_name: null,
        published_account_color: null,
        published_at: null,
      },
      {
        file_key: 'c:\\exports\\dc_ddd_1_r1_1002.mp4',
        path: 'C:\\Exports\\DC_ddd_1_r1_1002.mp4',
        filename: 'DC_ddd_1_r1_1002.mp4',
        relative_path: 'DC_ddd_1_r1_1002.mp4',
        size_bytes: 8_000_000,
        modified_at: 1700000800,
        folder_id: 'dir_1',
        folder_name: '剪映导出',
        matched_draft: true,
        draft_name: 'DC_ddd_1_r1_1002',
        asset_id: 'asset_ddd',
        plan_id: 'plan_ddd',
        revision: 1,
        product_name: '达多多无链接针织衫',
        product_cart: {
          platform: 'daduoduo',
          platform_label: '达多多',
          product_id: '9988776655',
          promotion_url: '',
          matched_title: '达多多无链接针织衫',
        },
        title_suggestions: [],
        title_suggestions_updated: null,
        monitor_id: 'mon_1',
        monitor_name: '小美直播间',
        cover_id: null,
        cover_url: null,
        cover_path: null,
        draft_duration_us: 15_000_000,
        matched_account_id: 'acc_main',
        matched_account_name: '女装主号',
        matched_account_color: '#3b82f6',
        candidate_account_ids: ['acc_main'],
        account_match_source: 'monitor',
        status: 'pending',
        reexported_after_publish: false,
        published_account_id: null,
        published_account_name: null,
        published_account_color: null,
        published_at: null,
      },
      {
        file_key: 'c:\\exports\\dc_xd_1_r1_1003.mp4',
        path: 'C:\\Exports\\DC_xd_1_r1_1003.mp4',
        filename: 'DC_xd_1_r1_1003.mp4',
        relative_path: 'DC_xd_1_r1_1003.mp4',
        size_bytes: 9_000_000,
        modified_at: 1700000700,
        folder_id: 'dir_1',
        folder_name: '剪映导出',
        matched_draft: true,
        draft_name: 'DC_xd_1_r1_1003',
        asset_id: 'asset_xd',
        plan_id: 'plan_xd',
        revision: 1,
        product_name: '星斗暖绒羽绒服',
        product_cart: {
          platform: 'xingdou',
          platform_label: '星斗',
          product_id: '3856916484282515765',
          promotion_url: '',
          matched_title: '星斗暖绒羽绒服',
        },
        title_suggestions: [],
        title_suggestions_updated: null,
        monitor_id: 'mon_1',
        monitor_name: '小美直播间',
        cover_id: null,
        cover_url: null,
        cover_path: null,
        draft_duration_us: 25_000_000,
        matched_account_id: 'acc_main',
        matched_account_name: '女装主号',
        matched_account_color: '#3b82f6',
        candidate_account_ids: ['acc_main'],
        account_match_source: 'monitor',
        status: 'pending',
        reexported_after_publish: false,
        published_account_id: null,
        published_account_name: null,
        published_account_color: null,
        published_at: null,
      },
      {
        file_key: 'c:\\exports\\plain.mp4',
        path: 'C:\\Exports\\plain.mp4',
        filename: 'plain.mp4',
        relative_path: 'plain.mp4',
        size_bytes: 5_000_000,
        modified_at: 1700000500,
        folder_id: 'dir_1',
        folder_name: '剪映导出',
        matched_draft: false,
        draft_name: null,
        asset_id: null,
        plan_id: null,
        revision: null,
        product_name: null,
        product_cart: null,
        title_suggestions: [],
        title_suggestions_updated: null,
        monitor_id: null,
        monitor_name: null,
        cover_id: null,
        cover_url: null,
        cover_path: null,
        draft_duration_us: null,
        matched_account_id: 'acc_main',
        matched_account_name: '女装主号',
        matched_account_color: '#3b82f6',
        candidate_account_ids: ['acc_main'],
        account_match_source: 'folder',
        status: 'pending',
        reexported_after_publish: false,
        published_account_id: null,
        published_account_name: null,
        published_account_color: null,
        published_at: null,
      },
    ],
    scanned_at: 1700001200,
  }
}

function verifyFormattingHelper() {
  const { formatTitleSuggestionFullText } = load('services/publish.ts')
  assert.equal(
    formatTitleSuggestionFullText({
      title: '  显瘦高腰碎花裙  ',
      hashtags: ['显瘦穿搭', '#法式连衣裙', '  ', '#春装推荐 '],
    }),
    '显瘦高腰碎花裙 #显瘦穿搭 #法式连衣裙 #春装推荐',
  )
  assert.equal(
    formatTitleSuggestionFullText({ title: '无话题标题', hashtags: [] }),
    '无话题标题',
  )
  assert.equal(
    formatTitleSuggestionFullText({
      title: '白色收腰羽绒服实拍',
      body: '170 实穿 2 码，可拆大毛领细节全展示。',
      hashtags: ['#雪山物语', '显瘦穿搭'],
    }),
    '白色收腰羽绒服实拍\n170 实穿 2 码，可拆大毛领细节全展示。\n#雪山物语 #显瘦穿搭',
  )
  const { rangeValue, revisionBrief, blank } = load('services/finecut.ts')
  const src = { id: 'a', start: 0, end: 5000 }
  assert.equal(rangeValue(src, 'start', Number.NaN, 8_000_000), null)
  assert.equal(rangeValue(src, 'end', 0.2, 8_000_000), null)
  assert.equal(rangeValue(src, 'end', 9, 8_000_000), null)
  assert.equal(rangeValue(src, 'start', 1.25, 8_000_000), 1250)
  const parent = { ...blank(), product: '外套', sources: [src], music: 'pulse', track: 't1' }
  const composite = revisionBrief(parent, 'v1', 1200, 'position', 'keep', ' 把这里画面换掉，顺便不要配乐 ')
  assert.equal(composite.target, 'position')
  assert.equal(composite.music, 'keep')
  assert.equal(composite.track, 't1')
  assert.equal(composite.instructions, '把这里画面换掉，顺便不要配乐')
  const subOnly = revisionBrief(parent, 'v1', 1200, 'subtitle', 'keep', '把所有字幕往上移')
  assert.equal(subOnly.target, 'subtitle')
  assert.equal(subOnly.music, 'keep')
}

async function verifyAssistantSidebar() {
  const copied = []
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { writeText: async value => copied.push(value) },
  })
  const overview = makeOverview()
  let titleResponseQueue = []
  let linkResponseQueue = []
  respond = (url, options) => {
    if (url.endsWith('/publish/overview')) return overview
    if (url.endsWith('/publish/videos/product-link') && options.method === 'POST') {
      const next = linkResponseQueue.shift()
      assert.ok(next, 'Unexpected product-link call')
      return typeof next === 'function' ? next(options) : next
    }
    if (url.endsWith('/publish/videos/title-suggestions') && options.method === 'POST') {
      const next = titleResponseQueue.shift()
      assert.ok(next, 'Unexpected title-suggestions call')
      return typeof next === 'function' ? next(options) : next
    }
    throw new Error(`Unexpected request ${url}`)
  }

  const mounted = await mount('views/PublishAssistantView.vue', {
    accountId: 'acc_main',
    initialVideoKey: 'c:\\exports\\dc_a1_p1_r2_1001.mp4',
  })
  try {
    // 1. Cart info rendering & copy actions when promotion_url is present
    const cartSection = all(mounted.root, el => el.props['aria-label'] === '挂车商品信息')[0]
    assert.ok(cartSection, 'Cart section should render when product_cart exists')
    assert.ok(text(cartSection).includes('星动力'))
    assert.ok(text(cartSection).includes('商品链接'))
    assert.equal(button(cartSection, '复制商品 ID'), undefined, 'Product ID copy button is replaced by product link copy when promotion_url exists')

    await click(button(cartSection, '复制商品链接'))
    assert.equal(
      copied.at(-1),
      'https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=3855794617198969469',
    )
    assert.ok(text(mounted.root).includes('已复制商品链接'))

    // Refresh button forces refresh=true on product-link endpoint
    const refreshedUrl = 'https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=3855794617198969469&ins_activity_param=fresh'
    linkResponseQueue.push({
      file_key: 'c:\\exports\\dc_a1_p1_r2_1001.mp4',
      product_cart: {
        ...overview.videos[0].product_cart,
        promotion_url: refreshedUrl,
      },
      cached: false,
    })
    await click(button(cartSection, '刷新商品链接'))
    const refreshLinkCall = calls.filter(c => c.url.endsWith('/publish/videos/product-link')).at(-1)
    assert.deepEqual(refreshLinkCall.body, { path: 'C:\\Exports\\DC_a1_p1_r2_1001.mp4', refresh: true })
    await click(button(cartSection, '复制商品链接'))
    assert.equal(copied.at(-1), refreshedUrl)

    // 2. AI title generation (loading state + render + copy title + copy full text)
    const titleSection = all(mounted.root, el => el.props['aria-label'] === '推荐标题与话题')[0]
    assert.ok(titleSection, 'Title suggestions section should render')
    assert.ok(button(titleSection, 'AI 生成'))

    const pendingGen = deferred()
    titleResponseQueue.push(() => pendingGen.promise)
    const genBtn = button(titleSection, 'AI 生成')
    genBtn.props.onClick()
    await settle()
    assert.ok(button(titleSection, '生成中…')?.props.disabled, 'Button shows loading and is disabled while generating')

    pendingGen.resolve({
      file_key: 'c:\\exports\\dc_a1_p1_r2_1001.mp4',
      suggestions: [
        { title: '高腰收腰碎花裙，小肚子一键隐形', hashtags: ['#显瘦连衣裙', '#春季穿搭', '#法式碎花裙'] },
        { title: '通勤约会都能穿的显白连衣裙', hashtags: ['#通勤穿搭', '#氛围感连衣裙'] },
      ],
      updated: 1700002000,
      cached: false,
    })
    await settle()

    const firstGenCall = calls.filter(c => c.url.endsWith('/publish/videos/title-suggestions')).at(-1)
    assert.deepEqual(firstGenCall.body, { path: 'C:\\Exports\\DC_a1_p1_r2_1001.mp4', refresh: false })

    const cards = all(titleSection, el => el.type === 'article')
    assert.equal(cards.length, 2)
    assert.ok(text(cards[0]).includes('高腰收腰碎花裙，小肚子一键隐形'))
    assert.ok(text(cards[0]).includes('#显瘦连衣裙'))
    assert.ok(button(titleSection, '重新生成'), 'Button changes to 重新生成 once suggestions exist')

    await click(button(cards[0], '复制标题'))
    assert.equal(copied.at(-1), '高腰收腰碎花裙，小肚子一键隐形')
    assert.ok(text(mounted.root).includes('已复制推荐标题'))

    await click(button(cards[0], '复制全文'))
    assert.equal(copied.at(-1), '高腰收腰碎花裙，小肚子一键隐形 #显瘦连衣裙 #春季穿搭 #法式碎花裙')
    assert.ok(text(mounted.root).includes('已复制标题与话题'))

    // 3. Regenerate sends refresh: true
    titleResponseQueue.push({
      file_key: 'c:\\exports\\dc_a1_p1_r2_1001.mp4',
      suggestions: [
        { title: '重新生成的爆款碎花裙标题', hashtags: ['#新品推荐', '#显瘦穿搭'] },
      ],
      updated: 1700003000,
      cached: false,
    })
    await click(button(titleSection, '重新生成'))
    const refreshCall = calls.filter(c => c.url.endsWith('/publish/videos/title-suggestions')).at(-1)
    assert.deepEqual(refreshCall.body, { path: 'C:\\Exports\\DC_a1_p1_r2_1001.mp4', refresh: true })
    assert.ok(text(titleSection).includes('重新生成的爆款碎花裙标题'))

    // 4. Error feedback on 400
    titleResponseQueue.push({
      status: 400,
      body: { detail: '尚未配置文本模型，请先前往「云端设置」配置文本模型' },
    })
    await click(button(titleSection, '重新生成'))
    assert.ok(text(mounted.root).includes('前往「云端设置」'))

    // 5. Switching to Daduoduo video (no promotion_url) keeps product ID display without calling product-link
    const videoSelect = all(mounted.root, el => el.type === 'select')[0]
    const linkCallsBeforeDdd = calls.filter(c => c.url.endsWith('/publish/videos/product-link')).length
    videoSelect.props['onUpdate:modelValue']('c:\\exports\\dc_ddd_1_r1_1002.mp4')
    await settle()
    assert.equal(calls.filter(c => c.url.endsWith('/publish/videos/product-link')).length, linkCallsBeforeDdd)
    const dddCartSection = all(mounted.root, el => el.props['aria-label'] === '挂车商品信息')[0]
    assert.ok(text(dddCartSection).includes('达多多'))
    assert.ok(text(dddCartSection).includes('9988776655'))
    assert.equal(button(dddCartSection, '刷新商品链接'), undefined)
    await click(button(dddCartSection, '复制商品 ID'))
    assert.equal(copied.at(-1), '9988776655')

    // 6. Switching to uncached Xingdou video auto-resolves promotion_url and upgrades to 复制商品链接
    const xdResolvedUrl = 'https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=3856916484282515765&ins_activity_param=auto'
    linkResponseQueue.push({
      file_key: 'c:\\exports\\dc_xd_1_r1_1003.mp4',
      product_cart: {
        ...overview.videos[2].product_cart,
        promotion_url: xdResolvedUrl,
      },
      cached: false,
    })
    videoSelect.props['onUpdate:modelValue']('c:\\exports\\dc_xd_1_r1_1003.mp4')
    await settle()
    const xdCartSection = all(mounted.root, el => el.props['aria-label'] === '挂车商品信息')[0]
    await click(button(xdCartSection, '复制商品链接'))
    assert.equal(copied.at(-1), xdResolvedUrl)

    // 7. Switching to a video without product_cart hides cart section
    videoSelect.props['onUpdate:modelValue']('c:\\exports\\plain.mp4')
    await settle()
    assert.equal(all(mounted.root, el => el.props['aria-label'] === '挂车商品信息').length, 0)

    // 8. Discarded videos are excluded from assistant dropdown and auto-selection
    overview.videos[0].status = 'discarded'
    overview.videos[0].discarded_at = 1700004000
    await click(button(mounted.root, '刷新扫描视频'))
    const optionsText = all(mounted.root, el => el.type === 'option').map(el => text(el)).join(' ')
    assert.ok(!optionsText.includes('法式显瘦碎花连衣裙'), 'Discarded videos must not appear in assistant queue')
  } finally {
    mounted.app.unmount()
    delete navigator.clipboard
  }
}

async function verifyMainPublishList() {
  const data = makeOverview()
  data.accounts.push({ ...data.accounts[0], id: 'second', name: '备用账号', monitor_ids: [], monitor_names: [] })
  data.folders.push({ ...data.folders[0], id: 'missing', name: '离线目录', exists: false })
  data.videos[0].finecut_session = 'fc_sess_1'
  data.videos[0].finecut_version = 'fc_ver_1'
  data.videos[3].matched_account_id = null
  const copied = []
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { writeText: async value => copied.push(value) },
  })
  respond = (url, options) => {
    if (url.endsWith('/publish/overview')) return data
    if (url.endsWith('/publish/videos/status')) {
      const bodyObj = options?.body ? JSON.parse(options.body) : {}
      const targetVideo = data.videos.find(v => v.path === bodyObj.path)
      if (targetVideo && bodyObj.status) {
        targetVideo.status = bodyObj.status
        targetVideo.discarded_at = bodyObj.status === 'discarded' ? 1700005000 : null
        targetVideo.published_at = bodyObj.status === 'published' ? 1700005000 : null
        targetVideo.published_account_id = bodyObj.status === 'published' ? (bodyObj.account_id || null) : null
      }
      return {}
    }
    throw new Error(`Unexpected request ${url}`)
  }

  const mounted = await mount('views/DouyinPublishView.vue')
  try {
    const cards = () => all(mounted.root, el => el.type === 'li' && String(el.props.class || '').split(' ').includes('video-card'))
    const rows = cards()
    assert.equal(rows.length, 4)
    assert.ok(text(rows[0]).includes('商品链接：'))
    assert.ok(text(rows[1]).includes('9988776655'))
    assert.ok(!text(rows[3]).includes('商品 ID：'))

    const copyLinkBtn = button(rows[0], '复制商品链接')
    assert.ok(copyLinkBtn, 'Main publish row with promotion_url should copy product link')
    await click(copyLinkBtn)
    assert.equal(copied.at(-1), 'https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=3855794617198969469')
    assert.ok(mounted.session.message.includes('已复制商品链接'))

    const copyIdBtn = button(rows[1], '复制商品 ID')
    assert.ok(copyIdBtn, 'Main publish row without promotion_url should keep quick copy product ID button')
    await click(copyIdBtn)
    assert.equal(copied.at(-1), '9988776655')
    assert.ok(mounted.session.message.includes('已复制商品 ID'))

    const { root } = mounted
    const tab = label => all(root, el => el.type === 'button' && text(el).trim().startsWith(label))[0]
    await click(tab('未匹配账号'))
    assert.equal(cards().length, 1)
    assert.ok(text(cards()[0]).includes('plain.mp4'))
    await click(tab('全部账号'))
    const search = all(root, el => el.props['aria-label'] === '搜索成片')[0]
    search.props['onUpdate:modelValue']('9988776655')
    await settle()
    assert.equal(cards().length, 1)
    search.props['onUpdate:modelValue']('')
    await settle()
    await click(button(cards()[0], '更多操作'))
    assert.ok(all(root, el => el.type === 'a' && text(el).includes('查看精剪版本')).length === 1, 'Finecut link renders inside file menu')
    assert.ok(button(root, '查看项目'))
    await click(button(root, '复制视频路径'))
    assert.equal(copied.at(-1), data.videos[0].path)
    const select = all(cards()[0], el => el.type === 'select')[0]
    const target = { value: 'second' }
    select.props.onChange({ target })
    await settle()
    assert.equal(target.value, 'acc_main')
    await click(button(root, '确认切换'))
    await click(tab('备用账号'))
    assert.equal(cards().length, 1)
    const before = calls.length
    await click(button(cards()[0], '标记已发布'))
    assert.equal(calls.length, before)
    await click(button(body, '确认已发布'))
    assert.deepEqual(calls[before].body, { path: data.videos[0].path, status: 'published', account_id: 'second' })

    // Discard workflow: icon button -> confirm -> excluded from pending/all, visible in 已弃用, restorable to pending
    await click(tab('全部账号'))
    await click(tab('待发布'))
    assert.equal(cards().length, 3)
    const beforeDiscard = calls.length
    await click(button(cards()[0], '弃用'))
    assert.equal(calls.length, beforeDiscard, 'Discard requires confirmation popover')
    await click(button(body, '确认弃用'))
    assert.deepEqual(calls[beforeDiscard].body, { path: data.videos[1].path, status: 'discarded', account_id: null })
    assert.equal(cards().length, 2)
    await click(tab('全部'))
    assert.equal(cards().length, 3, '全部 tab excludes discarded videos')
    await click(tab('已弃用'))
    assert.equal(cards().length, 1)
    assert.ok(text(cards()[0]).includes('达多多无链接针织衫'))
    assert.equal(button(cards()[0], '弃用'), undefined, 'Discarded card hides discard button')
    assert.equal(button(cards()[0], '打开发布页'), undefined, 'Discarded card hides open publish page button')
    const beforeRestore = calls.length
    await click(button(cards()[0], '恢复待发布'))
    await click(button(body, '确认恢复'))
    assert.deepEqual(calls[beforeRestore].body, { path: data.videos[1].path, status: 'pending', account_id: null })
    assert.equal(cards().length, 0)
    await click(tab('待发布'))
    assert.equal(cards().length, 3)

    // Verify CSS aligns both button and anchor items inside .file-menu
    const publishSfc = fs.readFileSync(path.resolve(src, 'views/DouyinPublishView.vue'), 'utf8')
    assert.ok(publishSfc.includes('.file-menu button,\n.file-menu a') || publishSfc.includes('.file-menu button,\r\n.file-menu a'), 'file-menu styles must apply to both button and anchor items')
    await click(button(root, '发布设置'))
    assert.ok(button(root, '添加账号'))
    await click(tab('导出目录'))
    assert.ok(button(root, '添加目录'))
    await click(button(root, '关闭设置'))
    await click(button(root, '检查目录'))
    assert.ok(text(root).includes('离线目录'))
    await click(button(root, '添加目录'))
    assert.ok(button(root, '选择目录'))
    await click(button(root, '关闭设置'))
    data.accounts = []
    data.folders = []
    data.videos = []
    data.finecut_issues = [{ session: 's1', version: 'v1', product: '羊毛大衣', revision: 2, angle: '垂感实拍' }]
    await click(button(root, '刷新扫描'))
    assert.ok(text(root).includes('视频或封面缺失、内容不符'))
    assert.ok(text(root).includes('缺少审片或本机核验记录'))
    assert.ok(text(root).includes('查看原版本'))
    data.finecut_issues = []
    await click(button(root, '刷新扫描'))
    assert.ok(text(root).includes('准备好第一条成片'))
    await click(button(root, '添加账号'))
    assert.ok(text(root).includes('账号备注名'))
  } finally {
    mounted.app.unmount()
    delete navigator.clipboard
  }
}

async function verifyPublishScanningLayout() {
  const data = makeOverview()
  data.videos.forEach(video => {
    video.status = 'published'
    video.published_at = 1700003000
    video.published_account_id = 'acc_main'
    video.published_account_name = '主号'
  })

  let resolveOverview = null
  respond = url => {
    if (url.endsWith('/publish/overview')) {
      return new Promise(resolve => {
        resolveOverview = () => resolve(data)
      })
    }
    throw new Error(`Unexpected request ${url}`)
  }

  const mounted = await mount('views/DouyinPublishView.vue')
  try {
    const { root } = mounted
    const board = () => all(root, el => String(el.props.class || '').split(' ').includes('board'))[0]
    const cards = () => all(root, el => el.type === 'li' && String(el.props.class || '').split(' ').includes('video-card'))

    // While initial scan is running, toolbar & account bar stay visible and only the board shows scanning state.
    assert.ok(all(root, el => el.props['aria-label'] === '发布状态筛选').length === 1, 'Status filter tabs should remain visible during initial scan')
    assert.ok(all(root, el => el.props['aria-label'] === '按导出目录筛选').length === 1, 'Folder filter should remain visible during initial scan')
    assert.ok(all(root, el => el.props['aria-label'] === '搜索成片').length === 1, 'Search input should remain visible during initial scan')
    assert.ok(all(root, el => el.props['aria-label'] === '按抖音账号筛选').length === 1, 'Account bar should keep layout stable during initial scan')
    assert.ok(!text(root).includes('添加抖音账号后即可选择发布账号'), 'Should not flash missing-account alert before first scan completes')
    assert.ok(text(board()).includes('正在扫描成片…'), 'Scanning indicator should render inside board area')
    assert.ok(!text(board()).includes('没有符合条件的成片'), 'Empty filter text should wait until scan finishes')

    // Once initial scan finishes with 0 pending videos, board switches to empty filter state.
    resolveOverview()
    await settle()
    assert.ok(!text(board()).includes('正在扫描成片…'))
    assert.ok(text(board()).includes('没有符合条件的成片'))
    assert.ok(button(board(), '清空筛选'))

    const triggerRefresh = async () => {
      const btn = button(root, '刷新扫描')
      assert.ok(btn && !btn.props.disabled, 'Expected refresh button to be enabled')
      btn.props.onClick?.({ currentTarget: btn, target: btn, stopPropagation() {}, preventDefault() {} })
      await settle()
    }

    // Manual refresh while current filter is empty shows scanning only in board area, then restores empty state.
    await triggerRefresh()
    assert.ok(all(root, el => el.props['aria-label'] === '发布状态筛选').length === 1)
    assert.ok(text(board()).includes('正在扫描成片…'))
    assert.ok(!text(board()).includes('没有符合条件的成片'))
    resolveOverview()
    await settle()
    assert.ok(text(board()).includes('没有符合条件的成片'))

    // Finecut-only refresh (no folders configured, existing cards visible) keeps cards visible during scan.
    await click(button(board(), '清空筛选'))
    assert.equal(cards().length, 4)
    data.folders = []
    await triggerRefresh()
    assert.equal(cards().length, 4, 'Existing video cards should stay visible during refresh even without export folders')
    assert.ok(!text(board()).includes('正在扫描成片…'))
    resolveOverview()
    await settle()
    assert.equal(cards().length, 4)
  } finally {
    mounted.app.unmount()
  }
}

async function main() {
  const originalFetch = global.fetch
  const originalWindow = global.window
  global.window = { innerHeight: 768, innerWidth: 1024, addEventListener() {}, removeEventListener() {} }
  global.fetch = async (url, options = {}) => {
    calls.push({ url, method: options.method || 'GET', body: options.body ? JSON.parse(options.body) : undefined })
    const result = await respond(url, options)
    return new Response(JSON.stringify(result?.body ?? result), {
      status: result?.status ?? 200,
      headers: { 'Content-Type': 'application/json' },
    })
  }
  try {
    verifyFormattingHelper()
    await verifyAssistantSidebar()
    await verifyMainPublishList()
    await verifyPublishScanningLayout()
    assert.ok(calls.every(call => call.url.startsWith('/api/v1/')), 'All publish requests stay on authenticated local API')
    console.log('Publish UI checks passed: cards, filters, confirmations, settings, onboarding, product links, title suggestions and scanning layout.')
  } finally {
    global.fetch = originalFetch
    global.window = originalWindow
  }
}

main().catch(error => {
  console.error(error)
  process.exitCode = 1
})

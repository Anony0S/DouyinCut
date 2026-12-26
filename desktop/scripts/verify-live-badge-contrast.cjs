const assert = require('node:assert/strict')
const { measure, renderComponent, renderPart } = require('./ui-browser-fixture.cjs')

async function verify() {
  // Exercise the actual status mappings, including the completed project and pipeline step.
  const clips = ['processing', 'completed', 'imported', 'importing', 'failed'].map((status, index) => ({
    id: 'clip-' + index, product_name: '商品' + index, promotion_id: 'product',
    period_id: 'period', source_periods: [], status, project_status: status === 'imported' ? 'draft_succeeded' : null,
  }))
  const live = await renderComponent('components/live/LiveSessionPanel.vue', {
    session: {
      id: 's', status: 'completed', started: 1, product_clips: clips, product_events: [],
      product_periods: [{ id: 'period', promotion_id: 'product', product_name: '测试商品', started: 1, ended: 50, sources: [] }],
    },
    monitorId: 'monitor', busy: false, selectedPeriodId: 'period', mergePeriodIds: [],
    onDeleteProductClip() {}, onRetryProductListener() {},
  })
  const project = await renderComponent('components/projects/ProjectCard.vue', {
    project: { id: 'test', status: 'completed', name: '测试项目', updated_at: 1, plan_count: 1 },
    busy: false, highlighted: false, taskFocused: false, loading: false,
  })
  const pin = await renderPart('components/projects/ProjectTaskDock.vue', '@click', 'togglePin')({
    narrowViewport: false, pinned: true, togglePin() {},
  })
  const toggle = await renderPart('views/ProjectsView.vue', '@click', 'toggleTaskDockButton')({
    isPinnedEffective: true, dockDrawerOpen: false, activeJobs: 0, toggleTaskDockButton() {},
  })

  const results = measure(`<main class="live-page">${live}</main>
    <section id="projects">${pin}${toggle}${project}</section>`, () => {
    const canvas = document.createElement('canvas')
    canvas.width = canvas.height = 1
    const ctx = canvas.getContext('2d', { willReadFrequently: true })
    const luminance = () => {
      const channels = [...ctx.getImageData(0, 0, 1, 1).data.slice(0, 3)].map(channel => {
        const n = channel / 255
        return n <= .04045 ? n / 12.92 : ((n + .055) / 1.055) ** 2.4
      })
      return channels[0] * .2126 + channels[1] * .7152 + channels[2] * .0722
    }
    function paint(color) {
      ctx.fillStyle = color
      ctx.fillRect(0, 0, 1, 1)
    }
    function contrast(element) {
      // Composite transparent surfaces over their ancestors before measuring text.
      const backgrounds = []
      for (let node = element; node; node = node.parentElement) backgrounds.unshift(getComputedStyle(node).backgroundColor)
      paint('#fff')
      backgrounds.forEach(paint)
      const background = luminance()
      paint(getComputedStyle(element).color)
      const foreground = luminance()
      return (Math.max(foreground, background) + .05) / (Math.min(foreground, background) + .05)
    }
    function byText(scope, label) {
      const matches = [...scope.querySelectorAll('*')].filter(el =>
        !el.children.length && el.textContent.trim().replace(/\s+/g, ' ') === label)
      if (matches.length !== 1) throw new Error(label + ': expected one status, got ' + matches.length)
      return matches[0]
    }

    const live = document.querySelector('main')
    const projects = document.querySelector('#projects')
    const samples = ['生成中', '待导入', '已生成剪映草稿', '导入中', '生成失败'].map(label => byText(live, label))
    samples.push(live.querySelector('.live-count'), projects.querySelector('button[aria-pressed=true]'),
      projects.querySelector('button[aria-expanded=true]'), byText(projects, '已完成'), byText(projects, '✓ 粗剪'))
    if (samples.some(node => !node)) throw new Error('Missing count, pin or dock toggle')
    for (const el of document.querySelectorAll('*')) el.style.transition = 'none'
    const results = []
    for (const theme of ['light', 'dark']) {
      document.documentElement.dataset.theme = theme
      const root = getComputedStyle(document.documentElement)
      if (root.colorScheme !== theme) throw new Error('Missing root color scheme: ' + theme)
      const time = live.querySelector('article time')
      const clipTime = live.querySelector('.live-clip-period-time')
      const probe = document.createElement('span')
      time.parentElement.append(probe)
      probe.style.color = 'var(--period-color)'
      if (!getComputedStyle(time).getPropertyValue('--period-color').trim() ||
          [time, clipTime].some(el => getComputedStyle(el).color !== getComputedStyle(probe).color)) {
        throw new Error('Lecture timestamps and clips must display the same product color')
      }
      probe.remove()
      for (const el of samples) {
        const { color, backgroundColor } = getComputedStyle(el)
        const label = el.textContent.trim()
        if (!el.getClientRects().length) throw new Error('Hidden sample: ' + label)
        results.push({ theme, label, color, backgroundColor, ratio: contrast(el) })
      }
    }
    return results
  })
  for (const theme of ['light', 'dark']) {
    assert.equal(results.filter(item => item.theme === theme).length, 10, theme + ' sample count')
  }
  for (const item of results) {
    console.log(`${item.theme} ${item.label}: ${item.ratio.toFixed(2)}:1 (${item.color} on ${item.backgroundColor})`)
  }
  assert.deepEqual(results.filter(item => !(item.ratio >= 4.5)), [], 'status contrast must be at least 4.5:1')
}

verify().catch(error => { console.error(error); process.exitCode = 1 })

const assert = require('node:assert/strict')
const { measure, renderPart } = require('./ui-browser-fixture.cjs')
const { timelineThumbnailLayout } = require('./test-modules.cjs').modules().load('components/live/timelineThumbnailLayout.ts')

const preview = renderPart('components/live/LiveProductTimeline.vue', 'role', 'tooltip')
const cases = [
  [180, 320, 140, 360], [320, 180, 400, 360], [180, 180, 660, 360], [80, 320, 920, 360],
  [180, 320, 8, 30], [320, 180, 1195, 580], [180, 320, 500, 200],
]
async function verify() {
  const surfaces = await Promise.all(cases.map(([width, height, x, top]) => {
    const layout = timelineThumbnailLayout({ x, top, bottom: top + 28, viewportWidth: 1200, viewportHeight: 600 }, width, height)
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}"><rect width="100%" height="50%" fill="red"/><rect y="50%" width="100%" height="50%" fill="blue"/></svg>`
    return preview({
      hover: { at: 50 }, hoverPeriod: null, session: { started: 0 },
      hoverImage: 'data:image/svg+xml;base64,' + Buffer.from(svg).toString('base64'),
      formatOffset: () => '00:50', frameLoaded() {},
      previewLayout: { left: layout.left + 'px', top: layout.top + 'px', width: layout.width + 'px',
        '--preview-image-height': layout.imageHeight + 'px' },
    })
  }))
  const results = measure(surfaces.join(''), async () => {
    await Promise.all([...document.images].map(img => img.decode()))
    return [...document.images].map(img => {
      const image = img.getBoundingClientRect()
      const box = img.parentElement.getBoundingClientRect()
      const popup = img.closest('[role=tooltip]').getBoundingClientRect()
      return {
        natural: [img.naturalWidth, img.naturalHeight],
        visible: image.width > 0 && image.height > 0,
        fullFrame: image.top >= box.top - 1 && image.bottom <= box.bottom + 1 &&
          image.left >= box.left - 1 && image.right <= box.right + 1,
        popupVisible: popup.top >= 0 && popup.bottom <= 600 && popup.left >= 0 && popup.right <= 1200,
        proportional: Math.abs(image.width / image.height - img.naturalWidth / img.naturalHeight) < .02,
        fit: getComputedStyle(img).objectFit,
      }
    })
  })
  assert.deepEqual(results.map(item => item.natural), cases.map(([w, h]) => [w, h]))
  for (const item of results) {
    assert.ok(item.visible, 'image is visible')
    assert.ok(item.fullFrame, `${item.natural.join('x')} frame extends outside its visible image container`)
    assert.ok(item.popupVisible, 'preview remains inside the viewport')
    assert.ok(item.proportional, 'preview follows the source orientation and aspect ratio')
    assert.equal(item.fit, 'contain', 'complete image is fitted without cropping')
  }
  console.log(results.length + ' production thumbnail layouts passed')
}
verify().catch(error => { console.error(error); process.exitCode = 1 })

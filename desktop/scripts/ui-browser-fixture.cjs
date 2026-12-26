// Render actual Vue markup, then exercise only the styles linked by the built workbench.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { pathToFileURL } = require('node:url')
const { execFileSync } = require('node:child_process')
const { parse, compileScript } = require('vue/compiler-sfc')
const vue = require('vue')
const { renderToString } = require('vue/server-renderer')
const ts = require('typescript')
const src = path.resolve(__dirname, '../src')
const { load } = require('./test-modules.cjs').modules()
const empty = { render: () => null }

function readSfc(file) {
  const { descriptor, errors } = parse(fs.readFileSync(path.join(src, file), 'utf8'), { filename: file })
  assert.deepEqual(errors, [], file)
  return descriptor
}

function component(file) {
  const { content } = compileScript(readSfc(file), { id: 'fixture', inlineTemplate: true })
  const code = ts.transpileModule(content, { compilerOptions: {
    module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022,
  } }).outputText
  const result = { exports: {} }
  new Function('require', 'module', 'exports', code)(name => {
    if (!name.startsWith('.')) return require(name)
    const dep = path.posix.join(path.posix.dirname(file), name)
    if (dep === 'api') return { duration: () => '00:50', seconds: n => n / 1e6 }
    if (dep.endsWith('.vue')) return { default: dep.startsWith('components/ui/') ? component(dep) : empty }
    return load(dep + '.ts')
  }, result, result.exports)
  return result.exports.default
}

exports.renderComponent = (file, props) => renderToString(vue.h(component(file), props))

// Isolate a template subtree without running the window's stores, timers or network requests.
exports.renderPart = (file, attribute, value) => {
  const matches = []
  function visit(node) {
    if (node.type === 1 && node.props.some(prop => attribute.startsWith('@')
      ? prop.name === 'on' && prop.arg?.content === attribute.slice(1) && prop.exp?.content === value
      : prop.name === attribute && prop.value?.content === value)) {
      matches.push(node)
    }
    for (const child of node.children || []) visit(child)
  }
  visit(readSfc(file).template.ast)
  assert.equal(matches.length, 1, file + ' should have one ' + attribute + '=' + value)
  const part = matches[0]
  const components = { LiveIcon: empty }
  for (const [, tag] of part.loc.source.matchAll(/<(App\w+)\b/g)) {
    components[tag] ??= component('components/ui/' + tag + '.vue')
  }
  const render = vue.compile(part.loc.source)
  return data => renderToString(vue.h({ components, render, setup: () => data }))
}

exports.measure = (body, run) => {
  const dist = process.env.DOUYINCUT_TEST_DIST || path.resolve(__dirname, '../dist')
  const index = fs.readFileSync(path.join(dist, 'index.html'), 'utf8')
  const sheets = [...index.matchAll(/<link\b[^>]*>/gi)]
    .map(([tag]) => tag)
    .filter(tag => /\brel=["']stylesheet["']/i.test(tag))
    .map(tag => {
      const href = tag.match(/\bhref=["']([^"']+)["']/i)?.[1]
      assert.ok(href, 'stylesheet link has an href')
      const file = path.join(dist, new URL(href, 'https://workbench.local/').pathname)
      return fs.readFileSync(file, 'utf8')
    })
  assert.ok(sheets.length, 'build the workbench before measuring CSS')
  const chrome = process.env.CHROME_BIN || [
    process.env.PROGRAMFILES && path.join(process.env.PROGRAMFILES, 'Google/Chrome/Application/chrome.exe'),
    process.env['PROGRAMFILES(X86)'] && path.join(process.env['PROGRAMFILES(X86)'], 'Microsoft/Edge/Application/msedge.exe'),
    '/usr/bin/chromium', '/usr/bin/google-chrome',
  ].filter(Boolean).find(file => fs.existsSync(file))
  assert.ok(chrome, 'set CHROME_BIN to a Chromium browser executable')
  const html = `<!doctype html><html data-theme="light"><head><meta charset="utf-8">
    ${sheets.map(css => '<style>' + css + '</style>').join('\n')}
    </head><body>${body}<script>
      Promise.resolve().then(${run}).then(
        data => document.body.dataset.result = encodeURIComponent(JSON.stringify(data)),
        error => document.body.dataset.error = encodeURIComponent(error.stack || error)
      )
    </script></body></html>`
  const fixture = path.join(os.tmpdir(), 'douyincut-measure-' + process.pid + '.html')
  try {
    fs.writeFileSync(fixture, html)
    const output = execFileSync(chrome, [
      '--headless', '--disable-gpu', '--disable-dev-shm-usage', '--window-size=1200,800',
      '--virtual-time-budget=2000', '--dump-dom', pathToFileURL(fixture).href,
    ], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], maxBuffer: 8 * 1024 * 1024, timeout: 30000 })
    const error = output.match(/data-error="([^"]+)"/)
    if (error) throw new Error(decodeURIComponent(error[1]))
    const result = output.match(/data-result="([^"]+)"/)
    assert.ok(result, 'Chromium produced measurements')
    return JSON.parse(decodeURIComponent(result[1]))
  } finally {
    fs.rmSync(fixture, { force: true })
  }
}

// Run from desktop with node scripts/check-ui-migration.cjs [--write-baseline].
// Paths in migratedFiles are desktop-relative, e.g. "src/views/ProjectsView.vue".
// Counts are per occurrence, including modifiers. They are not counts of DOM nodes.
const fs = require('node:fs')
const path = require('node:path')
const ts = require('typescript')
const { parse } = require('vue/compiler-sfc')

const root = path.resolve(__dirname, '..')
const baselinePath = path.join(__dirname, 'ui-migration-baseline.json')
const legacy = new Set(['secondary', 'settings-btn-outline', 'panel'])
const families = /^(?:btn|card|badge|modal|alert|toast|loading|progress|skeleton|tooltip|dropdown|join|collapse|divider|toggle|checkbox|radio|range|input|select|textarea|file-input|avatar|kbd|table|menu|link|fieldset|label|validator|drawer|tabs?|steps?|indicator|swap|radial-progress)(?:-[\w-]*)?$/
const status = /^status(?:-(?:neutral|primary|secondary|accent|info|success|warning|error|xs|sm|md|lg|xl))?$/
const extras = new Set(['cally', 'rounded-box', 'rounded-field', 'rounded-selector'])
// Business selectors and Tailwind utilities sharing a prefix with a component.
const unrelated = /^(?:card-transparency(?:-label)?|checkbox-label|progress-(?:step-display|title)|menu-shade|drawer-(?:body|head)|indicator-dot|tab-status-dot|select-(?:none|all|text|auto|asset|period|track|reveal)|table-(?:auto|fixed|row|cell|caption|column|row-group|header-group|footer-group)|divider-y|collapse-(?:visible|hidden))$/
const privateVar = /(?<![\w-])--(?:btn|badge|range|checkbox|toggle|radio|alert|modal|toast|tooltip|dropdown|join|collapse|divider|loading|skeleton|input|textarea|fileinput|sl|in|tt|tab|menu|progress-color|card-p|card-fs|cardtitle-fs|size|radius-(?:field|box|selector)|border|depth|noise|fx-noise|option-px|mask-tooltip|spin-my|top-mul|root-bg|page-scroll-lock|page-has-scroll|page-scroll-bg)(?:-[\w-]+)?(?![\w-])/g
const forcedSize = /^(?:!?(?:text-(?:xs|sm|base|lg|\[[^\]]+\])|font-(?:thin|light|normal|medium|semibold|bold|\[[^\]]+\])|(?:min-|max-)?[hw]-(?:[\d.]+|auto|\[[^\]]+\])|p[xy]?-[\d.]+)!?)$/

function scan(file, source) {
  const counts = { components: 0, legacy: 0, sizes: 0, variables: 0 }
  function variables(text) {
    counts.variables += text.match(privateVar)?.length ?? 0
  }
  function classes(text, confirmed = true) {
    const tokens = text.trim().split(/\s+/).map(word => word.split(':').pop())
    const compact = tokens.includes('min-h-0') && tokens.some(word => /^h-(?:[\d.]+|auto|\[.+\])$/.test(word))
    if (compact) counts.sizes++
    for (const token of tokens) {
      if (forcedSize.test(token) && token.includes('!')) counts.sizes++
      if (token === 'px-1.5' && (compact || tokens.includes('btn'))) counts.sizes++
      const name = token.replace(/^!|!$/g, '')
      if (unrelated.test(name)) continue
      // Avoid interpreting state values, button variants, HTML tags or ARIA roles as classes.
      if (!confirmed && !name.includes('-')) {
        const paired = tokens.some(other => other.startsWith(name + '-'))
        if (!paired && (tokens.length > 1 || !['btn', 'badge', 'card', 'modal', 'dropdown', 'skeleton'].includes(name))) continue
      }
      if (legacy.has(name)) counts.legacy++
      else if (families.test(name) || status.test(name) || extras.has(name)) counts.components++
    }
  }
  function selectors(text) {
    for (const match of text.matchAll(/\.([a-z][\w-]*)/gi)) classes(match[1])
  }
  function css(text) {
    text = text.replace(/\/\*[\s\S]*?\*\//g, '')
    variables(text)
    for (const match of text.matchAll(/([^{};]+)\{/g)) selectors(match[1])
    for (const match of text.matchAll(/@apply\s+([^;}]+)/g)) classes(match[1])
  }
  function script(code, boundClass = false) {
    const tree = ts.createSourceFile(file, code, ts.ScriptTarget.Latest, true, ts.ScriptKind.TS)
    const classAccess = /\b(?:class|className|classList)\b/
    function visit(node, context) {
      if (ts.isImportDeclaration(node) || ts.isTypeNode(node)) return
      if (ts.isConditionalExpression(node)) {
        visit(node.condition, false)
        visit(node.whenTrue, context)
        visit(node.whenFalse, context)
        return
      }
      if (ts.isPropertyAssignment(node) || ts.isVariableDeclaration(node)) {
        const key = node.name.getText(tree).replace(/^['"]|['"]$/g, '')
        if (ts.isPropertyAssignment(node)) variables(key)
        if (context && ts.isPropertyAssignment(node)) classes(key)
        if (node.initializer) visit(node.initializer, context || /(?:class(?:es|Name)?|cls)$/i.test(key))
        return
      }
      if (ts.isBinaryExpression(node) && classAccess.test(node.left.getText(tree))) {
        visit(node.left, context)
        visit(node.right, true)
        return
      }
      if (ts.isCallExpression(node)) {
        const fn = node.expression.getText(tree)
        const usesClass = classAccess.test(fn) || /(?:querySelector(?:All)?|matches|closest)$/.test(fn)
        visit(node.expression, context)
        for (const arg of node.arguments) visit(arg, context || usesClass)
        return
      }
      if (ts.isStringLiteralLike(node) || ts.isTemplateHead(node) || ts.isTemplateMiddleOrTemplateTail(node)) {
        const value = node.text
        variables(value)
        if (/<[a-z]|class\s*=/i.test(value)) {
          for (const match of value.matchAll(/\bclass\s*=\s*["']([^"']*)/g)) classes(match[1])
        } else if (value.startsWith('.') || (context && /\.[a-z]/i.test(value))) {
          selectors(value)
        } else if (context || !/\s/.test(value.trim()) || /(?:^|\s)[\w]+-[\w-]+(?:\s|$)/.test(value)) {
          classes(value, context)
        }
        return
      }
      if (context && ts.isRegularExpressionLiteral(node)) {
        for (const match of node.text.matchAll(/(?<![\w-])[\w-]+/g)) classes(match[0])
      }
      ts.forEachChild(node, child => visit(child, context))
    }
    visit(tree, boundClass)
  }

  if (file.endsWith('.vue')) {
    const { descriptor, errors } = parse(source, { filename: file })
    if (errors.length) throw new Error(file + ': ' + errors.join('\n'))
    function template(node) {
      for (const prop of node.props ?? []) {
        if (prop.type === 6) {
          if (prop.name === 'class') classes(prop.value?.content ?? '')
          variables(prop.value?.content ?? '')
        } else if (prop.name === 'bind' && prop.exp) {
          if (prop.arg?.content === 'class' || !prop.arg) script('(' + prop.exp.content + ')', !!prop.arg)
          else variables(prop.exp.content)
        }
      }
      for (const child of node.children ?? []) template(child)
    }
    if (descriptor.template) template(descriptor.template.ast)
    for (const block of [descriptor.script, descriptor.scriptSetup]) if (block) script(block.content)
    for (const block of descriptor.styles) css(block.content)
  } else if (file.endsWith('.css')) css(source)
  else script(source)
  return counts
}

function filesToCheck() {
  const files = []
  function walk(dir) {
    for (const entry of fs.readdirSync(path.join(root, dir), { withFileTypes: true })) {
      const file = dir + '/' + entry.name
      if (entry.isDirectory()) walk(file)
      else if (entry.isFile() && /\.(vue|ts|css)$/.test(file)) files.push(file)
    }
  }
  walk('src')
  for (const name of fs.readdirSync(__dirname)) {
    if (/^verify-.*\.cjs$/.test(name)) files.push('scripts/' + name)
  }
  return files.sort()
}

function main(args) {
  const write = args.length === 1 && args[0] === '--write-baseline'
  if (args.length && !write) throw new Error('Usage: node scripts/check-ui-migration.cjs [--write-baseline]')
  const baseline = write && !fs.existsSync(baselinePath)
    ? { migratedFiles: [], files: {} }
    : JSON.parse(fs.readFileSync(baselinePath, 'utf8'))
  const migrated = new Set(baseline.migratedFiles.map(file => file.replaceAll('\\', '/')))
  const files = {}
  let total = 0
  let violations = 0
  for (const file of filesToCheck()) {
    const counts = scan(file, fs.readFileSync(path.join(root, file), 'utf8'))
    const count = Object.values(counts).reduce((sum, n) => sum + n, 0)
    files[file] = count
    total += count
    const known = Object.hasOwn(baseline.files, file)
    const limit = migrated.has(file) || !known ? 0 : baseline.files[file]
    if (!Number.isSafeInteger(limit) || limit < 0) throw new Error('Invalid baseline: ' + file)
    if (count <= limit || (write && !migrated.has(file))) continue
    const reason = migrated.has(file) ? 'migrated' : known ? 'increase' : 'new'
    console.error(file + ' [' + reason + '] ' + limit + ' -> ' + count + ' (+' + (count - limit) + ')', counts)
    violations++
  }
  if (violations) {
    console.error('UI migration check failed for ' + violations + ' file(s). Baseline unchanged.')
    process.exitCode = 1
    return
  }
  if (write) {
    fs.writeFileSync(baselinePath, JSON.stringify({ migratedFiles: [...migrated].sort(), files }, null, 2) + '\n')
  }
  console.log('UI migration ' + (write ? 'baseline written' : 'check passed') +
    ': ' + Object.keys(files).length + ' files, ' + total + ' legacy occurrences, ' + migrated.size + ' migrated.')
}

if (require.main === module) main(process.argv.slice(2))
module.exports = { scan }

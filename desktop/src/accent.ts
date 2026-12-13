export const DEFAULT_ACCENT = '#2563eb'

export function normalizeAccent(value: unknown): string | null {
  return typeof value === 'string' && /^#[0-9a-f]{6}$/i.test(value) ? value.toLowerCase() : null
}

function luminance(rgb: number[]) {
  const [r, g, b] = rgb.map(channel => {
    const c = channel / 255
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

// Keep the selected hue while making even white, black and neon picks readable.
function tone(rgb: number[], target: number, towardWhite: boolean) {
  for (let step = 0; step <= 100; step++) {
    const mixed = rgb.map(c => Math.round(c + ((towardWhite ? 255 : 0) - c) * step / 100))
    const lightness = luminance(mixed)
    if (towardWhite ? lightness >= target : lightness <= target) {
      return '#' + mixed.map(c => c.toString(16).padStart(2, '0')).join('')
    }
  }
  return towardWhite ? '#ffffff' : '#000000'
}

export function accentTones(hex: string) {
  const rgb = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16))
  return {
    '--chosen-color': hex,
    '--chosen-fill': tone(rgb, 0.175, false),
    '--chosen-ink': tone(rgb, 0.115, false),
    '--chosen-light': tone(rgb, 0.55, true),
  }
}

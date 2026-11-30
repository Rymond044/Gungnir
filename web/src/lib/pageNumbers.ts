export const PAGE_SIZES = [10, 25, 50, 100] as const

export function pageNumbers(page: number, pages: number): (number | 'gap')[] {
  const shown = new Set([1, pages, page - 1, page, page + 1])
  if (page <= 3) [2, 3, 4].forEach((p) => shown.add(p))
  if (page >= pages - 2) [pages - 3, pages - 2, pages - 1].forEach((p) => shown.add(p))
  const result: (number | 'gap')[] = []
  for (const p of [...shown].filter((p) => p >= 1 && p <= pages).sort((a, b) => a - b)) {
    const previous = result[result.length - 1]
    if (typeof previous === 'number' && p > previous + 1) result.push('gap')
    result.push(p)
  }
  return result
}

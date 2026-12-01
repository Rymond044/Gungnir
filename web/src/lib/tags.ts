// Numbered tags over a graph, one per stretch of the audit or per group of
// stretches too close to tell apart (ADR 0056).

import type { Mark } from '../components/Chart'

// Marks closer than this share of the width share one tag.
const TAG_SHARE = 0.03

/** A number over the plot: one mark, or marks too close to tell apart. */
export interface Tag {
  key: string
  /** Every mark represented by this tag, earliest first. */
  keys: string[]
  at: number
  label: string
  tone: Mark['tone']
  title: string
  row: number
  /** Near the right edge a tag ends at its mark instead of starting there. */
  end: boolean
}

/**
 * Tags of the marks: marks closer than a tag's width join one tag that shows
 * their count, so a week of stretches
 * reads as a row of groups, not a column of numbers. A tag goes to the first
 * row where it keeps clear of the last one.
 */
export function tagsOf(marks: Mark[], since: number, until: number, plotWidth = 1000): Tag[] {
  const share = (m: Mark) => (Math.max(since, m.from) - since) / (until - since)
  const groups: Mark[][] = []
  const latest = new Map<Mark['tone'], Mark[]>()
  for (const m of [...marks].sort((a, b) => a.from - b.from)) {
    const previous = latest.get(m.tone)
    const group = previous && share(m) - share(previous[0]) < TAG_SHARE ? previous : undefined
    if (group) group.push(m)
    else {
      const next = [m]
      groups.push(next)
      latest.set(m.tone, next)
    }
  }
  const last: number[] = []
  return groups.map((g) => {
    const at = share(g[0])
    const many = g.length > 1
    const label = many ? `${g.length} аном.` : g[0].label
    const width = Math.max(TAG_SHARE, (label.length * 7 + 12) / Math.max(1, plotWidth))
    const end = at + width > 1
    const left = end ? at - width : at
    let row = last.findIndex((x) => left >= x)
    if (row === -1) row = last.length
    last[row] = left + width
    const tone = g[0].tone
    return {
      key: g[0].key,
      keys: g.map((m) => m.key),
      at: g[0].from,
      label,
      tone,
      title: many ? `${g.length} аномалий: ${g.map((m) => m.label).join(', ')}` : g[0].title,
      row,
      end,
    }
  })
}

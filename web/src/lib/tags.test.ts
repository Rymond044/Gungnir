import { expect, it } from 'vitest'
import type { Mark } from '../components/Chart'
import { tagsOf } from './tags'

const HOUR = 3600_000
const mark = (n: number, at: number, tone: Mark['tone'] = 'gray'): Mark => ({
  key: `k${n}`,
  from: at,
  to: at + 60_000,
  label: String(n),
  tone,
  title: `эпизод ${n}`,
})

it('joins marks too close to tell apart into one tag that names them', () => {
  // A week: three stretches within a few minutes, one a day later.
  const week = 7 * 24 * HOUR
  const marks = [mark(1, 0), mark(2, 120_000), mark(3, 300_000), mark(4, 24 * HOUR)]
  const [group, alone] = tagsOf(marks, 0, week)
  expect(group).toMatchObject({ key: 'k1', keys: ['k1', 'k2', 'k3'], label: '3 аном.', tone: 'gray', row: 0 })
  expect(alone).toMatchObject({ key: 'k4', keys: ['k4'], label: '4', row: 0, end: false })
  // A group at the right edge ends at its mark, inside the graph.
  const [last] = tagsOf([mark(5, week - HOUR), mark(6, week - HOUR / 2)], 0, week)
  expect(last.end).toBe(true)
})

it('keeps marks apart when the graph is wide enough to show each', () => {
  const marks = [mark(1, 0), mark(2, 10 * 60_000)]
  expect(tagsOf(marks, 0, HOUR).map((t) => t.label)).toEqual(['1', '2'])
})

it('never merges different impact colours even at the same time', () => {
  const tags = tagsOf([mark(1, 0), mark(2, 0, 'red'), mark(3, 0, 'green'), mark(4, 1000)], 0, HOUR)
  expect(tags.map((t) => t.keys)).toEqual([['k1', 'k4'], ['k2'], ['k3']])
  expect(tags.map((t) => t.tone)).toEqual(['gray', 'red', 'green'])
})

it('places long record numbers on separate rows on a narrow graph', () => {
  const first = { ...mark(1, 0), label: '30500' }
  const next = { ...mark(2, 4 * 60_000), label: '30501' }
  const tags = tagsOf([first, next], 0, HOUR, 240)
  expect(tags.map((t) => t.row)).toEqual([0, 1])
})

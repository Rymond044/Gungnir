import { expect, it } from 'vitest'
import type { Audit, ExplainedStretch, RecordItem } from '../api/types'
import { journalEntries } from './journal'

const record = (id: string, start: number): RecordItem => ({
  type: 'record',
  id,
  start,
  signal: 'cpu.user_ratio',
  entity: 'host',
  kind: 'anomaly',
  detector: 'robust.mad',
  direction: 'up',
})
const main = record('1', 100)
const also = record('2', 120)
const explained: ExplainedStretch = {
  kind: 'explained',
  lane: 'cpu',
  start: 100,
  end: 150,
  harm: true,
  expected: false,
  cause: 'cpu_hog',
  culprit: 'worker.service',
  device: null,
  filesystem: null,
  confidence: 0.8,
  bursts: [[100, 150]],
  records: ['1'],
  impact: [],
  also: [also],
  processes: [],
  actions: [],
  hypothesis: {
    cause: 'cpu_hog',
    culprit: 'worker.service',
    device: null,
    filesystem: null,
    confidence: 0.8,
    support: 0.8,
    expected: false,
    leading_at: 100,
    rule: { source: 'test', grade: 'documented' },
    symptoms: [],
  },
}
const audit: Audit = { since: '', until: '', data_since: null, records: [main, also], stretches: [explained] }

it('keeps individual records chronological without lending confidence or harm to accompanying evidence', () => {
  const [accompanying, cause] = journalEntries(audit)
  expect(accompanying.record.id).toBe('2')
  expect(accompanying.explanation).toBeNull()
  expect(accompanying.tone).toBe('gray')
  expect(cause.record.id).toBe('1')
  expect(cause.explanation?.confidence).toBe(0.8)
  expect(cause.tone).toBe('red')
})

it('keeps impact red even when an expected workload explains the record', () => {
  const [entry] = journalEntries({
    ...audit,
    stretches: [],
    records: [{ ...main, expected: true, kind: 'impact' }],
  })
  expect(entry.tone).toBe('red')
})

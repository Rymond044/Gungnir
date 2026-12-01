import type { Audit, Lane, RecordItem, Stretch } from '../api/types'
import { causeNames, named, signalNames } from './names'

export interface JournalEntry {
  record: RecordItem
  lane: Lane
  tone: 'red' | 'gray' | 'green'
  explanation: Extract<Stretch, { kind: 'explained' }> | null
  harmfulEpisode: boolean
  search: string
}

export function journalEntries(audit: Audit | undefined): JournalEntry[] {
  if (!audit) return []
  const byRecord = new Map<string, Stretch[]>()
  for (const stretch of audit.stretches) {
    const ids =
      stretch.kind === 'explained'
        ? [...stretch.records, ...stretch.also.map((r) => r.id)]
        : stretch.records.map((r) => r.id)
    for (const id of new Set(ids)) byRecord.set(id, [...(byRecord.get(id) ?? []), stretch])
  }
  return audit.records
    .map((record): JournalEntry => {
      const matches = byRecord.get(record.id) ?? []
      const explanations = matches.filter(
        (s): s is Extract<Stretch, { kind: 'explained' }> =>
          s.kind === 'explained' && s.records.includes(record.id),
      )
      const explanation = explanations.sort((a, b) => b.confidence - a.confidence)[0] ?? null
      const harmfulEpisode = matches.some((s) => s.harm)
      const harm = record.kind === 'impact' || explanations.some((s) => s.harm)
      const expected = record.expected || matches.some((s) => s.kind === 'expected') || explanation?.expected
      const lane = matches[0]?.lane ?? resourceLane(record.signal)
      return {
        record,
        lane,
        explanation,
        harmfulEpisode,
        tone: harm ? 'red' : expected ? 'green' : 'gray',
        search: [
          record.id,
          record.signal,
          named(signalNames, record.signal),
          record.entity,
          explanation ? named(causeNames, explanation.cause) : '',
          explanation?.culprit ?? '',
          ...matches.flatMap((s) =>
            s.processes.flatMap((p) => [p.unit ?? '', p.leader ?? '', ...p.names.map(([name]) => name)]),
          ),
        ]
          .join(' ')
          .toLowerCase(),
      }
    })
    .sort((a, b) => b.record.start - a.record.start || Number(b.record.id) - Number(a.record.id))
}

function resourceLane(signal: string): Lane {
  if (/^(cpu|proc|power)\.|^cgroup\.(cpu|pids)/.test(signal)) return 'cpu'
  if (/^(mem|memory|swap)\.|^cgroup\.(memory|mem)/.test(signal)) return 'memory'
  if (/^(disk|fs|filesystem)\.|^cgroup\.io/.test(signal)) return 'disk'
  return 'other'
}

export function impactText(entry: JournalEntry): string {
  if (entry.record.kind === 'impact') return 'мешало другим'
  if (entry.tone === 'red') return 'связано с вредом'
  if (entry.harmfulEpisode) return 'сопутствующая аномалия'
  if (entry.tone === 'green') return 'ожидаемое поведение'
  return 'вред не подтверждён'
}

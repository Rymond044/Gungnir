import { useCallback, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Link, useParams, useSearchParams } from 'react-router'
import { useAudit, useOverview } from '../api/hooks'
import type { Lane } from '../api/types'
import Pagination from '../components/Pagination'
import RangePicker from '../components/RangePicker'
import SignalChart, { type SeriesSpec } from '../components/SignalChart'
import { NamedLink, Chip, Empty, Failure, Loading, Panel, Segmented } from '../components/ui'
import type { Mark } from '../components/Chart'
import ui from '../components/ui.module.css'
import { confidence, dayClock, formatBytes, formatValue } from '../lib/format'
import { useShownInterval } from '../lib/interval'
import { impactText, journalEntries, type JournalEntry } from '../lib/journal'
import { causeNames, detectorName, named, signalNames } from '../lib/names'
import { entityName } from '../lib/entity'
import { usedFrom } from '../lib/norm'
import { metricLink } from '../lib/records'
import { useClientPage } from '../lib/pagination'
import { useNow } from '../lib/useNow'
import styles from './Audit.module.css'

const LANES = [
  { lane: 'cpu', title: 'CPU' },
  { lane: 'memory', title: 'Память' },
  { lane: 'disk', title: 'Диск' },
] as const
const LANE_WORDS: Record<Lane, string> = { cpu: 'CPU', memory: 'память', disk: 'диск', other: 'прочее' }
type Selection = { keys: string[]; x: number; y: number }

export default function Audit() {
  const { host = '' } = useParams()
  const [params, setParams] = useSearchParams()
  const now = useNow()
  const shown = useShownInterval('1h', now)
  const overview = useOverview(host)
  const audit = useAudit(host, shown.interval, shown.live)
  const offset = overview.data?.host.utc_offset_s ?? null
  const [hovered, setHovered] = useState<string | null>(null)
  const [selection, setSelection] = useState<Selection | null>(null)
  const closeSelection = useCallback(() => setSelection(null), [])
  const lane = params.get('lane') ?? 'all'
  const harmOnly = params.get('harm') === '1'
  const query = params.get('q') ?? params.get('entity') ?? ''
  const signal = params.get('signal') ?? ''
  const detector = params.get('detector') ?? 'any'
  const show = params.get('show') ?? 'all'
  const kind = params.get('kind') ?? 'any'
  const set = (key: string, value: string | null) => {
    const next = new URLSearchParams(params)
    if (key === 'q') next.delete('entity')
    next.delete('record')
    if (value) next.set(key, value)
    else next.delete(key)
    setSelection(null)
    setParams(next, { replace: true })
  }
  const all = journalEntries(audit.data)
  const picked = all.filter(
    (e) =>
      (lane === 'all' || e.lane === lane) &&
      (!harmOnly || e.tone === 'red') &&
      (!signal || e.record.signal === signal) &&
      (detector === 'any' ||
        (detector === 'robust' ? e.record.detector.startsWith('robust.') : e.record.detector === detector)) &&
      (show !== 'open' || e.record.end == null) &&
      (kind === 'any' || e.record.kind === kind) &&
      (!query.trim() || e.search.includes(query.trim().toLowerCase())),
  )
  const page = useClientPage(
    picked,
    `${lane}:${harmOnly}:${query}:${signal}:${detector}:${kind}:${show}:${shown.range}:${params.get('since')}:${params.get('until')}`,
  )
  const first = audit.data?.data_since ? Date.parse(audit.data.data_since) : null
  const span = {
    since: new Date(Math.max(Date.parse(shown.interval.since), first ?? 0)).toISOString(),
    until: shown.interval.until,
  }
  const selected = selection ? picked.filter((e) => selection.keys.includes(e.record.id)) : []
  const signals = [...new Set(all.map((e) => e.record.signal))].sort()
  const target = params.get('record')
  const targetIndex = target ? picked.findIndex((e) => e.record.id === target) : -1
  const targetPage = targetIndex >= 0 ? Math.floor(targetIndex / page.props.size) + 1 : null
  const changePage = page.props.onPage
  useEffect(() => {
    if (targetPage !== null) changePage(targetPage)
  }, [targetPage, changePage])
  useEffect(() => {
    if (target && page.rows.some((e) => e.record.id === target))
      document.getElementById(`record-${target}`)?.scrollIntoView({ block: 'center' })
  }, [target, page.rows])
  return (
    <div className={ui.page}>
      <div className={ui.head}>
        <h1>Журнал аномалий</h1>
        <span className="muted">что было необычным, как это объясняется и мешало ли другим</span>
      </div>
      <div className={styles.filters}>
        <RangePicker shown={shown} offset={offset} now={now} ranges={['15m', '1h', '6h', '24h', '7d']} />
        {audit.isFetching && <span className="muted">считаю…</span>}
      </div>
      {overview.data && (
        <Panel>
          <div className={styles.lanes}>
            {LANES.map(({ lane: l, title }) => {
              const g = LANE_SERIES[l](overview.data.devices[0] ?? '', overview.data.memory_bytes)
              const marks: Mark[] = picked
                .filter((e) => e.lane === l)
                .map((e) => ({
                  key: e.record.id,
                  from: e.record.start * 1000,
                  to: e.record.end == null ? now : e.record.end * 1000,
                  label: e.record.id,
                  tone: e.tone,
                  title: recordTitle(e),
                  lit: hovered === e.record.id,
                }))
              return (
                <div key={l} className={styles.lane}>
                  <NamedLink
                    to={metricLink(host, g.series, shown.live && shown.range ? { range: shown.range } : span)}
                    nameClassName={styles.laneTitle}
                    label="График"
                  >
                    {title}
                  </NamedLink>
                  <SignalChart
                    host={host}
                    series={g.series}
                    interval={span}
                    offsetS={offset}
                    format={g.format}
                    normOf={g.normOf}
                    height={70}
                    ceiling={g.ceiling}
                    minMax={g.minMax}
                    onSelect={shown.setSpan}
                    live={shown.live}
                    marks={marks}
                    withLimits={false}
                    onMark={setHovered}
                    onMarkClick={(keys, position) => setSelection({ keys, ...position })}
                  />
                </div>
              )
            })}
            <div className={styles.legend}>
              <span>
                Нажмите на номер, чтобы выбрать аномалию. Близкие отметки объединяются только по одному цвету.
              </span>
              <span>
                <i className={`${styles.swatch} ${styles.red}`} />
                мешало другим
              </span>
              <span>
                <i className={`${styles.swatch} ${styles.plain}`} />
                вред не подтверждён
              </span>
              <span>
                <i className={`${styles.swatch} ${styles.green}`} />
                ожидаемое поведение
              </span>
            </div>
          </div>
        </Panel>
      )}
      <Panel>
        <div className={styles.filters}>
          <input
            type="search"
            aria-label="Поиск по программе, группе или сигналу"
            placeholder="Программа, группа или сигнал"
            value={query}
            onChange={(e) => set('q', e.target.value)}
          />
          <Segmented
            label="Ресурс"
            options={[
              { value: 'all', label: 'Все' },
              ...LANES.map((l) => ({ value: l.lane, label: l.title })),
              { value: 'other', label: 'Прочее' },
            ]}
            value={lane}
            onChange={(v) => set('lane', v === 'all' ? null : v)}
          />
          <label className={styles.toggle}>
            <input
              type="checkbox"
              checked={harmOnly}
              onChange={(e) => set('harm', e.target.checked ? '1' : null)}
            />
            только то, что мешало
          </label>
          <label>
            Сигнал{' '}
            <select aria-label="Сигнал" value={signal} onChange={(e) => set('signal', e.target.value)}>
              <option value="">Любой</option>
              {signals.map((s) => (
                <option key={s} value={s}>
                  {named(signalNames, s)}
                </option>
              ))}
            </select>
          </label>
          <label>
            Детектор{' '}
            <select
              aria-label="Детектор"
              value={detector}
              onChange={(e) => set('detector', e.target.value === 'any' ? null : e.target.value)}
            >
              {['any', 'robust', 'growth', 'threshold', 'impact', 'iforest'].map((d) => (
                <option key={d} value={d}>
                  {d === 'any' ? 'Любой' : detectorName(d === 'robust' ? 'robust.mad' : d)}
                </option>
              ))}
            </select>
          </label>
          <label className={styles.toggle}>
            <input
              type="checkbox"
              checked={show === 'open'}
              onChange={(e) => set('show', e.target.checked ? 'open' : null)}
            />
            только открытые
          </label>
          {kind !== 'any' && (
            <button type="button" onClick={() => set('kind', null)}>
              Все виды записей
            </button>
          )}
        </div>
        {audit.isPending ? (
          <Loading />
        ) : audit.isError ? (
          <Failure error={audit.error} />
        ) : picked.length === 0 ? (
          <Empty>Под выбранные условия записей нет.</Empty>
        ) : (
          <>
            <div className={styles.entries}>
              {page.rows.map((entry) => (
                <Entry
                  key={entry.record.id}
                  entry={entry}
                  host={host}
                  offset={offset}
                  now={now}
                  lit={hovered === entry.record.id || target === entry.record.id}
                  onHover={setHovered}
                />
              ))}
            </div>
            <Pagination {...page.props} name="Страницы аномалий" />
          </>
        )}
      </Panel>
      {selection && selected.length > 0 && (
        <MarkerPopup
          key={`${selection.keys.join(',')}:${selection.x}:${selection.y}`}
          entries={selected}
          selection={selection}
          host={host}
          offset={offset}
          now={now}
          onClose={closeSelection}
        />
      )}
    </div>
  )
}

function recordTitle(e: JournalEntry): string {
  return `${named(signalNames, e.record.signal)}: ${e.record.direction === 'down' ? 'снижение' : 'рост'}`
}

function Entry({
  entry: e,
  host,
  offset,
  now,
  lit,
  onHover,
}: {
  entry: JournalEntry
  host: string
  offset: number | null
  now: number
  lit?: boolean
  onHover?: (id: string | null) => void
}) {
  const r = e.record
  return (
    <Link
      id={onHover ? `record-${r.id}` : undefined}
      to={`/hosts/${host}/anomalies/${r.id}`}
      className={`${styles.entry} ${styles[`entry_${e.tone}`]} ${lit ? styles.entryLit : ''}`}
      onMouseEnter={() => onHover?.(r.id)}
      onMouseLeave={() => onHover?.(null)}
    >
      <div className={styles.entryHead}>
        <b>№{r.id}</b>
        <span>{recordTitle(e)}</span>
        <Chip tone={e.tone === 'gray' ? 'plain' : e.tone}>{impactText(e)}</Chip>
      </div>
      <div className={styles.entryBody}>
        <span>{entityName(r.entity)}</span>
        {e.explanation && (
          <span>
            {named(causeNames, e.explanation.cause)} · уверенность {confidence(e.explanation.confidence)}
          </span>
        )}
        {(r.preliminary || e.explanation?.hypothesis.preliminary) && (
          <span className={styles.preliminary}>
            {e.explanation?.hypothesis.preliminary
              ? 'есть свидетельства по предварительной норме'
              : 'предварительная норма'}
          </span>
        )}
      </div>
      <div className={styles.entryTime}>
        {dayClock(r.start * 1000, offset, now)} —{' '}
        {r.end == null ? 'идёт сейчас' : dayClock(r.end * 1000, offset, now)} · {LANE_WORDS[e.lane]}
      </div>
    </Link>
  )
}

function MarkerPopup({
  entries,
  selection,
  host,
  offset,
  now,
  onClose,
}: {
  entries: JournalEntry[]
  selection: Selection
  host: string
  offset: number | null
  now: number
  onClose: () => void
}) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const box = ref.current!
    const bounds = box.getBoundingClientRect()
    box.style.left = `${Math.max(8, Math.min(selection.x + 8, document.documentElement.clientWidth - bounds.width - 8))}px`
    box.style.top = `${Math.max(8, Math.min(selection.y + 8, document.documentElement.clientHeight - bounds.height - 8))}px`
    box.querySelector<HTMLAnchorElement>('a')?.focus({ preventScroll: true })
    const outside = (e: PointerEvent) => {
      if (!box.contains(e.target as Node)) onClose()
    }
    const key = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        onClose()
      }
    }
    document.addEventListener('pointerdown', outside)
    document.addEventListener('keydown', key)
    window.addEventListener('resize', onClose)
    return () => {
      document.removeEventListener('pointerdown', outside)
      document.removeEventListener('keydown', key)
      window.removeEventListener('resize', onClose)
      previous?.focus({ preventScroll: true })
    }
  }, [selection.x, selection.y, onClose])
  return createPortal(
    <div
      ref={ref}
      role="dialog"
      aria-label="Аномалии на графике"
      className={styles.popup}
      style={{ left: selection.x, top: selection.y }}
    >
      <div className={styles.popupHead}>
        <b>Аномалии · {entries.length}</b>
        <button type="button" aria-label="Закрыть список аномалий" onClick={onClose}>
          ×
        </button>
      </div>
      <div className={styles.popupEntries}>
        {entries.map((entry) => (
          <Entry key={entry.record.id} entry={entry} host={host} offset={offset} now={now} />
        ))}
      </div>
    </div>,
    document.body,
  )
}

const LANE_SERIES: Record<Exclude<Lane, 'other'>, (device: string, memory: number | null) => Graph> = {
  cpu: () => ({
    series: [
      { signal: 'cpu.user_ratio', name: 'user', color: 'var(--ink)' },
      { signal: 'cpu.system_ratio', name: 'system', color: 'var(--blue)' },
    ],
    normOf: { signal: 'cpu.user_ratio' },
    format: (v) => formatValue('cpu.user_ratio', v),
    ceiling: 1,
    minMax: 0.05,
  }),
  memory: (_, memory) => {
    const mirror = usedFrom('mem.available_bytes', memory)
    return {
      series: [{ signal: 'mem.available_bytes', name: 'использовано', color: 'var(--ink)', mirror }],
      normOf: { signal: 'mem.available_bytes', mirror },
      format: formatBytes,
      ceiling: memory ?? undefined,
    }
  },
  disk: (device) => ({
    series: [{ signal: 'disk.util_ratio', entity: device, name: 'занят', color: 'var(--ink)' }],
    normOf: { signal: 'disk.util_ratio', entity: device },
    format: (v) => formatValue('disk.util_ratio', v),
    ceiling: 1,
    minMax: 0.05,
  }),
}

interface Graph {
  series: SeriesSpec[]
  normOf: { signal: string; entity?: string; mirror?: number }
  format: (v: number) => string
  ceiling?: number
  minMax?: number
}

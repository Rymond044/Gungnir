import type { Command, ExplainedStretch, OpenStretch, Stretch, Lane } from '../api/types'
import Entity from '../components/Entity'
import Evidence from '../components/Evidence'
import Hypothesis, { Actions } from '../components/Hypothesis'
import { NamedLink, Chip, Key, Source } from '../components/ui'
import { confidence, dayClock, formatBytes, formatNumber, formatValue } from '../lib/format'
import { folded } from '../lib/audit'
import { causeNames, classNames, named, signalNames, symptomNames } from '../lib/names'
import { entityName } from '../lib/entity'
import SignalChart from '../components/SignalChart'
import { usedFrom } from '../lib/norm'
import styles from './Audit.module.css'
const LANE_WORDS = { cpu: 'CPU', memory: 'память', disk: 'диск', other: 'прочее' }
const MARGIN_MS = 120_000
function toneOf(s: Stretch): 'red' | 'green' | 'plain' {
  return s.harm ? 'red' : s.kind === 'expected' || (s.kind === 'explained' && s.expected) ? 'green' : 'plain'
}
function titleOf(s: Stretch): string {
  if (s.kind === 'explained') return named(causeNames, s.cause)
  if (s.kind === 'expected') return `Ожидаемое поведение: ${LANE_WORDS[s.lane]}`
  if (s.kind === 'activity') return `Активность программы: ${LANE_WORDS[s.lane]}`
  return `Не объяснено: ${LANE_WORDS[s.lane]}`
}

function certainty(c: number): string {
  return c >= 0.7 ? 'уверенно' : c >= 0.5 ? 'вероятно' : 'предположительно'
}

export default function AuditDetails({
  id,
  n,
  s,
  host,
  offset,
  now,
  memory,
  lit,
  onHover,
}: {
  id: string
  n: number
  s: Stretch
  host: string
  offset: number | null
  now: number
  memory: number | null
  lit: boolean
  onHover: (id: string | null) => void
}) {
  const tone = toneOf(s)
  return (
    <article
      id={id}
      className={`${styles.card} ${styles[`card_${tone}`]} ${lit ? styles.cardLit : ''}`}
      onMouseEnter={() => onHover(id)}
      onMouseLeave={() => onHover(null)}
    >
      <header className={styles.cardHead}>
        <span className={`${styles.badge} ${styles[tone]}`} title="номер аномалии">
          {n}
        </span>
        <span className={styles.when}>
          {dayClock(s.start * 1000, offset, now)} —{' '}
          {s.end === null ? <b>идёт сейчас</b> : dayClock(s.end * 1000, offset, now)}
        </span>
        <Chip>{LANE_WORDS[s.lane]}</Chip>
        <Chip tone={tone}>{s.harm ? 'мешало' : tone === 'green' ? 'ожидаемо' : 'без вреда'}</Chip>
        <span className={styles.cardTitle}>
          {s.kind === 'explained' ? (
            <>
              <NamedLink to={`/hosts/${host}/knowledge/${s.cause}`} label="О причине">
                {titleOf(s)}
              </NamedLink>{' '}
              <Key>{s.cause}</Key>
            </>
          ) : (
            titleOf(s)
          )}
        </span>
        {s.kind === 'explained' && (
          <span className={styles.certainty} title="уверенность механизма вывода">
            {s.hypothesis.preliminary && (
              <Chip tone="ochre">есть свидетельства по предварительной норме</Chip>
            )}
            {certainty(s.confidence)} <span className={styles.number}>{confidence(s.confidence)}</span>
          </span>
        )}
      </header>
      {s.kind === 'explained' ? (
        <Explained s={s} host={host} offset={offset} now={now} memory={memory} />
      ) : (
        <Open s={s} host={host} offset={offset} now={now} memory={memory} />
      )}
    </article>
  )
}

function Explained({
  s,
  host,
  offset,
  now,
  memory,
}: {
  s: ExplainedStretch
  host: string
  offset: number | null
  now: number
  memory: number | null
}) {
  const leading = s.hypothesis.symptoms.find((x) => x.leading && x.evidence?.type === 'record')?.evidence
  return (
    <>
      <Row label="Кто">
        {s.culprit ? (
          <Entity entity={s.culprit} />
        ) : (
          <span className="muted">виновник не назван: причина на хосте</span>
        )}
        {s.device && <span className="mono"> · {s.device}</span>}
        <Commands commands={s.processes} lane={s.lane} />
      </Row>
      {leading && leading.type === 'record' && (
        <StretchChart
          host={host}
          signal={leading.signal}
          entity={leading.entity}
          s={s}
          bursts={s.bursts}
          offset={offset}
          now={now}
          memory={memory}
        />
      )}
      <Row label="Мешало ли">
        {s.harm ? (
          <span>
            {s.impact.map((item, i) => (
              <span key={i}>
                {i > 0 && '; '}
                <Evidence item={item} host={host} offset={offset} withName />
              </span>
            ))}
          </span>
        ) : (
          <span className="muted">никому не мешало: программы не ждали ресурса дольше обычного</span>
        )}
      </Row>
      {s.harm && s.actions.length > 0 && (
        <Row label="Что делать">
          <Actions actions={s.actions} title="" />
        </Row>
      )}
      {s.also.length > 0 && (
        <Row label="Заодно на хосте">
          <span>
            {s.also.map((r, i) => (
              <span key={r.id}>
                {i > 0 && '; '}
                <Evidence item={r} host={host} offset={offset} withName />
              </span>
            ))}
          </span>
        </Row>
      )}
      <details className={styles.why}>
        <summary>Почему механизм вывода так решил</summary>
        <Hypothesis h={{ ...s.hypothesis, actions: [] }} host={host} offset={offset} withActions={false} />
      </details>
    </>
  )
}

function Open({
  s,
  host,
  offset,
  now,
  memory,
}: {
  s: OpenStretch
  host: string
  offset: number | null
  now: number
  memory: number | null
}) {
  // The record to draw: impact first, then the most unusual.
  const main = [...s.records].sort(
    (a, b) => Number(b.kind === 'impact') - Number(a.kind === 'impact') || (b.score ?? 0) - (a.score ?? 0),
  )[0]
  const hurtBy = s.records.filter((r) => r.kind === 'impact')
  return (
    <>
      <Row label="Кто">
        {s.actor && (
          <span>
            <Entity entity={s.actor} />{' '}
            <span className="muted">— её собственное потребление было выше обычного</span>
          </span>
        )}
        {s.processes.length === 0 && s.groups.length === 0 ? (
          <span className="muted">
            {s.lane === 'disk'
              ? 'по процессам ввод-вывод не виден без привилегий; группы — в записях ниже'
              : 'снимков процессов за это время нет'}
          </span>
        ) : (
          <>
            <Commands commands={s.processes} lane={s.lane} />
            {s.groups.length > 0 && (
              <span className={styles.groups}>
                группы:{' '}
                {s.groups.map((g, i) => (
                  <span key={g.group}>
                    {i > 0 && ', '}
                    <Entity entity={g.group} />
                  </span>
                ))}
              </span>
            )}
          </>
        )}
        {s.kind === 'expected' && s.workload_class && (
          <span className="muted">класс нагрузки: {named(classNames, s.workload_class)}</span>
        )}
      </Row>
      {main && (
        <StretchChart
          host={host}
          signal={main.signal}
          entity={main.entity}
          s={s}
          bursts={s.records.map((r) => [r.start, r.end ?? null])}
          offset={offset}
          now={now}
          memory={memory}
        />
      )}
      <Row label="Что необычно">
        <span>
          {s.records.map((r, i) => (
            <span key={r.id}>
              {i > 0 && '; '}
              <Evidence item={r} host={host} offset={offset} withName />
            </span>
          ))}
          {s.events.map((e, i) => (
            <span key={i}>
              {'; '}
              <Evidence item={e} host={host} offset={offset} withName />
            </span>
          ))}
        </span>
      </Row>
      <Row label="Мешало ли">
        {s.harm ? (
          <span>
            {hurtBy.length > 0
              ? `записи вреда: ${hurtBy.map((r) => named(signalNames, r.signal)).join(', ')}`
              : 'программы ждали ресурса дольше обычного'}
          </span>
        ) : s.waiting ? (
          <span className="muted">ожидание ресурса выше обычного, но ниже порога вреда</span>
        ) : (
          <span className="muted">никому не мешало</span>
        )}
      </Row>
      {s.advice.length > 0 && (
        <Row label="Что проверить">
          {s.advice.map((a, i) => (
            <span key={i} className={styles.advice}>
              {a.text}
              <Source source={a.source} />
            </span>
          ))}
        </Row>
      )}
      {s.near && (
        <details className={styles.why}>
          <summary>
            Ближе всего: {named(causeNames, s.near.cause)} — {nearReason(s.near)}
          </summary>
          <Hypothesis h={{ ...s.near, actions: [] }} host={host} offset={offset} withActions={false} />
        </details>
      )}
    </>
  )
}

function nearReason(h: NonNullable<OpenStretch['near']>): string {
  const missing = h.symptoms
    .filter((x) => x.status === 'missing' && x.strength === 'characteristic' && !x.impact)
    .map((x) => symptomNames(x.kind, x.names))
  switch (h.reason) {
    case 'characteristic missing':
      return `не хватило обязательного симптома: ${missing.join(', ')}`
    case 'contradicted':
      return 'нашёлся противоречащий симптом'
    case 'only impact':
      return 'виден только вред, без признаков самой причины'
    case 'no impact':
      return 'без ведущего симптома и без вреда'
    case 'below cut-off':
      return `уверенность ${confidence(h.confidence)} ниже порога`
    default:
      return h.reason
  }
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className={styles.row}>
      <span className={styles.rowLabel}>{label}</span>
      <div className={styles.rowBody}>{children}</div>
    </div>
  )
}

/** The commands behind a stretch, with bars of their share. */
function Commands({ commands: raw, lane }: { commands: Command[]; lane: Lane }) {
  if (raw.length === 0) return null
  const byMemory = lane === 'memory'
  const commands = folded(raw, byMemory)
  const amount = (c: Command) => (byMemory ? c.rss_bytes : c.cores)
  const most = Math.max(...commands.map(amount), 1e-9)
  return (
    <div className={styles.commands}>
      {commands.map((c, i) => {
        const [top] = c.names
        const names = c.names.map(([n, k]) => (k > 1 ? `${n} ×${k}` : n)).join(', ')
        return (
          <div key={i} className={styles.command}>
            <span className={styles.commandName} title={c.pgid ? `группа процессов ${c.pgid}` : undefined}>
              {c.leader && c.leader !== top[0] ? (
                <>
                  <b>{c.leader}</b> → {names}
                </>
              ) : (
                <b>{names}</b>
              )}
              {c.unit && <span className="muted"> · {entityName(c.unit)}</span>}
            </span>
            <span className={styles.commandBar}>
              <span style={{ width: `${(amount(c) / most) * 100}%` }} />
            </span>
            <span className={styles.commandValue}>
              {byMemory ? formatBytes(c.rss_bytes) : `${formatNumber(c.cores)} ядра`}
            </span>
          </div>
        )
      })}
    </div>
  )
}

function StretchChart({
  host,
  signal,
  entity,
  s,
  bursts,
  offset,
  now,
  memory,
}: {
  host: string
  signal: string
  entity: string
  s: Stretch
  bursts: [number, number | null][]
  offset: number | null
  now: number
  memory: number | null
}) {
  const end = s.end === null ? now : s.end * 1000
  // As much before and after as the stretch itself lasts, at least two minutes.
  const pad = Math.max(MARGIN_MS, end - s.start * 1000)
  const until = Math.min(now, end + pad)
  const since = s.start * 1000 - pad
  const mirror = usedFrom(signal, memory)
  return (
    <div className={styles.chart}>
      <SignalChart
        host={host}
        series={[
          {
            signal,
            entity,
            name: mirror ? 'использовано' : named(signalNames, signal),
            color: 'var(--ink)',
            mirror,
          },
        ]}
        interval={{ since: new Date(since).toISOString(), until: new Date(until).toISOString() }}
        offsetS={offset}
        format={(v) => formatValue(signal, v)}
        normOf={{ signal, entity, mirror }}
        height={110}
        intervals={bursts.map(([a, b]) => ({
          from: a * 1000,
          to: b === null ? now : b * 1000,
          label: 'всплеск',
          impact: s.harm,
          current: true,
        }))}
        live={s.end === null}
      />
    </div>
  )
}

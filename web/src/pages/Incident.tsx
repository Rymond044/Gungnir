import Pagination from '../components/Pagination'
import { useClientPage, usePagination } from '../lib/pagination'
import { useEffect, useRef, useState } from 'react'
import { Link, useParams } from 'react-router'
import { useActions, useIncidentRecords, useDecision, useIncident, useOverview } from '../api/hooks'
import type { Incident as IncidentData, IncidentHypothesis, Proposal } from '../api/types'
import Entity from '../components/Entity'
import IncidentSteps from '../components/IncidentSteps'
import Confidence from '../components/Confidence'
import Hypothesis from '../components/Hypothesis'
import RecordChip from '../components/RecordChip'
import {
  CellText,
  RecordButton,
  NamedLink,
  Chip,
  Empty,
  Failure,
  Key,
  Loading,
  Panel,
  Source,
  type Tone,
} from '../components/ui'
import ui from '../components/ui.module.css'
import { actionStates, outcomes, sideEffectText } from '../lib/actions'
import { dayClock, duration, formatNumber, formatValue, ms, span } from '../lib/format'
import {
  actionNames,
  causeNames,
  classNames,
  likelihoodNames,
  named,
  resourceNames,
  signalNames,
} from '../lib/names'
import { useNow } from '../lib/useNow'

const STATES: Record<Proposal['state'], { label: string; tone: Tone }> = {
  proposed: { label: 'ждёт решения', tone: 'ochre' },
  confirmed: { label: 'подтверждено', tone: 'green' },
  rejected: { label: 'отклонено', tone: 'plain' },
  expired: { label: 'устарело', tone: 'plain' },
}
// Before and after the incident on the audit it opens.
const AUDIT_MARGIN_MS = 5 * 60_000

/**
 * One incident (ADR 0060): when someone was hurt, by what and by whom, what
 * the policy proposes and what the operator decided.
 */
export default function Incident() {
  const { host = '', id = '' } = useParams()
  const now = useNow()
  const overview = useOverview(host)
  const incident = useIncident(host, id)
  const offset = overview.data?.host.utc_offset_s ?? null

  if (incident.isPending) return <Loading />
  if (incident.isError) return <Failure error={incident.error} />
  const { summary: s, hypotheses } = incident.data
  const open = s.closed_at === null
  const start = ms(s.opened_at)
  const end = s.closed_at ? ms(s.closed_at) : now
  const audit = new URLSearchParams({
    since: new Date(start - AUDIT_MARGIN_MS).toISOString(),
    until: new Date(Math.min(now, end + AUDIT_MARGIN_MS)).toISOString(),
    harm: '1',
  })
  const harmful = hypotheses.filter((h) => h.harm && (!open || h.rank !== null))
  const other = hypotheses.filter((h) => !harmful.includes(h))

  return (
    <div className={ui.page}>
      <div className={ui.crumbs}>
        <Link className={ui.smallButton} to={`/hosts/${host}/incidents`}>
          Инциденты
        </Link>
        <span>/</span>
        <span>{s.id}</span>
      </div>
      <div className={ui.head}>
        <h1>Инцидент {s.id}</h1>
        {open ? (
          <Chip tone="red" dot>
            открыт
          </Chip>
        ) : (
          <Chip>закрыт</Chip>
        )}
        <span className="muted">
          {dayClock(start, offset, now)} — {open ? 'идёт сейчас' : dayClock(end, offset, now)} ·{' '}
          {duration((end - start) / 1000)}
          {s.workload_class && ` · нагрузка: ${named(classNames, s.workload_class)}`}
        </span>
        <Link
          to={`/hosts/${host}/audit?${audit}`}
          className={`${ui.button} ${ui.primary}`}
          style={{ marginLeft: 'auto' }}
        >
          Аудит этого времени
        </Link>
      </div>
      <div className={ui.head}>
        {s.cause ? (
          <>
            <b>{named(causeNames, s.cause)}</b>
            {s.culprit && <Entity entity={s.culprit} />}
            <Confidence value={s.confidence} historical={!open} />
          </>
        ) : (
          <span className="muted">{open ? 'Причина сейчас не найдена' : 'Причина не найдена'}</span>
        )}
      </div>
      {open && (
        <span className="muted" style={{ fontSize: 13 }}>
          Закроется через две минуты после того, как вред прекратится; последний вред —{' '}
          {dayClock(ms(s.last_harm_at), offset, now)}.
        </span>
      )}

      <details>
        <summary>Ход инцидента</summary>
        <IncidentSteps host={host} incident={incident.data} offset={offset} now={now} />
      </details>

      <Proposals host={host} incident={incident.data} open={open} offset={offset} now={now} />

      {incident.data.advisories?.length > 0 && (
        <Panel title="Рекомендации по ресурсам" aside="без вмешательства">
          {incident.data.advisories.map((advice, index) => (
            <div key={index} style={{ marginBottom: 10 }}>
              <b>{named(resourceNames, advice.resource ?? '')}</b>
              <p>{advice.text}</p>
              <Source source={advice.source} />
            </div>
          ))}
        </Panel>
      )}

      <Records host={host} incident={s.id} offset={offset} now={now} />

      <Panel title="Причины">
        {harmful.length === 0 ? (
          <Empty>
            Ни одна причина из базы знаний не объясняет вред; что было необычным и кто занимал ресурс — в
            аудите этого времени.
          </Empty>
        ) : (
          harmful.map((h) => (
            <Found key={h.id} h={h} host={host} offset={offset} now={now} historical={!open} />
          ))
        )}
      </Panel>

      {other.length > 0 && (
        <Panel title="Что ещё было в это время" aside="без вреда или уже не подтверждается">
          {other.map((h) => (
            <Found key={h.id} h={h} host={host} offset={offset} now={now} historical={!open} />
          ))}
        </Panel>
      )}
    </div>
  )
}

function Found({
  h,
  host,
  offset,
  now,
  historical,
}: {
  h: IncidentHypothesis
  host: string
  offset: number | null
  now: number
  historical: boolean
}) {
  return (
    <details style={{ marginBottom: 10 }}>
      <summary>
        {h.rank !== null ? `${h.rank}. ` : ''}
        <NamedLink to={`/hosts/${host}/knowledge/${h.cause}`} label="О причине">
          {named(causeNames, h.cause)}
        </NamedLink>{' '}
        {h.culprit && <Entity entity={h.culprit} />} ·{' '}
        <Confidence
          value={historical || h.rank === null ? h.peak_confidence : h.confidence}
          historical={historical || h.rank === null}
        />
        {h.harm ? (
          <>
            {' '}
            <Chip tone="red">мешало</Chip>
          </>
        ) : (
          <>
            {' '}
            <Chip>без вреда</Chip>
          </>
        )}
        {h.expected && (
          <>
            {' '}
            <Chip tone="green">ожидаемо</Chip>
          </>
        )}
        {h.rank === null && <span className="muted"> · больше не подтверждается</span>}
        <span className="muted"> · с {dayClock(ms(h.first_seen), offset, now)}</span>
      </summary>
      <div className="muted">
        Последний сохранённый разбор ({dayClock(ms(h.last_seen), offset, now)}).{' '}
        {historical || h.rank === null
          ? 'В заголовке — максимум за инцидент.'
          : 'В заголовке — текущая уверенность.'}
      </div>
      <Hypothesis h={{ ...h.tree, actions: [] }} host={host} offset={offset} withActions={false} />
    </details>
  )
}

function effectsOf(p: Proposal): string {
  return p.side_effects.length === 0
    ? 'побочных эффектов не известно'
    : p.side_effects
        .map((e) => `${sideEffectText(e.effect)} (${likelihoodNames[e.likelihood] ?? e.likelihood})`)
        .join('; ')
}

function Proposals({
  host,
  incident,
  open,
  offset,
  now,
}: {
  host: string
  incident: IncidentData
  open: boolean
  offset: number | null
  now: number
}) {
  const decide = useDecision(host, incident.summary.id)
  const current = useActions(
    host,
    {
      since: new Date(Math.floor(now / 5000) * 5000 - 86400_000).toISOString(),
      until: new Date(Math.floor(now / 5000) * 5000).toISOString(),
    },
    true,
  )
  const active = current.data?.find((a) => a.state === 'queued' || a.state === 'applied' || a.asked !== null)
  const [asking, setAsking] = useState<Proposal | null>(null)
  const { proposals, hypotheses } = incident
  const proposalPage = useClientPage(proposals)
  const causeOf = new Map(hypotheses.map((h) => [h.id, named(causeNames, h.cause)]))
  if (proposals.length === 0) {
    return (
      <Panel title="Что предлагается">
        <Empty>
          Предложений нет: действия предлагаются только против виновника, который мешал другим, и никогда —
          против защищённых служб.
        </Empty>
      </Panel>
    )
  }
  return (
    <Panel title="Действия">
      {active && (
        <div>
          Сначала завершите{' '}
          <Link className={ui.button} to={`/hosts/${host}/actions#action-${active.id}`}>
            Действие {active.id}
          </Link>
        </div>
      )}
      <Pagination {...proposalPage.props} name="Страницы предложений" />
      <table className={ui.proposals}>
        <colgroup>
          <col />
          <col style={{ width: 260 }} />
          <col style={{ width: 200 }} />
        </colgroup>
        <tbody>
          {proposalPage.rows.map((p) => (
            <tr key={p.id} className={ui.tableRow}>
              <td>
                <div className={ui.proposalTitle} title={`${named(actionNames, p.action)} для ${p.target}`}>
                  <b>{named(actionNames, p.action)}</b> для <Entity entity={p.target} />
                </div>
                <div className="muted" style={{ fontSize: 13 }}>
                  <div
                    className={ui.proposalParameter}
                    title={`${parameterText(p)} · против «${causeOf.get(p.hypothesis_id)}» · помогает ${likelihoodNames[p.effectiveness] ?? p.effectiveness}`}
                  >
                    {parameterText(p)} · против «{causeOf.get(p.hypothesis_id)}» · помогает{' '}
                    {likelihoodNames[p.effectiveness] ?? p.effectiveness}
                  </div>
                  <details>
                    <summary>Подробности и источник</summary>
                    <Key>{p.action}</Key>
                    <Source source={p.source} />
                  </details>
                </div>
              </td>
              <td className="muted" style={{ fontSize: 13 }}>
                <div className={ui.proposalEffect} title={effectsOf(p)}>
                  {effectsOf(p)}
                </div>
                <div>откат через {span(p.rollback_after_s)}</div>
              </td>
              <td>
                {p.state === 'proposed' && open ? (
                  <div className={ui.controls}>
                    <button
                      className={`${ui.button} ${ui.primary}`}
                      disabled={decide.isPending || !!active || current.isPending || current.isError}
                      onClick={() => setAsking(p)}
                    >
                      Подтвердить
                    </button>
                    <button
                      className={ui.button}
                      disabled={decide.isPending}
                      onClick={() => decide.mutate({ proposal: p.id, decision: 'reject' })}
                    >
                      Отклонить
                    </button>
                  </div>
                ) : p.action_state ? (
                  <div className={ui.proposalState}>
                    <div className={ui.statusBadges}>
                      <Chip tone={actionStates[p.action_state].tone}>
                        {actionStates[p.action_state].label}
                      </Chip>
                      {p.outcome && <Chip tone={outcomes[p.outcome].tone}>{outcomes[p.outcome].label}</Chip>}
                    </div>
                    {p.decided_by && <span className={ui.decision}>Решение принял: {p.decided_by}</span>}
                    <Link className={ui.smallButton} to={`/hosts/${host}/actions#action-${p.action_id}`}>
                      Действие {p.action_id}
                    </Link>
                  </div>
                ) : (
                  <span>
                    <Chip tone={STATES[p.state].tone}>{STATES[p.state].label}</Chip>
                    {p.decided_at && (
                      <span className="muted" style={{ fontSize: 12.5 }}>
                        {' '}
                        {dayClock(ms(p.decided_at), offset, now)}
                      </span>
                    )}
                  </span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {current.isError && <Failure error={current.error} />}
      {decide.isError && <Failure error={decide.error} />}
      <Confirm
        proposal={asking}
        busy={decide.isPending}
        onCancel={() => setAsking(null)}
        onConfirm={(p) =>
          decide.mutate({ proposal: p.id, decision: 'confirm' }, { onSettled: () => setAsking(null) })
        }
      />
    </Panel>
  )
}

/** What exactly will change, for how long and at what risk, before the operator applies it. */
function Confirm({
  proposal: p,
  busy,
  onCancel,
  onConfirm,
}: {
  proposal: Proposal | null
  busy: boolean
  onCancel: () => void
  onConfirm: (p: Proposal) => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const d = dialog.current
    if (!d) return
    if (p && !d.open) d.showModal()
    if (!p && d.open) d.close()
  }, [p])
  return (
    <dialog ref={dialog} onClose={onCancel} className={ui.dialog}>
      {p && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          <h2 style={{ margin: 0, fontSize: 16 }}>Применить действие?</h2>
          <div>
            <b>{named(actionNames, p.action)}</b> для <Entity entity={p.target} />
          </div>
          <div className="muted" style={{ fontSize: 13 }}>
            {parameterText(p)}
          </div>
          <div style={{ fontSize: 13 }}>
            Откатится само через {span(p.rollback_after_s)}; раньше — если к концу проверки другим всё ещё
            мешают, или по кнопке «Откатить» в действиях. Процессы не завершаются.
          </div>
          <div style={{ fontSize: 13 }}>
            {p.side_effects.length === 0
              ? 'Побочных эффектов не известно.'
              : `Возможно: ${p.side_effects
                  .map(
                    (e) => `${sideEffectText(e.effect)} (${likelihoodNames[e.likelihood] ?? e.likelihood})`,
                  )
                  .join('; ')}.`}
          </div>
          <div style={{ display: 'flex', gap: 6, justifyContent: 'flex-end' }}>
            <button className={ui.button} onClick={onCancel} disabled={busy}>
              Отмена
            </button>
            <button className={`${ui.button} ${ui.primary}`} onClick={() => onConfirm(p)} disabled={busy}>
              Применить
            </button>
          </div>
        </div>
      )}
    </dialog>
  )
}

/** The parameter in words: what the limit is and what it is half of. */
function parameterText(p: Proposal): string {
  const { signal, share, current, value } = p.parameter
  if (!signal) return `вес ×${formatNumber(share)} от текущего`
  const of = `${Math.round(share * 100)} % от «${named(signalNames, signal)}»`
  if (value === null || current === null) return `${of}; сколько это — исполнитель прочтёт перед применением`
  return `до ${formatValue(signal, value)}: ${of}, за последнюю минуту ${formatValue(signal, current)}`
}

function Records({
  host,
  incident,
  offset,
  now,
}: {
  host: string
  incident: number
  offset: number | null
  now: number
}) {
  const pagination = usePagination()
  const records = useIncidentRecords(host, incident, pagination.offset, pagination.size)
  const rows = records.data?.rows ?? []
  return (
    <Panel title="Свидетельства инцидента">
      {records.isPending ? (
        <Loading />
      ) : records.isError ? (
        <Failure error={records.error} />
      ) : (
        <>
          <details open>
            <summary>Связанные аномалии ({records.data.anomalies})</summary>
            {records.data.anomalies === 0 && (
              <p>Статистических аномалий нет. Проверьте записи влияния на программы ниже.</p>
            )}
            <div>Записи влияния на программы ({records.data.impact})</div>
            <Pagination
              {...pagination}
              total={records.data.total}
              size={records.data.limit ?? pagination.size}
              page={(records.data.offset ?? 0) / (records.data.limit ?? pagination.size) + 1}
              busy={records.isPlaceholderData}
            />
            {rows.length === 0 ? (
              <Empty>Свидетельства не найдены. Это неполные данные инцидента.</Empty>
            ) : (
              <div className={ui.scroll}>
                <table className={`${ui.fixed} ${ui.listTable}`} style={{ minWidth: 1000 }}>
                  <colgroup>
                    <col style={{ width: 170 }} />
                    <col style={{ width: 150 }} />
                    <col style={{ width: 170 }} />
                    <col />
                    <col style={{ width: 120 }} />
                  </colgroup>
                  <tbody>
                    {rows.map((r) => (
                      <tr key={r.id} className={ui.tableRow}>
                        <td>
                          <CellText>
                            <RecordButton host={host} id={r.id} kind={r.kind} />
                          </CellText>
                        </td>
                        <td className="mono">
                          <CellText>
                            <Link to={`/hosts/${host}/anomalies/${r.id}`}>
                              {dayClock(ms(r.started_at), offset, now)}
                            </Link>
                          </CellText>
                        </td>
                        <td>
                          <CellText>
                            <RecordChip r={r} />
                            {records.data.causal.includes(r.id) && <Chip>опора причины</Chip>}
                          </CellText>
                        </td>
                        <td>
                          <CellText>
                            {named(signalNames, r.signal)} {r.direction === 'up' ? '↑' : '↓'}
                            {r.entity !== 'host' && (
                              <>
                                {' · '}
                                <Entity entity={r.entity} />
                              </>
                            )}
                          </CellText>
                        </td>
                        <td className="muted">
                          <CellText>
                            {r.ended_at ? duration((ms(r.ended_at) - ms(r.started_at)) / 1000) : 'открыта'}
                          </CellText>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </details>
        </>
      )}
    </Panel>
  )
}

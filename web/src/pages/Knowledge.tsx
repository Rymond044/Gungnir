import Pagination from '../components/Pagination'
import { useClientPage } from '../lib/pagination'
import * as Tabs from '@radix-ui/react-tabs'
import { lazy, Suspense, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router'
import { useKnowledge } from '../api/hooks'
import type { Knowledge as KB } from '../api/types'
import { CellText, NamedLink, Chip, Empty, Failure, Key, Loading, Panel, Source } from '../components/ui'
import ui from '../components/ui.module.css'
import { formatNumber, formatValue } from '../lib/format'
import { DOMAINS } from '../lib/knowledge'
import {
  actionNames,
  causeNames,
  classNames,
  directionNames,
  domainNames,
  entityTypeNames,
  eventNames,
  factNames,
  gradeNames,
  likelihoodNames,
  named,
  processNames,
  protectedNames,
  resourceNames,
  roleNames,
  signalNames,
  unitNames,
} from '../lib/names'
import styles from './Knowledge.module.css'
import Runs from './Runs'

// Only the graph tab loads the force graph dependency.
const Graph = lazy(() => import('./KnowledgeGraph'))

const TABS = [
  ['causes', 'Причины'],
  ['graph', 'Граф'],
  ['signals', 'Метрики'],
  ['events', 'События и процессы'],
  ['actions', 'Действия'],
  ['expected', 'Ожидаемое поведение'],
  ['limits', 'Пороги'],
  ['tests', 'Тесты'],
] as const

type Tab = (typeof TABS)[number][0]

export default function Knowledge() {
  const { host = '' } = useParams()
  const [params, setParams] = useSearchParams()
  const tab = (params.get('tab') as Tab) ?? 'causes'
  const kb = useKnowledge(host)

  if (kb.isPending) return <Loading />
  if (kb.isError) return <Failure error={kb.error} />
  const k = kb.data
  const counts: Record<Tab, number> = {
    causes: k.causes.length,
    graph: k.rules.length,
    signals: k.signals.length,
    events: k.events.length + k.processes.length,
    actions: k.policy.length,
    expected: k.expected.length + k.workload_rules.length,
    limits: k.limits.length,
    tests: k.tests.length,
  }

  return (
    <div className={ui.page}>
      <div className={ui.head}>
        <h1>База знаний</h1>
        <span className="muted">
          онтология, правила, политика действий; у каждого элемента указан источник
        </span>
      </div>
      <Tabs.Root
        value={tab}
        onValueChange={(v) => setParams(v === 'causes' ? {} : { tab: v }, { replace: true })}
      >
        <Tabs.List className={styles.tabs} aria-label="Разделы базы знаний">
          {TABS.map(([value, label]) => (
            <Tabs.Trigger key={value} value={value} className={styles.tab}>
              {label}
              <span className={styles.count}>{counts[value]}</span>
            </Tabs.Trigger>
          ))}
        </Tabs.List>
        <div style={{ paddingTop: 16 }}>
          <Tabs.Content value="causes">
            <Causes k={k} host={host} />
          </Tabs.Content>
          <Tabs.Content value="graph">
            <Suspense fallback={<Loading />}>
              <Graph k={k} host={host} />
            </Suspense>
          </Tabs.Content>
          <Tabs.Content value="signals">
            <Signals k={k} />
          </Tabs.Content>
          <Tabs.Content value="events">
            <Events k={k} />
          </Tabs.Content>
          <Tabs.Content value="actions">
            <Actions k={k} host={host} />
          </Tabs.Content>
          <Tabs.Content value="expected">
            <Expected k={k} />
          </Tabs.Content>
          <Tabs.Content value="limits">
            <Limits k={k} />
          </Tabs.Content>
          <Tabs.Content value="tests">
            <div className={ui.page}>
              <Tests k={k} host={host} />
              <Runs host={host} />
            </div>
          </Tabs.Content>
        </div>
      </Tabs.Root>
    </div>
  )
}

function gradeTone(grade: string | null) {
  return grade === 'documented'
    ? 'green'
    : grade === 'measured'
      ? 'blue'
      : grade === 'unverified'
        ? 'ochre'
        : 'plain'
}

function Causes({ k, host }: { k: KB; host: string }) {
  const [q, setQ] = useState('')
  const text = q.trim().toLowerCase()
  const match = (name: string, label: string | null, comment: string | null) =>
    !text ||
    [name, label ?? '', comment ?? '', causeNames[name] ?? ''].some((s) => s.toLowerCase().includes(text))
  const filtered = k.causes.filter((c) => match(c.name, c.label, c.comment))
  const page = useClientPage(filtered, q)
  return (
    <div className={ui.page}>
      <input
        className={styles.search}
        type="search"
        placeholder="Найти причину"
        aria-label="Найти причину"
        value={q}
        onChange={(e) => setQ(e.target.value)}
      />
      {!k.causes.some((c) => match(c.name, c.label, c.comment)) && (
        <Empty>Причин по запросу не найдено.</Empty>
      )}
      <Pagination {...page.props} name="Страницы причин" />
      {DOMAINS.map((domain) => {
        const causes = page.rows.filter((c) => c.domain === domain)
        if (causes.length === 0) return null
        return (
          <section key={domain} className={ui.page} style={{ gap: 10 }}>
            <h2>{domainNames[domain]}</h2>
            <div className={styles.causes}>
              {causes.map((c) => {
                const rule = k.rules.find((r) => r.cause === c.name)
                const actions = k.policy.filter((p) => p.cause === c.name)
                return (
                  <Link key={c.name} to={`/hosts/${host}/knowledge/${c.name}`} className={styles.causeCard}>
                    <span className={styles.causeName}>{named(causeNames, c.name, c.label)}</span>
                    <Key>{c.name}</Key>
                    <span className="muted" style={{ fontSize: 13 }}>
                      {c.comment}
                    </span>
                    <span className={styles.meta}>
                      {c.resources.map((r) => (
                        <Chip key={r}>{named(resourceNames, r)}</Chip>
                      ))}
                      {rule && <Chip>{rule.symptoms.length} симптомов</Chip>}
                      <Chip tone={actions.length ? 'blue' : 'plain'}>
                        {actions.length ? `${actions.length} действ.` : 'только рекомендация'}
                      </Chip>
                      <Chip tone={gradeTone(c.grade)}>{gradeNames[c.grade ?? ''] ?? c.grade}</Chip>
                    </span>
                  </Link>
                )
              })}
            </div>
          </section>
        )
      })}
    </div>
  )
}

function Signals({ k }: { k: KB }) {
  const [q, setQ] = useState('')
  const text = q.trim().toLowerCase()
  const rows = k.signals.filter(
    (s) =>
      !text ||
      [s.name, signalNames[s.name] ?? '', s.comment ?? ''].some((x) => x.toLowerCase().includes(text)),
  )
  const page = useClientPage(rows, q)
  return (
    <div className={ui.page}>
      <input
        className={styles.search}
        type="search"
        placeholder="Найти метрику"
        aria-label="Найти метрику"
        value={q}
        onChange={(e) => setQ(e.target.value)}
      />
      {rows.length === 0 && <Empty>Метрик по запросу не найдено.</Empty>}
      <Panel>
        <Pagination {...page.props} name="Страницы метрик" />
        <div className={ui.scroll}>
          <table className={ui.listTable} style={{ minWidth: 860 }}>
            <thead>
              <tr>
                <th>метрика</th>
                <th>ресурс</th>
                <th>на чём</th>
                <th>единица</th>
                <th>смысл и источник</th>
              </tr>
            </thead>
            <tbody>
              {page.rows.map((s) => (
                <tr key={s.name}>
                  <td>
                    <CellText>
                      {named(signalNames, s.name)}
                      <div>
                        <Key>{s.name}</Key>
                      </div>
                      {s.impact && <Chip tone="red">измеряет вред</Chip>}
                    </CellText>
                  </td>
                  <td>
                    <CellText>
                      {named(resourceNames, s.resource)}
                      {s.reflects.length > 0 && (
                        <div className="muted" style={{ fontSize: 12 }}>
                          отражает: {s.reflects.map((r) => named(resourceNames, r)).join(', ')}
                        </div>
                      )}
                    </CellText>
                  </td>
                  <td>
                    <CellText>{named(entityTypeNames, s.entity)}</CellText>
                  </td>
                  <td>
                    <CellText>{named(unitNames, s.unit)}</CellText>
                  </td>
                  <td>
                    <CellText>
                      {s.comment && <div>{s.comment}</div>}
                      <Source source={s.source} grade={s.grade} />
                    </CellText>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>
    </div>
  )
}

function Events({ k }: { k: KB }) {
  const eventsPage = useClientPage(k.events)
  const processesPage = useClientPage(k.processes)
  const factsPage = useClientPage(k.facts)
  return (
    <div className={ui.page}>
      <Panel title="Типы событий" aside="ядро и журнал systemd">
        <Pagination {...eventsPage.props} />
        <table className={ui.listTable}>
          <tbody>
            {eventsPage.rows.map((e) => (
              <tr key={e.name}>
                <td>
                  <CellText>
                    {named(eventNames, e.name, e.label)}
                    <div>
                      <Key>{e.name}</Key>
                    </div>
                  </CellText>
                </td>
                <td className="muted">
                  <CellText>{e.emitted_by}</CellText>
                </td>
                <td className="mono" style={{ overflowWrap: 'anywhere' }}>
                  <CellText>{e.message_id ?? e.pattern}</CellText>
                </td>
                <td>
                  <CellText>
                    {e.comment && <div>{e.comment}</div>}
                    <Source source={e.source} grade={e.grade} />
                  </CellText>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>
      <Panel title="Симптомы процессов" aside="ищутся в снимках процессов">
        <Pagination {...processesPage.props} />
        <table className={ui.listTable}>
          <tbody>
            {processesPage.rows.map((p) => (
              <tr key={p.name}>
                <td>
                  <CellText>
                    {named(processNames, p.name, p.label)}
                    <div>
                      <Key>{p.name}</Key>
                    </div>
                  </CellText>
                </td>
                <td className="mono">
                  <CellText>
                    {p.pattern}
                    {p.state ? ` · ${p.state}` : ''}
                  </CellText>
                </td>
                <td>
                  <CellText>
                    {p.comment && <div>{p.comment}</div>}
                    <Source source={p.source} grade={p.grade} />
                  </CellText>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>
      <Panel title="Факты" aside="условия правил">
        <Pagination {...factsPage.props} />
        <table className={ui.listTable}>
          <tbody>
            {factsPage.rows.map((f) => (
              <tr key={f.name}>
                <td>
                  <CellText>
                    {named(factNames, f.name)}
                    <div>
                      <Key>{f.name}</Key>
                    </div>
                  </CellText>
                </td>
                <td className="mono">
                  <CellText>{f.values.join(', ')}</CellText>
                </td>
                <td>
                  <CellText>
                    {f.comment && <div>{f.comment}</div>}
                    <Source source={f.source} grade={f.grade} />
                  </CellText>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>
    </div>
  )
}

function Actions({ k, host }: { k: KB; host: string }) {
  const policyPage = useClientPage(k.policy)
  const actionsPage = useClientPage(k.actions)
  const contraindicationsPage = useClientPage(k.contraindications)
  const protectedPage = useClientPage(k.protected)
  return (
    <div className={ui.page}>
      <Panel
        title="Политика"
        aside="какое действие лечит какую причину; параметр — доля текущего потребления виновника"
      >
        <div className={ui.scroll}>
          <Pagination {...policyPage.props} />
          <table className={ui.listTable} style={{ minWidth: 860 }}>
            <thead>
              <tr>
                <th>причина</th>
                <th>действие</th>
                <th>параметр</th>
                <th>помогает</th>
                <th>побочные эффекты</th>
              </tr>
            </thead>
            <tbody>
              {policyPage.rows.map((p, i) => (
                <tr key={i}>
                  <td>
                    <CellText>
                      <NamedLink to={`/hosts/${host}/knowledge/${p.cause}`} label="О причине">
                        {named(causeNames, p.cause)}
                      </NamedLink>
                    </CellText>
                  </td>
                  <td>
                    <CellText>
                      {named(actionNames, p.action)}
                      <div>
                        <Key>{p.action}</Key>
                      </div>
                    </CellText>
                  </td>
                  <td>
                    <CellText>
                      {p.signal
                        ? `${Math.round(p.share * 100)} % от ${named(signalNames, p.signal)}`
                        : `вес ×${formatNumber(p.share)}`}
                      {p.when && <div className="muted">если {named(signalNames, p.when)}</div>}
                    </CellText>
                  </td>
                  <td>
                    <CellText>{likelihoodNames[p.effectiveness] ?? p.effectiveness}</CellText>
                  </td>
                  <td>
                    <CellText>
                      {p.side_effects.map((s) => (
                        <div key={s.effect}>
                          {s.effect}{' '}
                          <span className="muted">({likelihoodNames[s.likelihood] ?? s.likelihood})</span>
                        </div>
                      ))}
                      <Source source={p.source} />
                    </CellText>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>
      <div className={ui.grid}>
        <Panel title="Типы действий исполнителя">
          <Pagination {...actionsPage.props} />
          <table className={ui.listTable}>
            <tbody>
              {actionsPage.rows.map((a) => (
                <tr key={a.name}>
                  <td>
                    <CellText>
                      {named(actionNames, a.name, a.label)}
                      <div>
                        <Key>{a.name}</Key>
                      </div>
                    </CellText>
                  </td>
                  <td className="muted">
                    <CellText>
                      {named(resourceNames, a.resource)}
                      {a.proportional && ', вес'}
                    </CellText>
                  </td>
                  <td>
                    <CellText>
                      {a.comment && <div>{a.comment}</div>}
                      <Source source={a.source} grade={a.grade} />
                    </CellText>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Panel>
        <Panel title="Противопоказания" aside="действия, которые не предлагаются для причины">
          <Pagination {...contraindicationsPage.props} />
          {contraindicationsPage.rows.map((c) => (
            <div key={c.cause}>
              <NamedLink to={`/hosts/${host}/knowledge/${c.cause}`} label="О причине">
                {named(causeNames, c.cause)}
              </NamedLink>
              : {c.actions.map((a) => named(actionNames, a)).join(', ')}
            </div>
          ))}
        </Panel>
        <Panel title="Защищённые сущности" aside="исполнитель их не трогает">
          <Pagination {...protectedPage.props} />
          <table className={ui.listTable}>
            <tbody>
              {protectedPage.rows.map((p) => (
                <tr key={p.name}>
                  <td>
                    <CellText>{named(protectedNames, p.name, p.label)}</CellText>
                  </td>
                  <td className="mono" style={{ overflowWrap: 'anywhere' }}>
                    <CellText>{[...p.units, ...p.commands].join(', ')}</CellText>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Panel>
      </div>
    </div>
  )
}

function Expected({ k }: { k: KB }) {
  const expectedPage = useClientPage(k.expected)
  const workloadRulesPage = useClientPage(k.workload_rules)
  return (
    <div className={ui.page}>
      <Panel
        title="Ожидаемое поведение"
        aside="необычное, которое объясняет тип нагрузки; вред никогда не ожидаемый"
      >
        <Pagination {...expectedPage.props} />
        <table className={ui.listTable}>
          <tbody>
            {expectedPage.rows.map((e, i) => (
              <tr key={i}>
                <td>
                  <CellText>{named(classNames, e.class)}</CellText>
                </td>
                <td>
                  <CellText>
                    {e.signals.map((s) => named(signalNames, s)).join(', ')}: {directionNames[e.direction]}
                    {e.members && <span className="muted"> · только у групп этого типа</span>}
                  </CellText>
                </td>
                <td>
                  <CellText>
                    <Source source={e.source} />
                  </CellText>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>
      <Panel title="Типы нагрузки" aside="правила, по которым хост относят к типу">
        <Pagination {...workloadRulesPage.props} />
        <table className={ui.listTable}>
          <tbody>
            {workloadRulesPage.rows.map((r, i) => (
              <tr key={i}>
                <td>
                  <CellText>
                    {named(classNames, r.class)} <span className="muted">· приоритет {r.priority}</span>
                  </CellText>
                </td>
                <td className="mono" style={{ overflowWrap: 'anywhere' }}>
                  <CellText>{[...r.command, ...r.unit, ...r.group].join(', ')}</CellText>
                </td>
                <td>
                  <CellText>
                    <Source source={r.source} />
                  </CellText>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>
    </div>
  )
}

function Limits({ k }: { k: KB }) {
  const limitsPage = useClientPage(k.limits)
  return (
    <Panel title="Пороги и уровни вреда" aside="фиксированные пределы детекции">
      <Pagination {...limitsPage.props} />
      <table className={ui.listTable}>
        <thead>
          <tr>
            <th>вид</th>
            <th>метрика</th>
            <th>предел</th>
            <th>источник</th>
          </tr>
        </thead>
        <tbody>
          {limitsPage.rows.map((l, i) => (
            <tr key={i}>
              <td>
                <CellText>
                  {l.kind === 'impact' ? <Chip tone="red">вред</Chip> : <Chip tone="ochre">порог</Chip>}
                </CellText>
              </td>
              <td>
                <CellText>
                  {named(signalNames, l.signal)}
                  <div>
                    <Key>{l.signal}</Key>
                  </div>
                </CellText>
              </td>
              <td>
                <CellText>
                  {l.above !== null
                    ? `выше ${formatValue(l.signal, l.above)}`
                    : `ниже ${formatValue(l.signal, l.below)}`}
                </CellText>
              </td>
              <td>
                <CellText>
                  <Source source={l.source} />
                </CellText>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </Panel>
  )
}

function Tests({ k, host }: { k: KB; host: string }) {
  const testsPage = useClientPage(k.tests)
  if (k.tests.length === 0) return <Empty>Тестов нет.</Empty>
  return (
    <Panel
      title="Тесты базы знаний"
      aside="синтетические свидетельства и причина, которую должен назвать вывод"
    >
      <Pagination {...testsPage.props} />
      <table className={ui.listTable}>
        <thead>
          <tr>
            <th>случай</th>
            <th>ожидается</th>
            <th>свидетельства</th>
          </tr>
        </thead>
        <tbody>
          {testsPage.rows.map((t) => (
            <tr key={t.name}>
              <td>
                <CellText>
                  {t.name}
                  <div className="muted">{domainNames[t.domain] ?? t.domain}</div>
                </CellText>
              </td>
              <td>
                <CellText>
                  {t.expect ? (
                    <>
                      <NamedLink to={`/hosts/${host}/knowledge/${t.expect}`} label="О причине">
                        {named(causeNames, t.expect)}
                      </NamedLink>
                      {!t.harm && <span className="muted"> · никому не мешает</span>}
                    </>
                  ) : (
                    'ни одной причины, которая мешает'
                  )}
                  {t.within > 1 && <span className="muted"> · в первых {t.within}</span>}
                  {t.not.length > 0 && (
                    <div className="muted">
                      не выше порога: {t.not.map((c) => named(causeNames, c)).join(', ')}
                    </div>
                  )}
                </CellText>
              </td>
              <td style={{ fontSize: 13 }}>
                <CellText>
                  {t.items.map((it, i) => (
                    <div key={i}>
                      {it.at} с:{' '}
                      {named(
                        it.kind === 'event' ? eventNames : it.kind === 'process' ? processNames : signalNames,
                        it.name,
                      )}
                      {it.direction ? ` ${it.direction === 'up' ? '↑' : '↓'}` : ''} ·{' '}
                      {roleNames[it.role] ?? it.role}
                    </div>
                  ))}
                </CellText>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </Panel>
  )
}

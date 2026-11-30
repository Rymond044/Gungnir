import Pagination from '../components/Pagination'
import { useClientPage } from '../lib/pagination'
import { useParams } from 'react-router'
import { useOverview } from '../api/hooks'
import { CellText, Chip, Failure, Key, Loading, Panel } from '../components/ui'
import ui from '../components/ui.module.css'
import { age, dayClock, ms } from '../lib/format'
import { collectorNames, collectorStates, factNames, named } from '../lib/names'
import { useNow } from '../lib/useNow'
import Entity from '../components/Entity'

const TONE = { preferred: 'green', fallback: 'ochre', disabled: 'red' } as const

/** What the agent can see: each collector's source, and the facts of the host. */
export default function Collectors() {
  const { host = '' } = useParams()
  const overview = useOverview(host)
  const now = useNow()
  const collectors = useClientPage(overview.data?.collectors ?? [])
  const facts = useClientPage(overview.data?.facts ?? [])
  if (overview.isPending) return <Loading />
  if (overview.isError) return <Failure error={overview.error} />
  const o = overview.data
  const offset = o.host.utc_offset_s

  return (
    <div className={ui.page}>
      <div className={ui.head}>
        <h1>Диагностика системы</h1>
        <span className="muted">
          агент {o.host.agent_version ?? '—'}
          {o.host.agent_started_at && `, запущен ${dayClock(ms(o.host.agent_started_at), offset, now)}`}
          {o.host.dropped_rows > 0 && `, потеряно строк при переполнении буфера: ${o.host.dropped_rows}`}
        </span>
      </div>
      <Panel title="Актуальность данных">
        <dl className={ui.facts}>
          {(
            [
              ['Связь с агентом', o.host.last_seen_at],
              ['Замеры', o.samples_at],
              ['Детекция', o.detection_at],
              ['Диагностика', o.diagnosis_at],
            ] as const
          ).map(([label, at]) => (
            <div key={label}>
              <b>{label}</b>: {at ? age(Math.max(0, (now - ms(at)) / 1000)) : 'нет данных'}
            </div>
          ))}
        </dl>
      </Panel>
      <Panel title="Коллекторы">
        <Pagination {...collectors.props} />
        <div className={ui.scroll}>
          <table className={ui.listTable}>
            <thead>
              <tr>
                <th>коллектор</th>
                <th>состояние</th>
                <th>источник</th>
                <th>причина</th>
              </tr>
            </thead>
            <tbody>
              {collectors.rows.map((c) => (
                <tr key={c.collector}>
                  <td>
                    <CellText>
                      {named(collectorNames, c.collector)} <Key>{c.collector}</Key>
                    </CellText>
                  </td>
                  <td>
                    <CellText>
                      <Chip tone={TONE[c.state]}>{collectorStates[c.state]}</Chip>
                    </CellText>
                  </td>
                  <td className="mono" style={{ overflowWrap: 'anywhere' }}>
                    <CellText>{c.origin ?? '—'}</CellText>
                  </td>
                  <td className="muted" style={{ overflowWrap: 'anywhere' }}>
                    <CellText>{c.reason ? osError(c.reason) : ''}</CellText>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>
      <Panel title="Факты">
        <Pagination {...facts.props} />
        <table className={ui.listTable}>
          <thead>
            <tr>
              <th>факт</th>
              <th>сущность</th>
              <th>значение</th>
              <th>с</th>
            </tr>
          </thead>
          <tbody>
            {facts.rows.map((f) => (
              <tr key={`${f.name}${f.entity}`}>
                <td>
                  <CellText>
                    {named(factNames, f.name)} <Key>{f.name}</Key>
                  </CellText>
                </td>
                <td>
                  <CellText>
                    <Entity entity={f.entity} />
                  </CellText>
                </td>
                <td className="mono">
                  <CellText>{f.value}</CellText>
                </td>
                <td className="muted">
                  <CellText>{age((now - ms(f.ts)) / 1000)}</CellText>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>
    </div>
  )
}

// The agent passes the system's own message on; the common ones in words,
// the path and the error number kept.
const OS_ERRORS: [RegExp, string][] = [
  [/No such file or directory/, 'нет такого файла'],
  [/Permission denied/, 'нет прав'],
  [/Operation not permitted/, 'операция не разрешена'],
  [/Not a directory/, 'это не каталог'],
]

function osError(reason: string): string {
  return OS_ERRORS.reduce((text, [pattern, words]) => text.replace(pattern, words), reason)
}

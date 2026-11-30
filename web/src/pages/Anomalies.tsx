import Pagination from '../components/Pagination'
import { pageInterval, usePagination } from '../lib/pagination'
import { Link, useParams, useSearchParams } from 'react-router'
import Entity from '../components/Entity'
import RecordChip from '../components/RecordChip'
import { useRecordPage, useOverview } from '../api/hooks'
import { CellText, RecordButton, Empty, Failure, Key, Loading, Panel, Segmented } from '../components/ui'
import ui from '../components/ui.module.css'
import { dayClock, duration, ms } from '../lib/format'
import { scoreText } from '../lib/records'
import { classNames, detectorName, kindNames, named, signalNames } from '../lib/names'
import { useShownInterval } from '../lib/interval'
import RangePicker from '../components/RangePicker'
import { useNow } from '../lib/useNow'

type Show = 'open' | 'all'
type Kind = 'any' | 'anomaly' | 'impact'

const DETECTORS = ['any', 'robust', 'threshold', 'iforest', 'growth', 'impact'] as const

export default function Anomalies() {
  const { host = '' } = useParams()
  const [params, setParams] = useSearchParams()
  const show = (params.get('show') as Show) ?? 'open'
  const kind = (params.get('kind') as Kind) ?? 'any'
  const detector = params.get('detector') ?? 'any'
  const pagination = usePagination()
  const now = useNow()
  const shown = useShownInterval('24h', now)
  const overview = useOverview(host)
  const offset = overview.data?.host.utc_offset_s ?? null

  const set = (key: string, value: string, fallback: string) => {
    const next = new URLSearchParams(params)
    next.delete('page')
    next.delete('list_until')
    if (value === fallback) next.delete(key)
    else next.set(key, value)
    setParams(next, { replace: true })
  }

  const records = useRecordPage(host, {
    ...(show === 'open'
      ? { open: true, until: pagination.anchor }
      : pageInterval(shown.interval, pagination.anchor)),
    kind: kind === 'any' ? undefined : kind,
    detector: detector === 'any' ? undefined : detector,
    limit: pagination.size,
    offset: pagination.offset,
  })

  return (
    <div className={ui.page}>
      <div className={ui.head}>
        <h1>Журнал аномалий</h1>
      </div>
      <div className={ui.head}>
        <Segmented<Show>
          label="Какие"
          options={[
            { value: 'open', label: 'Открытые' },
            { value: 'all', label: 'За период' },
          ]}
          value={show}
          onChange={(v) => set('show', v, 'open')}
        />
        {show === 'all' && (
          <RangePicker shown={shown} offset={offset} now={now} ranges={['1h', '6h', '24h', '7d']} />
        )}
        <Segmented<Kind>
          label="Вид"
          options={[
            { value: 'any', label: 'Все' },
            { value: 'anomaly', label: 'Аномалии' },
            { value: 'impact', label: 'Вред' },
          ]}
          value={kind}
          onChange={(v) => set('kind', v, 'any')}
        />
        <label className="muted" style={{ display: 'inline-flex', gap: 8, alignItems: 'center' }}>
          детектор
          <select value={detector} onChange={(e) => set('detector', e.target.value, 'any')}>
            {DETECTORS.map((d) => (
              <option key={d} value={d}>
                {d === 'any' ? 'любой' : detectorName(d === 'robust' ? 'robust.mad' : d)}
              </option>
            ))}
          </select>
        </label>
      </div>

      <Panel>
        {records.data && (
          <Pagination
            {...pagination}
            total={records.data.total}
            size={records.data.limit}
            page={records.data.offset / records.data.limit + 1}
            busy={records.isPlaceholderData}
          />
        )}
        {records.isPending ? (
          <Loading />
        ) : records.isError ? (
          <Failure error={records.error} />
        ) : records.data.rows.length === 0 ? (
          <Empty>{show === 'open' ? 'Открытых записей нет.' : 'За период записей нет.'}</Empty>
        ) : (
          <div className={ui.scroll}>
            <table className={`${ui.fixed} ${ui.listTable}`} style={{ minWidth: 1300 }}>
              <colgroup>
                <col style={{ width: 160 }} />
                <col style={{ width: 100 }} />
                <col />
                <col style={{ width: 170 }} />
                <col style={{ width: 140 }} />
                <col style={{ width: 140 }} />
                <col style={{ width: 85 }} />
                <col style={{ width: 120 }} />
                <col style={{ width: 140 }} />
              </colgroup>
              <thead>
                <tr>
                  <th>запись</th>
                  <th>вид</th>
                  <th>метрика</th>
                  <th>сущность</th>
                  <th>детектор</th>
                  <th>оценка</th>
                  <th>начало</th>
                  <th>длительность</th>
                  <th>тип нагрузки</th>
                </tr>
              </thead>
              <tbody>
                {records.data.rows.map((r) => {
                  const end = r.ended_at ? ms(r.ended_at) : now
                  return (
                    <tr key={r.id} className={ui.tableRow}>
                      <td>
                        <CellText>
                          <RecordButton host={host} id={r.id} kind={r.kind} />
                        </CellText>
                      </td>
                      <td>
                        <CellText>
                          <RecordChip r={r} />
                        </CellText>
                      </td>
                      <td>
                        <CellText>
                          <Link to={`/hosts/${host}/anomalies/${r.id}`}>
                            {named(signalNames, r.signal)} {r.direction === 'up' ? '↑' : '↓'}
                          </Link>
                          <div>
                            <Key>{r.signal}</Key>
                          </div>
                        </CellText>
                      </td>
                      <td style={{ overflowWrap: 'break-word' }}>
                        <CellText>
                          <Entity entity={r.entity} />
                        </CellText>
                      </td>
                      <td>
                        <CellText>{detectorName(r.detector)}</CellText>
                      </td>
                      <td className="mono">
                        <CellText>{scoreText(r)}</CellText>
                      </td>
                      <td className="mono">
                        <CellText>{dayClock(ms(r.started_at), offset, now)}</CellText>
                      </td>
                      <td>
                        <CellText>
                          {duration((end - ms(r.started_at)) / 1000)}
                          {!r.ended_at && <span className="muted"> · открыта</span>}
                        </CellText>
                      </td>
                      <td className="muted">
                        <CellText>{named(classNames, r.workload_class ?? 'unknown')}</CellText>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
      <span className="muted" style={{ fontSize: 13 }}>
        {kindNames.anomaly}: значение необычно для этого хоста в текущем типе нагрузки. {kindNames.impact}:
        программы ждут CPU, память или диск дольше допустимого; вред открывает инцидент даже при ожидаемом
        поведении.
      </span>
    </div>
  )
}

import Pagination from '../components/Pagination'
import { pageInterval, usePagination } from '../lib/pagination'
import { Link, useParams } from 'react-router'
import { useIncidentPage, useOverview } from '../api/hooks'
import Entity from '../components/Entity'
import RangePicker from '../components/RangePicker'
import { CellText, Chip, Empty, Failure, Loading, Panel } from '../components/ui'
import ui from '../components/ui.module.css'
import { confidence, dayClock, duration, ms } from '../lib/format'
import { useShownInterval } from '../lib/interval'
import { causeNames, named } from '../lib/names'
import { useNow } from '../lib/useNow'

/**
 * Incidents of the host, newest first (ADR 0060): stretches of time in which
 * someone was hurt, each with its best cause and the proposals waiting for a
 * decision.
 */
export default function Incidents() {
  const { host = '' } = useParams()
  const now = useNow()
  const shown = useShownInterval('7d', now)
  const overview = useOverview(host)
  const pagination = usePagination()
  const incidents = useIncidentPage(
    host,
    {
      ...pageInterval(shown.interval, pagination.anchor),
      limit: pagination.size,
      offset: pagination.offset,
    },
    shown.live,
  )
  const offset = overview.data?.host.utc_offset_s ?? null

  return (
    <div className={ui.page}>
      <div className={ui.head}>
        <h1>Инциденты</h1>
      </div>
      <div className={ui.head}>
        <RangePicker shown={shown} offset={offset} now={now} ranges={['24h', '7d', '30d']} />
      </div>
      <Panel>
        {incidents.data && (
          <Pagination
            {...pagination}
            total={incidents.data.total}
            size={incidents.data.limit}
            page={incidents.data.offset / incidents.data.limit + 1}
            busy={incidents.isPlaceholderData}
          />
        )}
        {incidents.isPending ? (
          <Loading />
        ) : incidents.isError ? (
          <Failure error={incidents.error} />
        ) : incidents.data.rows.length === 0 ? (
          <Empty>
            За это время инцидентов не зарегистрировано. Необычная активность без вреда видна в аудите,
            инцидента она не открывает.
          </Empty>
        ) : (
          <div className={ui.scroll}>
            <table className={`${ui.fixed} ${ui.listTable}`} style={{ minWidth: 1120 }}>
              <colgroup>
                <col style={{ width: 150 }} />
                <col style={{ width: 210 }} />
                <col style={{ width: 110 }} />
                <col />
                <col style={{ width: 120 }} />
                <col style={{ width: 150 }} />
              </colgroup>
              <thead>
                <tr>
                  <th>№</th>
                  <th>когда</th>
                  <th>длилось</th>
                  <th>причина и виновник</th>
                  <th title="Для открытого инцидента — текущая уверенность; для закрытого — максимальная за его время">
                    уверенность
                  </th>
                  <th>предложения</th>
                </tr>
              </thead>
              <tbody>
                {incidents.data.rows.map((i) => {
                  const end = i.closed_at ? ms(i.closed_at) : now
                  return (
                    <tr key={i.id} className={ui.tableRow}>
                      <td className="mono">
                        <CellText>
                          <Link className={ui.smallButton} to={`/hosts/${host}/incidents/${i.id}`}>
                            Инцидент {i.id}
                          </Link>
                        </CellText>
                      </td>
                      <td className="mono">
                        <CellText>
                          <Link to={`/hosts/${host}/incidents/${i.id}`}>
                            {dayClock(ms(i.opened_at), offset, now)}
                          </Link>{' '}
                          {i.closed_at === null && (
                            <Chip tone="red" dot>
                              открыт
                            </Chip>
                          )}
                        </CellText>
                      </td>
                      <td className="muted">
                        <CellText>{duration((end - ms(i.opened_at)) / 1000)}</CellText>
                      </td>
                      <td
                        title={[i.cause ? named(causeNames, i.cause) : 'Причина не найдена', i.culprit]
                          .filter(Boolean)
                          .join(' · ')}
                      >
                        <CellText>
                          {i.cause ? (
                            <>
                              <div>{named(causeNames, i.cause)}</div>
                              {i.culprit && (
                                <div>
                                  <Entity entity={i.culprit} />
                                </div>
                              )}
                            </>
                          ) : (
                            <span className="muted">причина не найдена, есть записи вреда</span>
                          )}
                        </CellText>
                      </td>
                      <td>
                        <CellText>
                          <span className="mono">
                            {i.confidence === null ? '—' : confidence(i.confidence)}
                          </span>
                          {i.closed_at !== null && i.confidence !== null && (
                            <div className="muted" style={{ fontSize: 12.5 }}>
                              максимальная
                            </div>
                          )}
                        </CellText>
                      </td>
                      <td>
                        <CellText>
                          {i.waiting > 0 ? (
                            <Chip tone="ochre">ждут решения: {i.waiting}</Chip>
                          ) : (
                            <span className="muted">—</span>
                          )}
                        </CellText>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
    </div>
  )
}

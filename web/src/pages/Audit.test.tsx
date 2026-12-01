import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router'
import { afterEach, expect, it, vi } from 'vitest'
import type { Mark } from '../components/Chart'
import Audit from './Audit'

const fixture = vi.hoisted(() => ({ count: 2 }))
vi.mock('../api/hooks', () => ({
  useOverview: () => ({ data: { host: { utc_offset_s: 0 }, devices: [], memory_bytes: null } }),
  useAudit: () => ({
    data: {
      data_since: null,
      records: Array.from({ length: fixture.count }, (_, i) => ({
        type: 'record',
        id: String(i + 1),
        signal: 'cpu.user_ratio',
        entity: i === 0 ? 'alpha.service' : 'beta.service',
        kind: i % 2 ? 'impact' : 'anomaly',
        detector: 'robust.mad',
        direction: 'up',
        start: 100 + i * 100,
        end: 150 + i * 100,
      })),
      stretches: [],
    },
  }),
}))
vi.mock('../components/SignalChart', () => ({
  default: ({
    marks = [],
    onMarkClick,
  }: {
    marks?: Mark[]
    onMarkClick?: (keys: string[], position: { x: number; y: number }) => void
  }) => (
    <div>
      {marks.map((m) => (
        <button key={m.key} onClick={() => onMarkClick?.([m.key], { x: 100, y: 100 })}>
          Marker {m.label}
        </button>
      ))}
      {marks.length > 1 && (
        <button
          onClick={() =>
            onMarkClick?.(
              marks.map((m) => m.key),
              { x: 100, y: 100 },
            )
          }
        >
          Grouped marker
        </button>
      )}
    </div>
  ),
}))
afterEach(() => {
  cleanup()
  fixture.count = 2
})
function mount(url = '/hosts/laptop/anomalies') {
  return render(
    <MemoryRouter initialEntries={[url]}>
      <Routes>
        <Route path="/hosts/:host/anomalies" element={<Audit />} />
      </Routes>
    </MemoryRouter>,
  )
}

it('filters both markers and compact cards without scrolling on a marker click', () => {
  mount()
  fireEvent.click(screen.getByLabelText('только то, что мешало'))
  expect(screen.queryByRole('button', { name: 'Marker 1' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Marker 2' }))
  const popup = screen.getByRole('dialog', { name: 'Аномалии на графике' })
  expect(within(popup).getByRole('link')).toHaveAttribute('href', '/hosts/laptop/anomalies/2')
  fireEvent.keyDown(document, { key: 'Escape' })
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})

it('lists every grouped anomaly and sends each row to its own full page', () => {
  mount()
  fireEvent.click(screen.getByRole('button', { name: 'Grouped marker' }))
  const links = within(screen.getByRole('dialog')).getAllByRole('link')
  expect(links.map((link) => link.getAttribute('href'))).toEqual([
    '/hosts/laptop/anomalies/2',
    '/hosts/laptop/anomalies/1',
  ])
  fireEvent.pointerDown(document.body)
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})

it('opens an off-page marker without changing the list page or scrolling', () => {
  fixture.count = 60
  const scroll = vi.fn()
  Object.defineProperty(Element.prototype, 'scrollIntoView', { configurable: true, value: scroll })
  try {
    mount()
    expect(screen.getByText('1–25 из 60')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /^Marker 1$/ }))
    expect(screen.getByText('1–25 из 60')).toBeInTheDocument()
    expect(within(screen.getByRole('dialog')).getByRole('link')).toHaveAttribute(
      'href',
      '/hosts/laptop/anomalies/1',
    )
    expect(scroll).not.toHaveBeenCalled()
  } finally {
    Reflect.deleteProperty(Element.prototype, 'scrollIntoView')
  }
})

it('preserves the graph interval and searches by group', () => {
  mount('/hosts/laptop/anomalies?range=15m')
  const url = new URL(screen.getByRole('link', { name: /^CPU$/ }).getAttribute('href')!, 'http://localhost')
  expect(url.searchParams.get('range')).toBe('15m')
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'alpha' } })
  expect(screen.getByRole('button', { name: 'Marker 1' })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Marker 2' })).not.toBeInTheDocument()
})

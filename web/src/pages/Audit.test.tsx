import { cleanup, fireEvent, render, screen } from '@testing-library/react'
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
      stretches: Array.from({ length: fixture.count }, (_, i) => ({
        kind: 'unexplained',
        lane: 'cpu',
        start: 100 + i * 100,
        end: 150 + i * 100,
        harm: i % 2 === 1,
        processes: [],
        actor: null,
        waiting: false,
        records: [],
        events: [],
        workload_class: null,
        groups: [],
        advice: [],
        near: null,
      })),
    },
  }),
}))
vi.mock('../components/SignalChart', () => ({
  default: ({ marks = [], onMarkClick }: { marks?: Mark[]; onMarkClick?: (key: string) => void }) => (
    <div>
      {marks.map((m) => (
        <button key={m.key} onClick={() => onMarkClick?.(m.key)}>
          Marker {m.label}
        </button>
      ))}
    </div>
  ),
}))
afterEach(() => {
  cleanup()
  fixture.count = 2
})
it('keeps chart markers restricted to cards visible under the harm filter', () => {
  render(
    <MemoryRouter initialEntries={['/hosts/laptop/audit']}>
      <Routes>
        <Route path="/hosts/:host/audit" element={<Audit />} />
      </Routes>
    </MemoryRouter>,
  )
  expect(screen.getByRole('button', { name: 'Marker 1' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Marker 2' })).toBeInTheDocument()
  fireEvent.click(screen.getByLabelText('только то, что мешало'))
  expect(screen.queryByRole('button', { name: 'Marker 1' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Marker 2' })).toBeInTheDocument()
  const target = document.querySelector('article')!
  const scroll = vi.fn()
  target.scrollIntoView = scroll
  fireEvent.click(screen.getByRole('button', { name: 'Marker 2' }))
  expect(scroll).toHaveBeenCalled()
})

it('keeps the selected interval when opening a metric', () => {
  render(
    <MemoryRouter initialEntries={['/hosts/laptop/audit?range=15m']}>
      <Routes>
        <Route path="/hosts/:host/audit" element={<Audit />} />
      </Routes>
    </MemoryRouter>,
  )
  const cpu = screen.getByRole('link', { name: /^CPU$/ })
  const url = new URL(cpu.getAttribute('href')!, 'http://localhost')
  expect(url.searchParams.get('range')).toBe('15m')
})

it('reveals and scrolls to a marker card on another page', () => {
  fixture.count = 60
  const scroll = vi.fn()
  Object.defineProperty(Element.prototype, 'scrollIntoView', { configurable: true, value: scroll })
  try {
    render(
      <MemoryRouter initialEntries={['/hosts/laptop/audit']}>
        <Routes>
          <Route path="/hosts/:host/audit" element={<Audit />} />
        </Routes>
      </MemoryRouter>,
    )
    expect(screen.getByText('1–25 из 60')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /^Marker 1$/ }))
    expect(screen.getByText('51–60 из 60')).toBeInTheDocument()
    expect(scroll).toHaveBeenCalledWith({ block: 'start' })
    fireEvent.click(screen.getByLabelText('только то, что мешало'))
    expect(screen.getByText('1–25 из 30')).toBeInTheDocument()
  } finally {
    Reflect.deleteProperty(Element.prototype, 'scrollIntoView')
  }
})

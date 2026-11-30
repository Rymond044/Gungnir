import { act, cleanup, renderHook } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, expect, it, vi } from 'vitest'
import { useShownInterval } from './interval'
import { pageInterval, useClientPage, usePagination } from './pagination'

afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

it('anchors relative history while paging and resets it on page size or interval changes', () => {
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-11-30T10:00:00Z'))
  const { result } = renderHook(
    () => ({ pagination: usePagination(), shown: useShownInterval('1h', Date.now()) }),
    { wrapper: ({ children }) => <MemoryRouter>{children}</MemoryRouter> },
  )
  act(() => result.current.pagination.onPage(2))
  const anchor = result.current.pagination.anchor
  expect(anchor).toBe('2026-11-30T10:00:00.000Z')
  vi.setSystemTime(new Date('2026-11-30T10:05:00Z'))
  act(() => result.current.pagination.onPage(3))
  expect(result.current.pagination.anchor).toBe(anchor)
  expect(pageInterval(result.current.shown.interval, anchor)).toEqual({
    since: '2026-11-30T09:00:00.000Z',
    until: anchor,
  })
  act(() => result.current.pagination.onSize(10))
  expect(result.current.pagination).toMatchObject({ page: 1, size: 10, anchor: undefined })
  act(() => result.current.pagination.onPage(2))
  act(() => result.current.shown.setRange('6h'))
  expect(result.current.pagination).toMatchObject({ page: 1, size: 10, anchor: undefined })
})

it('retains explicit history bounds when changing pages', () => {
  const { result } = renderHook(() => usePagination(), {
    wrapper: ({ children }) => (
      <MemoryRouter initialEntries={['/?since=2026-11-29T09:00:00Z&until=2026-11-29T10:00:00Z']}>
        {children}
      </MemoryRouter>
    ),
  })
  act(() => result.current.onPage(2))
  expect(result.current.anchor).toBeUndefined()
  expect(result.current.offset).toBe(25)
})

it('clamps shrinking lists and resets the page when the filter scope or size changes', () => {
  const { result, rerender } = renderHook(({ items, scope }) => useClientPage(items, scope), {
    initialProps: { items: Array.from({ length: 60 }, (_, i) => i), scope: 'all' },
  })
  act(() => result.current.props.onPage(3))
  expect(result.current.rows).toHaveLength(10)
  rerender({ items: [1, 2, 3], scope: 'all' })
  expect(result.current.props.page).toBe(1)
  expect(result.current.rows).toEqual([1, 2, 3])
  rerender({ items: Array.from({ length: 60 }, (_, i) => i), scope: 'filtered' })
  expect(result.current.props.page).toBe(1)
  act(() => result.current.props.onPage(2))
  act(() => result.current.props.onSize(10))
  expect(result.current.props).toMatchObject({ page: 1, size: 10 })
  expect(result.current.rows).toHaveLength(10)
})

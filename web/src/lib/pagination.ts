import { useCallback, useState } from 'react'
import { useSearchParams } from 'react-router'
import type { PaginationProps } from '../components/Pagination'
import { PAGE_SIZES } from './pageNumbers'

export interface Page<T> {
  rows: T[]
  total: number
  offset: number
  limit: number
}

export function usePagination() {
  const [params, setParams] = useSearchParams()
  const raw = Number(params.get('page') ?? 1)
  const page = Number.isSafeInteger(raw) && raw > 0 ? Math.min(raw, 1_000_000) : 1
  const requestedSize = Number(params.get('size') ?? 25)
  const size = PAGE_SIZES.find((n) => n === requestedSize) ?? 25
  const value = params.get('list_until')
  const anchor = value && Number.isFinite(Date.parse(value)) ? value : undefined
  const change = (nextPage: number, nextSize: number) => {
    const next = new URLSearchParams(params)
    if (nextPage === 1) next.delete('page')
    else next.set('page', String(nextPage))
    if (nextSize === 25) next.delete('size')
    else next.set('size', String(nextSize))
    if (nextPage === 1) next.delete('list_until')
    else if (!next.has('list_until') && !next.has('until')) next.set('list_until', new Date().toISOString())
    setParams(next)
  }
  return {
    page,
    size,
    offset: (page - 1) * size,
    anchor,
    onPage: (p: number) => change(p, size),
    onSize: (n: number) => change(1, n),
  }
}

export function useClientPage<T>(items: T[], scope = '') {
  const [selection, setSelection] = useState({ page: 1, size: 25, scope })
  const size = selection.size
  const page = Math.min(
    selection.scope === scope ? selection.page : 1,
    Math.max(1, Math.ceil(items.length / size)),
  )
  const onPage = useCallback((page: number) => setSelection({ page, size, scope }), [size, scope])
  const onSize = useCallback((size: number) => setSelection({ page: 1, size, scope }), [scope])
  const props: PaginationProps = { page, size, total: items.length, onPage, onSize }
  return { rows: items.slice((page - 1) * size, page * size), props }
}

export function pageInterval(interval: { since: string; until: string }, anchor?: string) {
  if (!anchor) return interval
  const width = Date.parse(interval.until) - Date.parse(interval.since)
  return { since: new Date(Date.parse(anchor) - width).toISOString(), until: anchor }
}

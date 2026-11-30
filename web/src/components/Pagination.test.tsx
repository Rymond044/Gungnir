import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import Pagination from './Pagination'
import { pageNumbers } from '../lib/pageNumbers'
afterEach(cleanup)
it('shows a bounded page range, the total, and navigation to the last page', () => {
  const onPage = vi.fn()
  render(<Pagination page={10} size={25} total={1000} onPage={onPage} onSize={vi.fn()} />)
  expect(screen.getByText('226–250 из 1000')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Страница 10' })).toHaveAttribute('aria-current', 'page')
  fireEvent.click(screen.getByRole('button', { name: 'Страница 40' }))
  expect(onPage).toHaveBeenCalledWith(40)
  expect(pageNumbers(10, 40)).toEqual([1, 'gap', 9, 10, 11, 'gap', 40])
})
it('disables navigation during transitions and permits a smaller page size', () => {
  const onSize = vi.fn()
  const { rerender } = render(
    <Pagination page={1} size={25} total={80} busy onPage={vi.fn()} onSize={onSize} />,
  )
  expect(screen.getByRole('button', { name: 'Следующая страница' })).toBeDisabled()
  rerender(<Pagination page={1} size={25} total={80} onPage={vi.fn()} onSize={onSize} />)
  expect(screen.getByRole('button', { name: 'Предыдущая страница' })).toBeDisabled()
  fireEvent.change(screen.getByLabelText('Записей на странице'), { target: { value: '10' } })
  expect(onSize).toHaveBeenCalledWith(10)
})
it('does not add controls to an empty or short list', () => {
  render(<Pagination page={1} size={25} total={5} onPage={vi.fn()} onSize={vi.fn()} />)
  expect(screen.queryByRole('navigation')).not.toBeInTheDocument()
})

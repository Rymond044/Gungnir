import { PAGE_SIZES, pageNumbers } from '../lib/pageNumbers'
import styles from './Pagination.module.css'

export interface PaginationProps {
  page: number
  size: number
  total: number
  onPage: (page: number) => void
  onSize: (size: number) => void
  busy?: boolean
  name?: string
}

export default function Pagination({
  page,
  size,
  total,
  onPage,
  onSize,
  busy = false,
  name = 'Страницы',
}: PaginationProps) {
  if (total <= 10) return null
  const pages = Math.max(1, Math.ceil(total / size))
  const current = Math.min(Math.max(1, page), pages)
  return (
    <nav className={styles.bar} aria-label={name} aria-busy={busy}>
      <span className={styles.count}>
        {(current - 1) * size + 1}–{Math.min(current * size, total)} из {total}
      </span>
      {total > 10 && (
        <label className={styles.size}>
          По{' '}
          <select
            aria-label="Записей на странице"
            value={size}
            disabled={busy}
            onChange={(e) => onSize(Number(e.target.value))}
          >
            {PAGE_SIZES.map((n) => (
              <option key={n} value={n}>
                {n}
              </option>
            ))}
          </select>
        </label>
      )}
      {pages > 1 && (
        <div className={styles.pages}>
          <button
            type="button"
            aria-label="Предыдущая страница"
            disabled={busy || current === 1}
            onClick={() => onPage(current - 1)}
          >
            ‹
          </button>
          {pageNumbers(current, pages).map((p, i) =>
            p === 'gap' ? (
              <span key={`gap-${i}`} className={styles.gap}>
                …
              </span>
            ) : (
              <button
                type="button"
                key={p}
                aria-label={`Страница ${p}`}
                aria-current={p === current ? 'page' : undefined}
                disabled={busy || p === current}
                onClick={() => onPage(p)}
              >
                {p}
              </button>
            ),
          )}
          <button
            type="button"
            aria-label="Следующая страница"
            disabled={busy || current === pages}
            onClick={() => onPage(current + 1)}
          >
            ›
          </button>
        </div>
      )}
    </nav>
  )
}

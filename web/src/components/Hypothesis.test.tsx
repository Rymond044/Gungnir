import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import type { FoundSymptom } from '../api/types'
import { Symptom } from './Hypothesis'

afterEach(cleanup)

it.each([undefined, 'onset', 'overlap'] as const)('explains explicit state timing, timing=%s', (timing) => {
  const symptom: FoundSymptom = {
    kind: 'anomaly',
    names: ['cpu.idle_ratio'],
    role: 'host',
    strength: 'characteristic',
    leading: false,
    impact: false,
    window: [-15, 30],
    timing,
    source: 'Saved rule source',
    status: 'unobservable',
    evidence: null,
  }
  render(<Symptom s={symptom} host="laptop" offset={0} />)
  if (timing === 'overlap') {
    expect(screen.getByText(/состояние пересекает это окно/)).toBeInTheDocument()
  } else {
    expect(screen.queryByText(/состояние пересекает это окно/)).not.toBeInTheDocument()
  }
})

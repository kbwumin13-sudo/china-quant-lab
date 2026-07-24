import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { RecommendationItem, RecommendationResponse, RecommendationStatus } from '../api/types'
import { RecommendationsView } from './RecommendationsView'

afterEach(() => cleanup())

const item = (code: string, status: RecommendationStatus): RecommendationItem => ({
  code,
  name: `测试股票${code}`,
  action: code === '1' ? 'BUY' : 'WATCH',
  score: 86.5,
  confidence: .84,
  reason: '趋势与估值信号一致',
  riskFlags: code === '2' ? ['HIGH_VOLATILITY'] : [],
  currentPrice: 10.25,
  signal: 'WATCH',
  forecast: { status, engine: 'local', model: 'linear-v2', modelRevision: 'r3', dataAsOf: '2026-07-23', generatedAt: '2026-07-24T09:30:00+08:00', horizon: 5, lookback: 120, predictedReturnPercent: 3.4, predictedVolatilityPercent: 1.8, cacheHit: false, points: [] },
})

describe('AI recommendation view', () => {
  it('renders a dense summary, all forecast states, and selects a row', async () => {
    const onSelect = vi.fn()
    const recommendations: RecommendationResponse = { items: [item('1', 'ready'), item('2', 'degraded'), item('3', 'stale'), item('4', 'unavailable')], total: 4, updatedAt: '2026-07-24T09:30:00+08:00', summary: { BUY: 1, SELL: 0, HOLD: 0, WATCH: 3, NO_DATA: 0 }, model: { engine: 'local', model: 'linear-v2', status: 'ready' } }
    render(<RecommendationsView recommendations={recommendations} loading={false} refreshing={false} onRefresh={() => undefined} onSelect={onSelect}/>)
    expect(screen.getByRole('heading', { name: 'AI 建议' })).toBeInTheDocument()
    expect(screen.getByText('模型就绪')).toBeInTheDocument()
    expect(screen.getAllByText('+3.40%')).toHaveLength(4)
    expect(screen.getAllByText('降级')).toHaveLength(1)
    expect(screen.getAllByText('已过期')).toHaveLength(1)
    expect(screen.getAllByText('不可用')).toHaveLength(1)
    await userEvent.click(screen.getByText('测试股票1'))
    expect(onSelect).toHaveBeenCalledWith(recommendations.items[0])
  })

  it('shows an explicit unavailable state and exposes icon refresh controls', async () => {
    const onRefresh = vi.fn()
    const recommendations: RecommendationResponse = { items: [], total: 0, updatedAt: null, summary: { BUY: 0, SELL: 0, HOLD: 0, WATCH: 0, NO_DATA: 0 }, model: { engine: '', model: '', status: 'unavailable' } }
    render(<RecommendationsView recommendations={recommendations} loading={false} refreshing={false} onRefresh={onRefresh} onSelect={() => undefined}/>)
    expect(screen.getByText('预测服务不可用')).toBeInTheDocument()
    const refresh = screen.getByRole('button', { name: '刷新 AI 预测' })
    expect(refresh).toHaveAttribute('title', '刷新 AI 预测')
    await userEvent.click(refresh)
    expect(onRefresh).toHaveBeenCalledOnce()
  })
})

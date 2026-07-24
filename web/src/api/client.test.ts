import { afterEach, describe, expect, it, vi } from 'vitest'
import { getRecommendations, normalizeBacktests, normalizeMarket, normalizePaper, normalizeRecommendations, normalizeRecommendationStatus, normalizeStatus, normalizeStock, refreshForecasts } from './client'

afterEach(() => vi.unstubAllGlobals())

describe('backend contract normalization', () => {
  it('maps snake-case market rows and stale cache semantics', () => {
    const result = normalizeMarket({ total: 1, page: 1, page_size: 50, updated_at: '2026-07-10', summary: { up: 0, down: 1, flat: 0 }, items: [{ code: '600000', name: '浦发银行', price: 8, previous_close: 8.1, change: -.1, change_pct: -1.23, source: 'local-cache', quote_time: '2026-07-10', received_at: '2026-07-13', market_status: 'historical', is_stale: true, signal: 'NO_DATA', signal_reason: '行情数据已过期', risk_status: 'STALE_QUOTE' }] })
    expect(result.pageSize).toBe(50)
    expect(result.items[0]).toMatchObject({ previousClose: 8.1, changePercent: -1.23, stale: true, source: 'local-cache' })
    expect(result.items[0].signal).toMatchObject({ signal: 'NO_DATA', reason: '行情数据已过期', riskFlags: ['STALE_QUOTE'] })
  })

  it('maps detail history arrays and signal fields', () => {
    const result = normalizeStock({ quote: { code: '000001', name: '平安银行', price: 10, is_stale: false }, signal: { action: 'BUY', reason: '估值触发', current_pb: .8, pb_lower: .9, pb_middle: 1.2, roe: 12, history_date: '2026-07-10', risk_status: 'OK' }, history: { dates: ['2026-07-09'], close: [9.8], pb: [.79], roe: [12] } })
    expect(result.signal).toMatchObject({ signal: 'BUY', pb: .8, lowerBand: .9, upperBand: 1.2, dataDate: '2026-07-10' })
    expect(result.history[0]).toMatchObject({ date: '2026-07-09', price: 9.8, pb: .79 })
  })

  it('maps recommendation metadata, metrics, points, and service states', () => {
    const result = normalizeRecommendations({ updated_at: '2026-07-24T09:30:00+08:00', total: 1, summary: { BUY: 1 }, model: { engine: 'local', model: 'linear-v2', status: 'healthy' }, items: [{ code: '000001', name: '平安银行', action: 'BUY', score: '87.5', confidence: .82, reason: '趋势和估值共振', risk_flags: ['HIGH_VOLATILITY'], current_price: 10.25, signal: { action: 'WATCH' }, forecast: { status: 'cached', engine: 'local', model: 'linear-v2', model_revision: 'r3', data_as_of: '2026-07-23', generated_at: '2026-07-24T09:29:00+08:00', horizon: 5, lookback: 120, predicted_return_pct: 3.4, predicted_volatility_pct: 1.8, cache_hit: true, points: [{ date: '2026-07-25', open: '10.25', high: 10.8, low: 10.1, close: 10.6, volume: 1000, amount: 10600 }] } }] })
    expect(result).toMatchObject({ total: 1, updatedAt: '2026-07-24T09:30:00+08:00', summary: { BUY: 1, SELL: 0 }, model: { engine: 'local', model: 'linear-v2', status: 'ready' } })
    expect(result.items[0]).toMatchObject({ action: 'BUY', signal: 'WATCH', score: 87.5, confidence: .82, currentPrice: 10.25, riskFlags: ['HIGH_VOLATILITY'], forecast: { status: 'stale', modelRevision: 'r3', predictedReturnPercent: 3.4, predictedVolatilityPercent: 1.8, cacheHit: true } })
    expect(result.items[0].forecast.points[0]).toMatchObject({ date: '2026-07-25', open: 10.25, close: 10.6, amount: 10600 })
    expect(normalizeRecommendationStatus('partial')).toBe('degraded')
    expect(normalizeRecommendationStatus('failed')).toBe('unavailable')
  })

  it('normalizes the optional stock recommendation and forecast API calls', async () => {
    const stock = normalizeStock({ quote: { code: '600000' }, signal: {}, history: {}, recommendation: { code: '600000', action: 'HOLD', signal: 'NO_DATA', forecast: { status: 'not_ready' } } })
    expect(stock.recommendation).toMatchObject({ code: '600000', action: 'HOLD', signal: 'NO_DATA', forecast: { status: 'unavailable' } })

    const fetchMock = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => ({ items: [], model: { status: 'ready' } }) })
    vi.stubGlobal('fetch', fetchMock)
    await getRecommendations(12)
    await refreshForecasts({ limit: 12, horizon: 7, force: true })
    expect(fetchMock.mock.calls[0][0]).toBe('/api/recommendations?limit=12')
    expect(fetchMock.mock.calls[1][0]).toBe('/api/forecasts/refresh')
    expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toEqual({ limit: 12, horizon: 7, force: true })
  })

  it('maps backtest metrics and system jobs', () => {
    const backtest = normalizeBacktests({ strategy: { pb_period: 500 }, runs: [{ id: 'validation/000001_metrics', name: '000001', metrics: { total_return: .42, max_drawdown: -.34, trade_count: 9 }, equity: [{ date: '2024-01-02', equity: '100000' }, { date: '2024-01-03', equity: '90000' }], trades: [{ ref: '1', bar_close: '20', return_pct: '0.03' }] }, { id: 'validation/600000_metrics', name: '600000', metrics: { total_return: .12 }, equity: [], trades: [] }] })
    expect(backtest.runs).toHaveLength(2)
    expect(backtest.runs[0].stats).toMatchObject({ totalReturn: .42, maxDrawdown: -.34, trades: 9 })
    expect(backtest.runs[0].equity[1].equity).toBe(90000)
    expect(backtest.runs[0].equity[1].drawdown).toBeCloseTo(-.1)
    expect(backtest.runs[0].trades[0].returnRate).toBe(.03)
    expect(normalizeStatus({ market_count: 2, signal_covered: 1, stale_count: 0, jobs: [], acquisition: { status: 'running', completed: 2986, total: 5455, progress_pct: 54.74, success: 2986, running: 2, queued: 2467, failed: 0, parquet_files: 2986, rate_per_minute: 9.6, active_symbols: ['sz.001389'] } })).toMatchObject({ status: 'healthy', coverageCount: 1, totalCount: 2, failedCount: 0, acquisition: { completed: 2986, progressPercent: 54.74, parquetFiles: 2986 } })
  })

  it('maps paper account positions and orders', () => {
    const paper = normalizePaper({ account: { enabled: true, initial_cash: 1000000, cash: 900000, market_value: 110000, equity: 1010000, total_return: .01, unrealized_pnl: 10000, realized_pnl: 0, commission: .0003, slippage: .0001, max_position_fraction: .1 }, positions: [{ code: '000001', name: '平安银行', quantity: 10000, average_cost: 10, current_price: 11, market_value: 110000, unrealized_pnl: 10000, unrealized_pnl_pct: .1 }], orders: [{ id: 1, code: '000001', name: '平安银行', side: 'BUY', quantity: 10000, requested_price: 9.99, fill_price: 10, commission: 30, realized_pnl: null, reason: '买入', created_at: '2026-07-14T10:00:00+08:00' }] })
    expect(paper.account).toMatchObject({ enabled: true, equity: 1010000, totalReturn: .01 })
    expect(paper.positions[0]).toMatchObject({ code: '000001', averageCost: 10, unrealizedPnlPercent: .1 })
    expect(paper.orders[0]).toMatchObject({ side: 'BUY', commission: 30 })
  })
})

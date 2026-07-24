import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it } from 'vitest'
import type { BacktestResponse, PaperPortfolio, SystemStatus } from '../api/types'
import { BacktestView, HealthView, PaperView } from './OtherViews'

afterEach(() => cleanup())

const backtests: BacktestResponse = {
  runs: [
    { id: 'validation/000001_metrics', name: '000001', updatedAt: '2026-07-14T11:00:00+08:00', parameters: {}, stats: { totalReturn: .33, annualReturn: .06, maxDrawdown: -.31, winRate: 0, trades: 9 }, equity: [{ date: '2024-01-01', equity: 100000, drawdown: 0 }], trades: [] },
    { id: 'validation/600519_metrics', name: '600519', updatedAt: '2026-07-14T11:01:00+08:00', parameters: {}, stats: { totalReturn: .47, annualReturn: .08, maxDrawdown: -.34, winRate: 0, trades: 12 }, equity: [{ date: '2024-01-01', equity: 147235, drawdown: 0 }], trades: [] },
  ],
}

describe('operational dashboard views', () => {
  it('switches between downloaded-stock backtest runs', async () => {
    const user = userEvent.setup()
    render(<BacktestView backtest={backtests} demo={false}/>)
    expect(screen.getByText('+33.00%')).toBeInTheDocument()
    await user.selectOptions(screen.getByLabelText('选择回测结果'), 'validation/600519_metrics')
    expect(screen.getByText('+47.00%')).toBeInTheDocument()
  })

  it('renders live acquisition progress', () => {
    const status: SystemStatus = { status: 'healthy', quoteTime: null, historyDate: null, coverageCount: 2000, totalCount: 3000, failedCount: 0, refreshing: false, lastRefreshAt: null, nextRefreshAt: null, message: '历史数据正在持续接入', acquisition: { status: 'running', completed: 2986, total: 5455, progressPercent: 54.74, success: 2986, running: 2, queued: 2467, failed: 0, parquetFiles: 2986, ratePerMinute: 9.6, activeSymbols: [], sampledAt: null } }
    render(<HealthView status={status} demo={false} onRefresh={() => undefined}/>)
    expect(screen.getByText('54.7%')).toBeInTheDocument()
    expect(screen.getByText('2,986 / 5,455 只')).toBeInTheDocument()
    expect(screen.getByText('9.6 只/分钟')).toBeInTheDocument()
  })

  it('renders paper equity and toggles execution', async () => {
    const user = userEvent.setup()
    let toggled = false
    const paper: PaperPortfolio = { account: { enabled: true, initialCash: 1000000, cash: 900000, marketValue: 110000, equity: 1010000, totalReturn: .01, unrealizedPnl: 10000, realizedPnl: 0, commission: .0003, slippage: .0001, maxPositionFraction: .1, maxGrossFraction: .5, maxPositions: 5 }, positions: [{ code: '000001', name: '平安银行', quantity: 10000, averageCost: 10, currentPrice: 11, marketValue: 110000, unrealizedPnl: 10000, unrealizedPnlPercent: .1 }], orders: [{ id: 1, code: '000001', name: '平安银行', side: 'BUY', quantity: 10000, requestedPrice: 9.99, fillPrice: 10, commission: 30, realizedPnl: null, reason: '买入', quoteTime: null, createdAt: '2026-07-14T10:00:00+08:00' }] }
    render(<PaperView paper={paper} demo={false} onToggle={() => { toggled = true }}/>)
    expect(screen.getByText('¥ 1,010,000.00')).toBeInTheDocument()
    expect(screen.getAllByText('平安银行')).toHaveLength(2)
    await user.click(screen.getByRole('button', { name: /暂停模拟/ }))
    expect(toggled).toBe(true)
  })
})

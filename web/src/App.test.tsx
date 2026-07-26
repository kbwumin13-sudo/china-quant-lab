import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { App } from './App'

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')))
})
afterEach(() => cleanup())

describe('quant dashboard', () => {
  it('shows an explicit offline empty state without fake quotes', async () => {
    render(<App />)
    expect(await screen.findByText(/暂无行情数据/)).toBeInTheDocument()
    expect(screen.getByText('API 离线 · 无行情')).toBeInTheDocument()
    expect(screen.getByText(/当前没有可展示的数据/)).toBeInTheDocument()
  })

  it('updates the market search input', async () => {
    const user = userEvent.setup()
    render(<App />)
    const input = screen.getByLabelText('搜索股票')
    await user.type(input, '招商银行')
    await waitFor(() => expect(input).toHaveValue('招商银行'))
  })

  it('opens a position form from portfolio navigation', async () => {
    const user = userEvent.setup()
    render(<App />)
    await user.click(screen.getByRole('button', { name: '持仓' }))
    await user.click(await screen.findByRole('button', { name: /新增持仓/ }))
    expect(await screen.findByText(/API 离线，无法新增持仓/)).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: '新增持仓' })).not.toBeInTheDocument()
  })

  it('opens the dedicated AI recommendation view with an unavailable state', async () => {
    const user = userEvent.setup()
    render(<App />)
    await user.click(screen.getByRole('button', { name: 'AI 建议' }))
    expect(await screen.findByRole('heading', { name: 'AI 建议' })).toBeInTheDocument()
    expect(await screen.findByText('预测服务不可用')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '刷新 AI 预测' })).toHaveAttribute('title', '刷新 AI 预测')
  })
})

import type { ApiResult, BacktestResponse, ForecastRefreshOptions, ForecastSnapshot, MarketQuery, MarketResponse, MarketRow, PaperPortfolio, PortfolioPosition, QuoteSnapshot, RecommendationItem, RecommendationResponse, RecommendationStatus, SignalSnapshot, SignalType, StockDetail, SystemStatus } from './types'

type AnyRecord = Record<string, any>

export const emptyMarket: MarketResponse = { items: [], total: 0, page: 1, pageSize: 20, quoteTime: null, historyDate: null, coverage: 0, advanceCount: 0, declineCount: 0, flatCount: 0 }
export const emptyRecommendations: RecommendationResponse = { items: [], total: 0, updatedAt: null, summary: { BUY: 0, SELL: 0, HOLD: 0, WATCH: 0, NO_DATA: 0 }, model: { engine: '', model: '', status: 'unavailable' } }
const emptyBacktest: BacktestResponse = { runs: [] }
export const emptyPaper: PaperPortfolio = { account: { enabled: false, initialCash: 0, cash: 0, marketValue: 0, equity: 0, totalReturn: 0, unrealizedPnl: 0, realizedPnl: 0, commission: 0, slippage: 0, maxPositionFraction: 0, maxGrossFraction: 0, maxPositions: 0 }, positions: [], orders: [] }
const offlineStatus: SystemStatus = { status: 'offline', quoteTime: null, historyDate: null, coverageCount: 0, totalCount: 0, failedCount: 0, refreshing: false, lastRefreshAt: null, nextRefreshAt: null, message: 'API 未连接，无法读取本地行情缓存', acquisition: null }

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, { ...init, headers: { 'Content-Type': 'application/json', ...init?.headers } })
  if (!response.ok) throw new Error(`HTTP ${response.status}`)
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

async function withFallback<T>(loader: () => Promise<T>, fallback: T): Promise<ApiResult<T>> {
  try { return { data: await loader(), demo: false } }
  catch (error) { return { data: fallback, demo: true, error: error instanceof Error ? error.message : 'API unavailable' } }
}

function quoteFromRaw(raw: AnyRecord): QuoteSnapshot {
  return { code: String(raw.code ?? ''), name: String(raw.name ?? raw.code ?? ''), industry: raw.industry ?? '', price: raw.price ?? null, previousClose: raw.previous_close ?? null, change: raw.change ?? null, changePercent: raw.change_pct ?? null, open: raw.open ?? null, high: raw.high ?? null, low: raw.low ?? null, volume: raw.volume ?? null, amount: raw.amount ?? null, source: raw.source ?? 'unknown', quoteTime: raw.quote_time ?? null, receivedAt: raw.received_at ?? '', marketStatus: raw.market_status ?? 'unknown', stale: Boolean(raw.is_stale) }
}

function signalFromRaw(raw: AnyRecord, code: string): SignalSnapshot {
  const action = (raw.action ?? raw.signal ?? 'NO_DATA') as SignalType
  const riskStatus = raw.risk_status ?? 'NO_SIGNAL'
  return { code, signal: action, reason: raw.reason ?? raw.signal_reason ?? '尚未计算信号', pb: raw.current_pb ?? null, lowerBand: raw.pb_lower ?? null, upperBand: raw.pb_upper ?? raw.pb_middle ?? null, lowerDistance: raw.distance_to_lower ?? null, upperDistance: raw.distance_to_upper ?? null, roe: raw.roe ?? null, dataDate: raw.history_date ?? null, riskFlags: riskStatus === 'OK' ? [] : [String(riskStatus)] }
}

const signalTypes: SignalType[] = ['BUY', 'SELL', 'HOLD', 'WATCH', 'NO_DATA']

function normalizeSignalType(value: unknown, fallback: SignalType = 'NO_DATA'): SignalType {
  const normalized = String(value ?? '').toUpperCase() as SignalType
  return signalTypes.includes(normalized) ? normalized : fallback
}

export function normalizeRecommendationStatus(value: unknown, fallback: RecommendationStatus = 'unavailable'): RecommendationStatus {
  const normalized = String(value ?? '').toLowerCase().replace(/[-\s]+/g, '_')
  if (['ready', 'ok', 'healthy', 'available', 'success', 'completed'].includes(normalized)) return 'ready'
  if (['degraded', 'partial', 'fallback', 'limited'].includes(normalized)) return 'degraded'
  if (['stale', 'cached', 'expired', 'outdated'].includes(normalized)) return 'stale'
  if (['unavailable', 'offline', 'disabled', 'missing', 'failed', 'error', 'no_data', 'not_ready'].includes(normalized)) return 'unavailable'
  return fallback
}

function nullableNumber(value: unknown): number | null {
  if (value == null || value === '') return null
  const number = Number(value)
  return Number.isFinite(number) ? number : null
}

function normalizeForecast(raw: AnyRecord = {}): ForecastSnapshot {
  const points = (Array.isArray(raw.points) ? raw.points : []).map((point: AnyRecord) => ({
    date: String(point.date ?? ''),
    open: nullableNumber(point.open),
    high: nullableNumber(point.high),
    low: nullableNumber(point.low),
    close: nullableNumber(point.close),
    volume: nullableNumber(point.volume),
    amount: nullableNumber(point.amount),
  }))
  return {
    status: normalizeRecommendationStatus(raw.status, points.length ? 'ready' : 'unavailable'),
    engine: String(raw.engine ?? ''),
    model: String(raw.model ?? ''),
    modelRevision: String(raw.model_revision ?? raw.modelRevision ?? ''),
    dataAsOf: raw.data_as_of ?? raw.dataAsOf ?? null,
    generatedAt: raw.generated_at ?? raw.generatedAt ?? null,
    horizon: nullableNumber(raw.horizon),
    lookback: nullableNumber(raw.lookback),
    predictedReturnPercent: nullableNumber(raw.predicted_return_pct ?? raw.predictedReturnPercent),
    predictedVolatilityPercent: nullableNumber(raw.predicted_volatility_pct ?? raw.predictedVolatilityPercent),
    cacheHit: Boolean(raw.cache_hit ?? raw.cacheHit),
    points,
  }
}

export function normalizeRecommendationItem(raw: AnyRecord): RecommendationItem {
  const rawSignal = typeof raw.signal === 'object' && raw.signal !== null ? raw.signal.action ?? raw.signal.signal : raw.signal
  const signal = normalizeSignalType(rawSignal)
  return {
    code: String(raw.code ?? ''),
    name: String(raw.name ?? raw.code ?? ''),
    action: normalizeSignalType(raw.action, signal),
    score: nullableNumber(raw.score),
    confidence: nullableNumber(raw.confidence),
    reason: String(raw.reason ?? '模型未提供建议依据'),
    riskFlags: Array.isArray(raw.risk_flags ?? raw.riskFlags) ? (raw.risk_flags ?? raw.riskFlags).map(String) : [],
    currentPrice: nullableNumber(raw.current_price ?? raw.currentPrice),
    signal,
    forecast: normalizeForecast(raw.forecast ?? {}),
  }
}

export function normalizeRecommendations(raw: AnyRecord): RecommendationResponse {
  const source = raw.recommendations ?? raw.data ?? raw
  const items: RecommendationItem[] = (Array.isArray(source.items) ? source.items : []).map((item: AnyRecord) => normalizeRecommendationItem(item))
  const rawSummary = source.summary ?? {}
  const summary = Object.fromEntries(signalTypes.map(action => [action, Number(rawSummary[action] ?? items.filter(item => item.action === action).length)])) as Record<SignalType, number>
  const rawModel = source.model ?? {}
  const modelFallback = items.some(item => item.forecast.status === 'ready') ? 'ready' : items.length ? 'degraded' : 'unavailable'
  return {
    items,
    total: Number(source.total ?? items.length),
    updatedAt: source.updated_at ?? source.updatedAt ?? null,
    summary,
    model: {
      engine: String(rawModel.engine ?? items[0]?.forecast.engine ?? ''),
      model: String(rawModel.model ?? items[0]?.forecast.model ?? ''),
      status: normalizeRecommendationStatus(rawModel.status, modelFallback),
    },
  }
}

export function normalizeMarket(raw: AnyRecord): MarketResponse {
  const items: MarketRow[] = (raw.items ?? []).map((item: AnyRecord) => ({ ...quoteFromRaw(item), signal: signalFromRaw(item, String(item.code ?? '')) }))
  const summary = raw.summary ?? {}
  const covered = items.filter(item => item.signal.signal !== 'NO_DATA').length
  return { items, total: Number(raw.total ?? 0), page: Number(raw.page ?? 1), pageSize: Number(raw.page_size ?? 20), quoteTime: raw.updated_at ?? null, historyDate: items.map(item => item.signal.dataDate).filter(Boolean).sort().at(-1) ?? null, coverage: Number(raw.coverage ?? (items.length ? covered / items.length : 0)), advanceCount: Number(summary.up ?? 0), declineCount: Number(summary.down ?? 0), flatCount: Number(summary.flat ?? 0) }
}

export async function getMarket(query: MarketQuery): Promise<ApiResult<MarketResponse>> {
  const params = new URLSearchParams({ page: String(query.page), page_size: String(query.pageSize), sort_by: query.sort, sort_order: query.order })
  if (query.search) params.set('search', query.search)
  if (query.industry) params.set('industry', query.industry)
  if (query.direction) params.set('direction', query.direction)
  if (query.signal) params.set('signal', query.signal)
  if (query.dataStatus) params.set('data_status', query.dataStatus)
  return withFallback(async () => normalizeMarket(await request<AnyRecord>(`/api/market?${params}`)), { ...emptyMarket, page: query.page, pageSize: query.pageSize })
}

export async function getSignals(): Promise<ApiResult<MarketRow[]>> {
  return withFallback(async () => {
    const raw = await request<AnyRecord>('/api/signals')
    return (raw.items ?? []).map((item: AnyRecord) => ({
      ...quoteFromRaw(item),
      signal: signalFromRaw(item, String(item.code ?? '')),
    }))
  }, [])
}

export function normalizeStock(raw: AnyRecord): StockDetail {
  const quote = quoteFromRaw(raw.quote ?? {})
  const signal = signalFromRaw(raw.signal ?? {}, quote.code)
  const history = raw.history ?? {}, dates: string[] = history.dates ?? []
  return { quote, signal, history: dates.map((date, index) => ({ date, price: history.close?.[index] ?? 0, pb: history.pb?.[index] ?? null, lowerBand: signal.lowerBand, upperBand: signal.upperBand })), recommendation: raw.recommendation ? normalizeRecommendationItem(raw.recommendation) : null }
}

export const getStock = async (code: string) => normalizeStock(await request<AnyRecord>(`/api/stocks/${code}`))

export const getRecommendations = (limit = 50) => withFallback(async () => normalizeRecommendations(await request<AnyRecord>(`/api/recommendations?limit=${encodeURIComponent(limit)}`)), emptyRecommendations)

export const refreshForecasts = async (options: ForecastRefreshOptions) => normalizeRecommendations(await request<AnyRecord>('/api/forecasts/refresh', { method: 'POST', body: JSON.stringify(options) }))

function normalizePosition(raw: AnyRecord): PortfolioPosition {
  return { id: Number(raw.id), code: String(raw.code), name: String(raw.name), quantity: Number(raw.quantity), cost: Number(raw.cost), purchaseDate: raw.buy_date, currentPrice: raw.current_price ?? null, marketValue: raw.market_value ?? null, pnl: raw.pnl ?? null, pnlPercent: raw.pnl_pct ?? null }
}

export const getPortfolio = () => withFallback(async () => (await request<AnyRecord>('/api/portfolio')).items.map(normalizePosition), [])

export function normalizePaper(raw: AnyRecord): PaperPortfolio {
  const account = raw.account ?? {}
  return {
    account: { enabled: Boolean(account.enabled), initialCash: Number(account.initial_cash ?? 0), cash: Number(account.cash ?? 0), marketValue: Number(account.market_value ?? 0), equity: Number(account.equity ?? 0), totalReturn: Number(account.total_return ?? 0), unrealizedPnl: Number(account.unrealized_pnl ?? 0), realizedPnl: Number(account.realized_pnl ?? 0), commission: Number(account.commission ?? 0), slippage: Number(account.slippage ?? 0), maxPositionFraction: Number(account.max_position_fraction ?? 0), maxGrossFraction: Number(account.max_gross_fraction ?? 0), maxPositions: Number(account.max_positions ?? 0) },
    positions: (raw.positions ?? []).map((position: AnyRecord) => ({ code: String(position.code), name: String(position.name), quantity: Number(position.quantity), averageCost: Number(position.average_cost), currentPrice: Number(position.current_price), marketValue: Number(position.market_value), unrealizedPnl: Number(position.unrealized_pnl), unrealizedPnlPercent: Number(position.unrealized_pnl_pct) })),
    orders: (raw.orders ?? []).map((order: AnyRecord) => ({ id: Number(order.id), code: String(order.code), name: String(order.name), side: order.side as 'BUY' | 'SELL', quantity: Number(order.quantity), requestedPrice: Number(order.requested_price), fillPrice: Number(order.fill_price), commission: Number(order.commission), realizedPnl: order.realized_pnl == null ? null : Number(order.realized_pnl), reason: String(order.reason), quoteTime: order.quote_time ?? null, createdAt: String(order.created_at) })),
  }
}

export const getPaper = () => withFallback(async () => normalizePaper(await request<AnyRecord>('/api/paper')), emptyPaper)
export const configurePaper = async (enabled: boolean) => normalizePaper(await request<AnyRecord>('/api/paper/config', { method: 'PATCH', body: JSON.stringify({ enabled }) }))

export function normalizeBacktests(raw: AnyRecord): BacktestResponse {
  const runs = (raw.runs ?? []).map((run: AnyRecord, index: number) => {
    const metrics = run.metrics ?? {}
    let peak = 0
    const equity = (run.equity ?? []).map((point: AnyRecord) => {
      const value = Number(point.equity ?? 0)
      peak = Math.max(peak, value)
      return { date: String(point.date ?? ''), equity: value, drawdown: peak ? value / peak - 1 : 0 }
    })
    const trades = (run.trades ?? []).map((trade: AnyRecord) => ({
      date: String(trade.bar_close ?? trade.date ?? trade.ref ?? ''),
      code: String(trade.code ?? run.name ?? ''),
      side: 'SELL' as const,
      price: Number(trade.price ?? 0),
      returnRate: trade.return_pct == null ? null : Number(trade.return_pct),
    }))
    return {
      id: String(run.id ?? `${run.name ?? 'run'}-${index}`), name: String(run.name ?? ''), updatedAt: run.updated_at ?? null,
      parameters: raw.strategy ?? {},
      stats: { totalReturn: Number(metrics.total_return ?? 0), annualReturn: Number(metrics.annual_return ?? 0), maxDrawdown: Number(metrics.max_drawdown ?? 0), winRate: Number(metrics.win_rate ?? 0), trades: Number(metrics.trade_count ?? 0) },
      equity, trades,
    }
  })
  return { runs }
}
export const getBacktests = () => withFallback(async () => normalizeBacktests(await request<AnyRecord>('/api/backtests')), emptyBacktest)

export function normalizeStatus(raw: AnyRecord): SystemStatus {
  const jobs: AnyRecord[] = raw.jobs ?? [], latest = jobs[0] ?? {}, jobFailures = jobs.filter(job => job.status === 'error').length, stale = Number(raw.stale_count ?? 0), source = raw.acquisition
  const acquisition = source ? { status: String(source.status ?? 'unknown'), completed: Number(source.completed ?? 0), total: Number(source.total ?? 0), progressPercent: Number(source.progress_pct ?? 0), success: Number(source.success ?? 0), running: Number(source.running ?? 0), queued: Number(source.queued ?? 0), failed: Number(source.failed ?? 0), parquetFiles: Number(source.parquet_files ?? 0), ratePerMinute: Number(source.rate_per_minute ?? 0), activeSymbols: source.active_symbols ?? [], sampledAt: source.sampled_at ?? null } : null
  const failed = jobFailures + (acquisition?.failed ?? 0)
  return { status: failed || stale ? 'degraded' : 'healthy', quoteTime: null, historyDate: null, coverageCount: Number(raw.signal_covered ?? 0), totalCount: Number(raw.market_count ?? 0), failedCount: failed, refreshing: jobs.some(job => job.status === 'running'), lastRefreshAt: latest.updated_at ?? acquisition?.sampledAt ?? null, nextRefreshAt: latest.next_retry_at ?? null, message: jobFailures ? '行情刷新失败，正在保留本地缓存并退避重试' : stale ? `${stale} 只股票使用已过期缓存` : acquisition?.status === 'running' ? '历史数据正在持续接入' : '数据服务正常', acquisition }
}
export const getSystemStatus = () => withFallback(async () => normalizeStatus(await request<AnyRecord>('/api/system/status')), offlineStatus)
export const refreshSystem = async () => { const result = await request<AnyRecord>('/api/system/refresh', { method: 'POST' }); if (result.status === 'error') throw new Error(result.detail ?? 'refresh failed'); return normalizeStatus(await request<AnyRecord>('/api/system/status')) }

const positionPayload = (position: Partial<Omit<PortfolioPosition, 'id'>>) => ({ ...position, purchaseDate: undefined, currentPrice: undefined, marketValue: undefined, pnl: undefined, pnlPercent: undefined, buy_date: position.purchaseDate })
export const createPosition = async (position: Omit<PortfolioPosition, 'id'>) => normalizePosition(await request<AnyRecord>('/api/portfolio', { method: 'POST', body: JSON.stringify(positionPayload(position)) }))
export const updatePosition = async (id: number, position: Partial<PortfolioPosition>) => normalizePosition(await request<AnyRecord>(`/api/portfolio/${id}`, { method: 'PATCH', body: JSON.stringify(positionPayload(position)) }))
export const deletePosition = (id: number) => request<void>(`/api/portfolio/${id}`, { method: 'DELETE' })

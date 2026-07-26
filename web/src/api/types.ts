export type SignalType = 'BUY' | 'SELL' | 'HOLD' | 'WATCH' | 'NO_DATA'

export interface QuoteSnapshot {
  code: string
  name: string
  industry: string
  price: number | null
  previousClose: number | null
  change: number | null
  changePercent: number | null
  open: number | null
  high: number | null
  low: number | null
  volume: number | null
  amount: number | null
  source: string
  quoteTime: string | null
  receivedAt: string
  marketStatus: string
  stale: boolean
}

export interface SignalSnapshot {
  code: string
  signal: SignalType
  reason: string
  pb: number | null
  lowerBand: number | null
  upperBand: number | null
  lowerDistance: number | null
  upperDistance: number | null
  roe: number | null
  dataDate: string | null
  riskFlags: string[]
}

export interface MarketRow extends QuoteSnapshot { signal: SignalSnapshot }

export interface MarketResponse {
  items: MarketRow[]
  total: number
  page: number
  pageSize: number
  quoteTime: string | null
  historyDate: string | null
  coverage: number
  advanceCount: number
  declineCount: number
  flatCount: number
}

export type RecommendationStatus = 'ready' | 'degraded' | 'stale' | 'unavailable'

export interface ForecastPoint {
  date: string
  open: number | null
  high: number | null
  low: number | null
  close: number | null
  volume: number | null
  amount: number | null
}

export interface ForecastSnapshot {
  status: RecommendationStatus
  engine: string
  model: string
  modelRevision: string
  dataAsOf: string | null
  generatedAt: string | null
  horizon: number | null
  lookback: number | null
  predictedReturnPercent: number | null
  predictedVolatilityPercent: number | null
  cacheHit: boolean
  points: ForecastPoint[]
}

export interface RecommendationItem {
  code: string
  name: string
  action: SignalType
  score: number | null
  confidence: number | null
  reason: string
  riskFlags: string[]
  currentPrice: number | null
  signal: SignalType
  forecast: ForecastSnapshot
}

export interface RecommendationResponse {
  items: RecommendationItem[]
  total: number
  updatedAt: string | null
  summary: Record<SignalType, number>
  model: {
    engine: string
    model: string
    status: RecommendationStatus
  }
}

export interface ForecastRefreshOptions {
  limit: number
  horizon: number
  force: boolean
}

export interface StockDetail {
  quote: QuoteSnapshot
  signal: SignalSnapshot
  history: Array<{ date: string; price: number; pb: number | null; lowerBand: number | null; upperBand: number | null }>
  recommendation: RecommendationItem | null
}

export interface PortfolioPosition {
  id: number
  code: string
  name: string
  quantity: number
  cost: number
  purchaseDate: string
  currentPrice?: number | null
  marketValue?: number | null
  pnl?: number | null
  pnlPercent?: number | null
}

export interface PaperPosition {
  code: string
  name: string
  quantity: number
  averageCost: number
  currentPrice: number
  marketValue: number
  unrealizedPnl: number
  unrealizedPnlPercent: number
}

export interface PaperOrder {
  id: number
  code: string
  name: string
  side: 'BUY' | 'SELL'
  quantity: number
  requestedPrice: number
  fillPrice: number
  commission: number
  realizedPnl: number | null
  reason: string
  quoteTime: string | null
  createdAt: string
}

export interface PaperPortfolio {
  account: {
    enabled: boolean
    initialCash: number
    cash: number
    marketValue: number
    equity: number
    totalReturn: number
    unrealizedPnl: number
    realizedPnl: number
    commission: number
    slippage: number
    maxPositionFraction: number
    maxGrossFraction: number
    maxPositions: number
  }
  positions: PaperPosition[]
  orders: PaperOrder[]
}

export interface BacktestRun {
  id: string
  name: string
  updatedAt: string | null
  parameters: Record<string, string | number>
  stats: { totalReturn: number; annualReturn: number; maxDrawdown: number; winRate: number; trades: number }
  equity: Array<{ date: string; equity: number; drawdown: number }>
  trades: Array<{ date: string; code: string; side: 'BUY' | 'SELL'; price: number; returnRate: number | null }>
}

export interface BacktestResponse { runs: BacktestRun[] }

export interface AcquisitionStatus {
  status: string
  completed: number
  total: number
  progressPercent: number
  success: number
  running: number
  queued: number
  failed: number
  parquetFiles: number
  ratePerMinute: number
  activeSymbols: string[]
  sampledAt: string | null
}

export interface SystemStatus {
  status: 'healthy' | 'degraded' | 'offline'
  quoteTime: string | null
  historyDate: string | null
  coverageCount: number
  totalCount: number
  failedCount: number
  refreshing: boolean
  lastRefreshAt: string | null
  nextRefreshAt: string | null
  message: string
  acquisition: AcquisitionStatus | null
}

export interface ApiResult<T> { data: T; demo: boolean; error?: string }

export interface MarketQuery {
  page: number
  pageSize: number
  search: string
  sort: string
  order: 'asc' | 'desc'
  industry: string
  direction: string
  signal: string
  dataStatus: string
}

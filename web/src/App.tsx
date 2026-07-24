import { lazy, Suspense, useCallback, useEffect, useState } from 'react'
import { Activity, AlertTriangle, BarChart3, Bot, BrainCircuit, BriefcaseBusiness, Database, LineChart, RefreshCw, Radio, SearchCheck } from 'lucide-react'
import { configurePaper, createPosition, deletePosition, emptyMarket, emptyPaper, emptyRecommendations, getBacktests, getMarket, getPaper, getPortfolio, getRecommendations, getSignals, getStock, getSystemStatus, refreshForecasts, refreshSystem, updatePosition } from './api/client'
import type { BacktestResponse, MarketQuery, MarketResponse, MarketRow, PaperPortfolio, PortfolioPosition, RecommendationItem, RecommendationResponse, StockDetail, SystemStatus } from './api/types'
import { MarketView } from './components/MarketView'
import { BacktestView, HealthView, PaperView, PortfolioView, SignalsView } from './components/OtherViews'
import { PositionDialog } from './components/PositionDialog'
import { RecommendationsView } from './components/RecommendationsView'

const StockDrawer = lazy(() =>
  import('./components/StockDrawer').then(module => ({ default: module.StockDrawer })),
)

type View = 'market' | 'signals' | 'recommendations' | 'portfolio' | 'paper' | 'backtest' | 'health'
const nav: Array<[View, string, typeof Activity]> = [['market', '市场', LineChart], ['signals', '信号', SearchCheck], ['recommendations', 'AI 建议', BrainCircuit], ['portfolio', '持仓', BriefcaseBusiness], ['paper', '模拟盘', Bot], ['backtest', '回测', BarChart3], ['health', '数据健康', Database]]
const defaultQuery: MarketQuery = { page: 1, pageSize: 20, search: '', sort: 'change_pct', order: 'desc', industry: '', direction: '', signal: '', dataStatus: '' }

export function App() {
  const [view, setView] = useState<View>('market'), [query, setQuery] = useState(defaultQuery)
  const [market, setMarket] = useState<MarketResponse>(emptyMarket), [loading, setLoading] = useState(true), [offline, setOffline] = useState(false)
  const [signals, setSignals] = useState<MarketRow[]>([])
  const [status, setStatus] = useState<SystemStatus | null>(null), [portfolio, setPortfolio] = useState<PortfolioPosition[]>([]), [backtest, setBacktest] = useState<BacktestResponse | null>(null)
  const [paper, setPaper] = useState<PaperPortfolio>(emptyPaper)
  const [recommendations, setRecommendations] = useState<RecommendationResponse>(emptyRecommendations), [recommendationsLoading, setRecommendationsLoading] = useState(true), [recommendationsRefreshing, setRecommendationsRefreshing] = useState(false)
  const [detail, setDetail] = useState<StockDetail | null>(null), [editing, setEditing] = useState<PortfolioPosition | 'new' | null>(null), [refreshError, setRefreshError] = useState<string | null>(null)

  const loadMarket = useCallback(async (background = false) => {
    if (!background) setLoading(true)
    const [result, signalResult] = await Promise.all([getMarket(query), getSignals()])
    setMarket(result.data); setSignals(signalResult.data); setOffline(result.demo || signalResult.demo); setRefreshError(result.error ? '行情 API 不可用，当前没有可展示的数据。若后端存在本地缓存，恢复连接后会原样展示并标为已过期。' : null); setLoading(false)
  }, [query])

  const loadOperationalData = useCallback(async () => {
    const [statusResult, backtestResult, paperResult] = await Promise.all([getSystemStatus(), getBacktests(), getPaper()])
    setStatus(statusResult.data); setBacktest(backtestResult.data); setPaper(paperResult.data)
    setOffline(current => current || statusResult.demo || backtestResult.demo || paperResult.demo)
  }, [])

  const loadRecommendations = useCallback(async (background = false) => {
    if (!background) setRecommendationsLoading(true)
    const result = await getRecommendations(50)
    setRecommendations(result.data)
    if (!background) setRecommendationsLoading(false)
  }, [])

  useEffect(() => { void loadMarket() }, [loadMarket])
  useEffect(() => { const timer = window.setInterval(() => void loadMarket(true), 15_000); return () => window.clearInterval(timer) }, [loadMarket])
  useEffect(() => { void Promise.all([loadOperationalData(), getPortfolio()]).then(([, p]) => { setPortfolio(p.data); setOffline(current => current || p.demo) }) }, [loadOperationalData])
  useEffect(() => { const timer = window.setInterval(() => void loadOperationalData(), 5_000); return () => window.clearInterval(timer) }, [loadOperationalData])
  useEffect(() => { void loadRecommendations() }, [loadRecommendations])
  useEffect(() => { const timer = window.setInterval(() => void loadRecommendations(true), 15_000); return () => window.clearInterval(timer) }, [loadRecommendations])

  const selectStock = async (row: Pick<MarketRow, 'code'>, recommendation?: RecommendationItem) => { try { const stock = await getStock(row.code); setDetail({ ...stock, recommendation: stock.recommendation ?? recommendation ?? null }) } catch { setRefreshError('股票详情读取失败，行情表已保留。') } }
  const changeQuery = (patch: Partial<MarketQuery>) => setQuery(current => ({ ...current, ...patch }))
  const savePosition = async (value: Omit<PortfolioPosition, 'id'>) => {
    if (value.quantity % 100 !== 0) return
    if (offline) { setRefreshError('API 离线，持仓未保存。'); setEditing(null); return }
    if (editing === 'new') {
      const created = await createPosition(value)
      setPortfolio(current => [...current, created])
    } else if (editing) {
      await updatePosition(editing.id, value)
      setPortfolio(current => current.map(x => x.id === editing.id ? { ...x, ...value } : x))
    }
    setEditing(null)
  }
  const removePosition = async (position: PortfolioPosition) => { if (offline) { setRefreshError('API 离线，持仓未删除。'); return } await deletePosition(position.id); setPortfolio(current => current.filter(x => x.id !== position.id)) }
  const doRefresh = async () => { try { setStatus(await refreshSystem()); setRefreshError(null); await loadMarket(true) } catch { setRefreshError('刷新失败，已保留上一份行情。本次失败不会触发新的策略信号。') } }
  const doForecastRefresh = async () => {
    setRecommendationsRefreshing(true)
    try {
      const horizon = recommendations.items.find(item => item.forecast.horizon != null)?.forecast.horizon ?? 5
      const limit = Math.min(Math.max(recommendations.total, 1), 20)
      setRecommendations(await refreshForecasts({ limit, horizon, force: false }))
      setRefreshError(null)
    } catch {
      setRecommendations(current => ({ ...current, model: { ...current.model, status: current.items.length ? 'stale' : 'unavailable' }, items: current.items.map(item => ({ ...item, forecast: { ...item.forecast, status: item.forecast.status === 'unavailable' ? 'unavailable' : 'stale' } })) }))
      setRefreshError('AI 预测刷新失败，已保留上一份建议并标为已过期。')
    } finally {
      setRecommendationsRefreshing(false)
    }
  }
  const togglePaper = async () => { try { setPaper(await configurePaper(!paper.account.enabled)); setRefreshError(null) } catch { setRefreshError('模拟盘状态保存失败。') } }
  const quoteTime = market.quoteTime
    ? market.quoteTime.length <= 10
      ? market.quoteTime
      : new Date(market.quoteTime).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', second: '2-digit' })
    : '--'
  const recommendationDataDate = recommendations.items
    .map(item => item.forecast.dataAsOf)
    .filter((value): value is string => Boolean(value))
    .sort()
    .at(-1)
  const historyLabel = view === 'recommendations' ? '预测数据至' : '历史至'
  const historyDate = view === 'recommendations' ? recommendationDataDate : market.historyDate

  return <div className="app-shell">
    <header className="topbar"><div className="brand"><span><Activity size={19}/></span><div><strong>量化信号台</strong><small>QUANT FRAMEWORK</small></div></div><nav>{nav.map(([key, label, Icon]) => <button key={key} aria-label={label} title={label} className={view === key ? 'active' : ''} onClick={() => setView(key)}><Icon size={16}/><span>{label}</span></button>)}</nav><div className="top-status"><span className={offline || market.items.some(x => x.stale) ? 'status-dot warning' : 'status-dot'}/><div><strong>{offline ? 'API 离线 · 无行情' : market.items.some(x => x.stale) ? '本地缓存 · 已过期' : '行情已连接'}</strong><small>{quoteTime}</small></div><button aria-label="刷新行情" onClick={() => void doRefresh()}><RefreshCw size={16}/></button></div></header>
    <main>
      <section className="market-band"><div><span>上涨</span><strong className="rise">{market.advanceCount.toLocaleString()}</strong></div><div><span>下跌</span><strong className="fall">{market.declineCount.toLocaleString()}</strong></div><div><span>平盘</span><strong>{market.flatCount.toLocaleString()}</strong></div><div><span>信号覆盖</span><strong>{(market.coverage * 100).toFixed(1)}%</strong></div><div className="market-clock"><span>行情时间</span><strong>{quoteTime}</strong><small>{historyLabel} {historyDate ?? '--'}</small></div></section>
      {refreshError ? <div className="stale-banner"><AlertTriangle size={16}/><span>{refreshError}</span><button onClick={() => setRefreshError(null)}>知道了</button></div> : null}
      {view === 'market' ? <MarketView market={market} query={query} loading={loading} onQuery={changeQuery} onSelect={selectStock}/> : null}
      {view === 'signals' ? <SignalsView rows={signals} onSelect={selectStock}/> : null}
      {view === 'recommendations' ? <RecommendationsView recommendations={recommendations} loading={recommendationsLoading} refreshing={recommendationsRefreshing} onRefresh={() => void doForecastRefresh()} onSelect={item => void selectStock(item, item)}/> : null}
      {view === 'portfolio' ? <PortfolioView positions={portfolio} demo={offline} onAdd={() => offline ? setRefreshError('API 离线，无法新增持仓。') : setEditing('new')} onEdit={setEditing} onDelete={removePosition}/> : null}
      {view === 'paper' ? <PaperView paper={paper} demo={offline} onToggle={() => void togglePaper()}/> : null}
      {view === 'backtest' && backtest ? <BacktestView backtest={backtest} demo={offline}/> : null}
      {view === 'health' && status ? <HealthView status={status} demo={offline} onRefresh={() => void doRefresh()}/> : null}
    </main>
    <footer className="legal"><span><Radio size={13}/>数据每 15 秒轮询 · 过期行情不产生新信号</span><strong>仅供量化研究，不构成投资建议</strong></footer>
    {detail ? <Suspense fallback={null}><StockDrawer detail={detail} onClose={() => setDetail(null)}/></Suspense> : null}
    {editing ? <PositionDialog initial={editing === 'new' ? undefined : editing} onClose={() => setEditing(null)} onSave={value => void savePosition(value)}/> : null}
  </div>
}

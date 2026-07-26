import { ChevronLeft, ChevronRight, Search, SlidersHorizontal } from 'lucide-react'
import type { MarketQuery, MarketResponse, MarketRow } from '../api/types'
import { directionClass, formatNumber, formatPercent, SignalBadge } from './Shared'

interface Props { market: MarketResponse; query: MarketQuery; loading: boolean; onQuery: (patch: Partial<MarketQuery>) => void; onSelect: (row: MarketRow) => void }

export function MarketView({ market, query, loading, onQuery, onSelect }: Props) {
  return <section className="workspace" aria-label="全 A 股行情">
    <div className="control-bar">
      <label className="search"><Search size={16}/><input aria-label="搜索股票" value={query.search} onChange={event => onQuery({ search: event.target.value, page: 1 })} placeholder="代码或名称" /></label>
      <div className="filters"><SlidersHorizontal size={15}/>
        <select aria-label="行业筛选" value={query.industry} onChange={e => onQuery({ industry: e.target.value, page: 1 })}><option value="">全部行业</option><option>食品饮料</option><option>银行</option><option>电力设备</option><option>家用电器</option></select>
        <select aria-label="涨跌筛选" value={query.direction} onChange={e => onQuery({ direction: e.target.value, page: 1 })}><option value="">全部涨跌</option><option value="up">上涨</option><option value="down">下跌</option></select>
        <select aria-label="信号筛选" value={query.signal} onChange={e => onQuery({ signal: e.target.value, page: 1 })}><option value="">全部信号</option><option value="BUY">买入观察</option><option value="SELL">卖出观察</option><option value="WATCH">关注</option><option value="NO_DATA">数据不足</option></select>
        <select aria-label="数据筛选" value={query.dataStatus} onChange={e => onQuery({ dataStatus: e.target.value, page: 1 })}><option value="">全部状态</option><option value="fresh">最新</option><option value="stale">延迟</option></select>
      </div>
    </div>
    <div className={`market-table-wrap ${loading ? 'is-loading' : ''}`}>
      <table className="market-table"><thead><tr><th>股票</th><th>现价</th><th onClick={() => onQuery({ sort: 'change_pct', order: query.order === 'desc' ? 'asc' : 'desc' })}>涨跌幅 ↕</th><th className="secondary">涨跌额</th><th className="secondary">成交额</th><th className="secondary">行业</th><th>策略信号</th><th>数据</th></tr></thead>
      <tbody>{market.items.length === 0 ? <tr className="empty-row"><td colSpan={8}>暂无行情数据 · 检查后端服务或本地缓存状态</td></tr> : market.items.map(row => <tr key={row.code} onClick={() => onSelect(row)} tabIndex={0} onKeyDown={e => e.key === 'Enter' && onSelect(row)}>
        <td><strong>{row.name}</strong><small>{row.code}</small></td><td className={directionClass(row.changePercent)}>{formatNumber(row.price)}</td><td className={directionClass(row.changePercent)}>{formatPercent(row.changePercent)}</td><td className={`secondary ${directionClass(row.change)}`}>{formatNumber(row.change)}</td><td className="secondary">{row.amount == null ? '--' : `${formatNumber(row.amount / 100_000_000)}亿`}</td><td className="secondary muted">{row.industry || '--'}</td><td><SignalBadge value={row.signal.signal}/></td><td><span className={row.stale ? 'data-state stale' : 'data-state'}>{row.stale ? '延迟' : '最新'}</span></td>
      </tr>)}</tbody></table>
    </div>
    <footer className="pagination"><span>共 {market.total.toLocaleString()} 只 · 第 {market.page} 页</span><div><button aria-label="上一页" disabled={query.page <= 1} onClick={() => onQuery({ page: query.page - 1 })}><ChevronLeft size={16}/></button><button aria-label="下一页" disabled={query.page * query.pageSize >= market.total} onClick={() => onQuery({ page: query.page + 1 })}><ChevronRight size={16}/></button></div></footer>
  </section>
}

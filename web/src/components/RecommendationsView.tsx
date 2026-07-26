import { BrainCircuit, RefreshCw } from 'lucide-react'
import type { RecommendationItem, RecommendationResponse, SignalType } from '../api/types'
import { directionClass, EmptyState, formatNumber, formatPercent, RecommendationStatusBadge, recommendationStatusLabels, SignalBadge } from './Shared'

interface Props {
  recommendations: RecommendationResponse
  loading: boolean
  refreshing: boolean
  onRefresh: () => void
  onSelect: (item: RecommendationItem) => void
}

const summaryLabels: Array<[SignalType, string]> = [['BUY', '买入观察'], ['SELL', '卖出观察'], ['HOLD', '持有'], ['WATCH', '关注'], ['NO_DATA', '数据不足']]

const formatConfidence = (value: number | null) => value == null ? '--' : `${(Math.abs(value) <= 1 ? value * 100 : value).toFixed(0)}%`

function formatTimestamp(value: string | null) {
  if (!value) return '尚未更新'
  const timestamp = new Date(value)
  return Number.isNaN(timestamp.getTime()) ? value : timestamp.toLocaleString('zh-CN')
}

export function RecommendationsView({ recommendations, loading, refreshing, onRefresh, onSelect }: Props) {
  const { model } = recommendations
  const unavailable = model.status === 'unavailable'
  const emptyTitle = loading ? '正在读取 AI 建议' : unavailable ? '预测服务不可用' : '暂无 AI 建议'
  const emptyDetail = loading ? '正在同步模型输出。' : unavailable ? '模型服务或建议接口当前不可用。' : '模型已就绪，但当前筛选范围没有可执行建议。'

  return <section className="workspace recommendations-workspace" aria-label="AI 建议">
    <div className="view-title recommendation-title"><div><h2>AI 建议</h2><p>{formatTimestamp(recommendations.updatedAt)} · {model.engine || '未知引擎'} / {model.model || '未知模型'}</p></div><button className="icon-button recommendation-refresh" type="button" aria-label="刷新 AI 预测" title="刷新 AI 预测" disabled={refreshing} onClick={onRefresh}><RefreshCw size={17} className={refreshing ? 'spin' : ''}/></button></div>
    <div className={`recommendation-operational recommendation-operational-${model.status}`} role="status"><span className={`health-dot ${model.status}`}/><div><strong>模型{recommendationStatusLabels[model.status]}</strong><small>{model.status === 'ready' ? '建议和预测路径可用' : model.status === 'degraded' ? '部分建议由降级模型生成' : model.status === 'stale' ? '保留上次成功生成的结果' : '当前无法生成预测结果'}</small></div><RecommendationStatusBadge value={model.status}/></div>
    <div className="recommendation-summary" aria-label="建议汇总"><div><span>建议总数</span><strong>{recommendations.total.toLocaleString()}</strong></div>{summaryLabels.map(([action, label]) => <div key={action}><span>{label}</span><strong>{recommendations.summary[action].toLocaleString()}</strong></div>)}</div>
    {recommendations.items.length ? <div className={`market-table-wrap ${loading ? 'is-loading' : ''}`}><table className="market-table recommendation-table"><thead><tr><th>股票</th><th>建议</th><th>现价</th><th>综合分</th><th>置信度</th><th>预期收益</th><th>预测波动</th><th>窗口</th><th>预测状态</th><th>建议依据</th></tr></thead><tbody>{recommendations.items.map(item => <tr key={item.code} tabIndex={0} onClick={() => onSelect(item)} onKeyDown={event => event.key === 'Enter' && onSelect(item)}>
      <td><strong>{item.name}</strong><small>{item.code}</small></td>
      <td><SignalBadge value={item.action}/></td>
      <td>{formatNumber(item.currentPrice)}</td>
      <td>{formatNumber(item.score, 1)}</td>
      <td>{formatConfidence(item.confidence)}</td>
      <td className={directionClass(item.forecast.predictedReturnPercent)}>{formatPercent(item.forecast.predictedReturnPercent)}</td>
      <td>{formatPercent(item.forecast.predictedVolatilityPercent)}</td>
      <td>{item.forecast.horizon == null ? '--' : `${item.forecast.horizon} 日`}<small>{item.forecast.lookback == null ? '' : `回看 ${item.forecast.lookback} 日`}</small></td>
      <td><RecommendationStatusBadge value={item.forecast.status}/><small>{item.forecast.cacheHit ? '缓存命中' : item.forecast.dataAsOf ?? ''}</small></td>
      <td className="recommendation-reason" title={[item.reason, ...item.riskFlags].filter(Boolean).join(' · ')}><span>{item.reason}</span>{item.riskFlags.length ? <small>风险：{item.riskFlags.join('、')}</small> : null}</td>
    </tr>)}</tbody></table></div> : <EmptyState icon={<BrainCircuit/>} title={emptyTitle} detail={emptyDetail}/>}
  </section>
}

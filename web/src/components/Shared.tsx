import type { ReactNode } from 'react'
import type { RecommendationStatus, SignalType } from '../api/types'

export const formatNumber = (value: number | null | undefined, digits = 2) => value == null ? '--' : value.toLocaleString('zh-CN', { maximumFractionDigits: digits, minimumFractionDigits: digits })
export const formatPercent = (value: number | null | undefined) => value == null ? '--' : `${value > 0 ? '+' : ''}${value.toFixed(2)}%`
export const directionClass = (value: number | null | undefined) => value == null || value === 0 ? 'flat' : value > 0 ? 'rise' : 'fall'

const signalLabels: Record<SignalType, string> = { BUY: '买入观察', SELL: '卖出观察', HOLD: '持有', WATCH: '关注', NO_DATA: '数据不足' }
export const recommendationStatusLabels: Record<RecommendationStatus, string> = { ready: '就绪', degraded: '降级', stale: '已过期', unavailable: '不可用' }

export function SignalBadge({ value }: { value: SignalType }) {
  return <span className={`signal signal-${value.toLowerCase()}`}>{signalLabels[value]}</span>
}

export function RecommendationStatusBadge({ value }: { value: RecommendationStatus }) {
  return <span className={`recommendation-state recommendation-state-${value}`}>{recommendationStatusLabels[value]}</span>
}

export function EmptyState({ icon, title, detail }: { icon: ReactNode; title: string; detail: string }) {
  return <div className="empty-state"><span>{icon}</span><strong>{title}</strong><p>{detail}</p></div>
}

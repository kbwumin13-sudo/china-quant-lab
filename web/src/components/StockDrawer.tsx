import { useEffect, useRef } from 'react'
import * as echarts from 'echarts/core'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import { LineChart } from 'echarts/charts'
import { CanvasRenderer } from 'echarts/renderers'
import { X } from 'lucide-react'
import type { StockDetail } from '../api/types'
import { directionClass, formatNumber, formatPercent, RecommendationStatusBadge, SignalBadge } from './Shared'

echarts.use([GridComponent, LegendComponent, TooltipComponent, LineChart, CanvasRenderer])

export function StockDrawer({ detail, onClose }: { detail: StockDetail; onClose: () => void }) {
  const chartRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!chartRef.current) return
    const forecast = detail.recommendation?.forecast
    const historyDates = detail.history.map(point => point.date)
    const forecastPoints = (forecast?.points ?? []).filter(point => point.date && !historyDates.includes(point.date))
    const chartDates = [...historyDates, ...forecastPoints.map(point => point.date)]
    const predictedClose = detail.history.length
      ? [...Array(Math.max(0, detail.history.length - 1)).fill(null), detail.history.at(-1)?.price ?? detail.recommendation?.currentPrice ?? null, ...forecastPoints.map(point => point.close)]
      : forecastPoints.map(point => point.close)
    const chart = echarts.init(chartRef.current)
    chart.setOption({
      animationDuration: 350, backgroundColor: 'transparent',
      tooltip: { trigger: 'axis', backgroundColor: '#1c201d', borderColor: '#363b37', textStyle: { color: '#e9ece9' } },
      legend: { data: ['收盘价', ...(forecastPoints.length ? ['AI 预测'] : []), 'PB', 'PB 下轨', 'PB 上轨'], textStyle: { color: '#8f9690' }, top: 0 },
      grid: { left: 42, right: 18, top: 42, bottom: 38 }, xAxis: { type: 'category', data: chartDates, axisLine: { lineStyle: { color: '#343835' } }, axisLabel: { color: '#737a74', interval: 'auto', hideOverlap: true, formatter: (value: string) => value.slice(2, 10) } },
      yAxis: [{ type: 'value', scale: true, axisLabel: { color: '#737a74' }, splitLine: { lineStyle: { color: '#252925' } } }, { type: 'value', scale: true, axisLabel: { color: '#737a74' }, splitLine: { show: false } }],
      series: [
        { name: '收盘价', type: 'line', data: detail.history.map(x => x.price), symbol: 'none', lineStyle: { width: 2, color: '#e34d59' } },
        ...(forecastPoints.length ? [{ name: 'AI 预测', type: 'line', data: predictedClose, symbol: 'circle', symbolSize: 4, connectNulls: true, lineStyle: { width: 2, type: 'dashed', color: '#d6b85c' }, itemStyle: { color: '#d6b85c' } }] : []),
        { name: 'PB', type: 'line', yAxisIndex: 1, data: detail.history.map(x => x.pb), symbol: 'none', lineStyle: { width: 1.5, color: '#e5b94f' } },
        { name: 'PB 下轨', type: 'line', yAxisIndex: 1, data: detail.history.map(x => x.lowerBand), symbol: 'none', lineStyle: { width: 1, type: 'dashed', color: '#41a66b' } },
        { name: 'PB 上轨', type: 'line', yAxisIndex: 1, data: detail.history.map(x => x.upperBand), symbol: 'none', lineStyle: { width: 1, type: 'dashed', color: '#777e78' } },
      ],
    })
    const resize = () => chart.resize(); window.addEventListener('resize', resize)
    return () => { window.removeEventListener('resize', resize); chart.dispose() }
  }, [detail])
  const { quote, signal } = detail
  const recommendation = detail.recommendation
  const forecast = recommendation?.forecast
  const confidence = recommendation?.confidence == null ? '--' : `${(Math.abs(recommendation.confidence) <= 1 ? recommendation.confidence * 100 : recommendation.confidence).toFixed(0)}%`
  return <><div className="drawer-backdrop" onClick={onClose}/><aside className="drawer" aria-label="股票详情">
    <header className="drawer-header"><div><small>{quote.code} · {quote.industry}</small><h2>{quote.name}</h2></div><button aria-label="关闭详情" onClick={onClose}><X size={20}/></button></header>
    <div className="drawer-price"><strong className={directionClass(quote.changePercent)}>{formatNumber(quote.price)}</strong><span className={directionClass(quote.changePercent)}>{formatPercent(quote.changePercent)}</span><SignalBadge value={signal.signal}/></div>
    <dl className="quote-grid"><div><dt>今开</dt><dd>{formatNumber(quote.open)}</dd></div><div><dt>最高</dt><dd>{formatNumber(quote.high)}</dd></div><div><dt>最低</dt><dd>{formatNumber(quote.low)}</dd></div><div><dt>昨收</dt><dd>{formatNumber(quote.previousClose)}</dd></div></dl>
    <section className="drawer-section forecast-detail" aria-label="AI 预测建议"><div className="section-heading"><h3>AI 预测建议</h3>{forecast ? <RecommendationStatusBadge value={forecast.status}/> : <RecommendationStatusBadge value="unavailable"/>}</div>{recommendation && forecast ? <><dl className="forecast-metrics"><div><dt>模型建议</dt><dd><SignalBadge value={recommendation.action}/></dd></div><div><dt>预期收益</dt><dd className={directionClass(forecast.predictedReturnPercent)}>{formatPercent(forecast.predictedReturnPercent)}</dd></div><div><dt>预测波动</dt><dd>{formatPercent(forecast.predictedVolatilityPercent)}</dd></div><div><dt>置信度</dt><dd>{confidence}</dd></div></dl><p>{recommendation.reason}</p><div className="forecast-meta"><span>{forecast.engine || '未知引擎'} / {forecast.model || '未知模型'}{forecast.modelRevision ? ` · ${forecast.modelRevision}` : ''}</span><span>数据截至 {forecast.dataAsOf ?? '--'} · {forecast.horizon ?? '--'} 日</span></div>{recommendation.riskFlags.length ? <div className="risk-note">风险提示：{recommendation.riskFlags.join('、')}</div> : null}</> : <p className="forecast-unavailable">该股票暂无可用的模型建议或预测路径。</p>}</section>
    <section className="drawer-section"><div className="section-heading"><h3>价格、估值与预测路径</h3><span>{signal.dataDate ?? '无历史日期'}</span></div><div ref={chartRef} className="stock-chart" role="img" aria-label="历史收盘价、估值通道与 AI 预测收盘路径"/></section>
    <section className="drawer-section signal-evidence"><h3>信号依据</h3><p>{signal.reason}</p><dl><div><dt>当前 PB</dt><dd>{formatNumber(signal.pb)}</dd></div><div><dt>PB 下轨</dt><dd>{formatNumber(signal.lowerBand)}</dd></div><div><dt>ROE</dt><dd>{signal.roe == null ? '--' : `${formatNumber(signal.roe)}%`}</dd></div></dl>{signal.riskFlags.length > 0 ? <div className="risk-note">风险闸门：{signal.riskFlags.join('、')}</div> : null}</section>
    <p className="drawer-disclaimer">策略结论仅供量化研究，不构成投资建议或交易指令。</p>
  </aside></>
}

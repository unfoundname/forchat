export type Batch = {
  count: number
  failures: number
  wrongFlow: number
  toolCalls: number
  offTask: number
  retries: number
  totalSeconds: number
  tokens: number
  interventions: number
}

export type Metric = 'duration' | 'success' | 'failure' | 'misroute' | 'focus' | 'retry' | 'tokens' | 'human'

function seed(key: string) {
  let value = 2166136261
  for (let i = 0; i < key.length; i++) {
    value = Math.imul(value ^ key.charCodeAt(i), 16777619)
  }
  return (value >>> 0) / 2 ** 32
}

// 模拟最近 30 天的执行记录，按从早到晚的顺序排列。同一对象的不同版本共享负载周期。
export function batches(key: string, version: number): Batch[] {
  const step = version - 1
  const complexity = seed(key + '/cost')
  const phase = seed(key + '/phase') * 2 * Math.PI
  const offset = seed(version + '/' + key) * 2 * Math.PI
  const seconds = (680 + 940 * complexity) * (1 - 0.135 * step)

  return Array.from({ length: 30 }, (_, day) => {
    const weekly = Math.sin(day * 2 * Math.PI / 7 + phase)
    const cycle = Math.cos(day * 0.42 - phase)
    const local = Math.sin(day * 0.72 + offset)
    const volume = 106 + 23 * weekly + 16 * cycle + 11 * local
    const count = Math.round(volume)
    const load = 0.5 * cycle + 0.3 * weekly + 0.2 * local
    const stress = (load + 0.45 * Math.cos(day * 1.37 + offset)) * (1 - 0.13 * step)
    const toolCalls = Math.round(count * (17 + 15 * complexity + 3 * local - 2 * step))
    return {
      count,
      failures: Math.round(count * (0.034 + 0.004 * complexity - 0.012 * step + 0.005 * stress)),
      wrongFlow: Math.round(count * (0.029 - 0.01 * step + 0.006 * local)),
      toolCalls,
      offTask: Math.round(toolCalls * (0.087 - 0.027 * step + 0.018 * stress)),
      retries: Math.round(count * (0.49 - 0.145 * step + 0.09 * stress)),
      totalSeconds: Math.round(count * seconds * (1 + 0.089 * stress + 0.026 * local)),
      tokens: Math.round(count * (21500 + 24800 * complexity) * (1 - 0.1 * step + 0.076 * load)),
      interventions: Math.round(count * (0.21 - 0.064 * step + 0.047 * load)),
    }
  })
}

export function summarize(days: Batch[]): Batch {
  const total: Batch = {
    count: 0, failures: 0, wrongFlow: 0, toolCalls: 0, offTask: 0,
    retries: 0, totalSeconds: 0, tokens: 0, interventions: 0,
  }
  const fields = Object.keys(total) as (keyof Batch)[]
  for (const day of days) {
    for (const field of fields) total[field] += day[field]
  }
  return total
}

// 先汇总，再按真实样本数计算平均值。工具垂直度的分母是调用量。
export function metrics(batch: Batch): Record<Metric, number> {
  const { count, failures, wrongFlow, toolCalls, offTask } = batch
  const mean = (total: number) => count ? total / count : 0
  return {
    duration: mean(batch.totalSeconds),
    success: mean(100 * (count - failures)),
    failure: mean(100 * failures),
    misroute: mean(100 * wrongFlow),
    focus: toolCalls ? 100 * (toolCalls - offTask) / toolCalls : 0,
    retry: mean(batch.retries),
    tokens: mean(batch.tokens),
    human: mean(batch.interventions),
  }
}

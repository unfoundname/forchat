import { expect, test } from 'playwright/test'
import { batches, metrics, summarize, type Batch } from '../src/analysis/statistics'

test('同一对象与版本可重现三十天的独立样本', () => {
  const days = batches('fullstack', 2)
  expect(days).toHaveLength(30)
  expect(days).toEqual(batches('fullstack', 2))
  expect(days).not.toEqual(batches('novel', 2))
  expect(days.every(day =>
    day.count >= 50 && day.count <= 160 &&
    day.failures <= day.count && day.wrongFlow <= day.count && day.offTask <= day.toolCalls &&
    Object.values(day).every(n => Number.isInteger(n) && n >= 0)
  )).toBe(true)
})

test('新版本缩短平均耗时并降低失败率', () => {
  for (const key of ['fullstack', 'novel', 'review', 'qa']) {
    const versions = [1, 2, 3].map(version => metrics(summarize(batches(key, version))))
    for (const [index, current] of versions.entries()) {
      expect(current.success).toBeGreaterThanOrEqual(95)
      expect(current.success).toBeLessThanOrEqual(99.9)
      expect(current.success + current.failure).toBeCloseTo(100)
      if (index === 0) continue
      expect(current.duration).toBeLessThan(versions[index - 1].duration)
      expect(current.failure).toBeLessThan(versions[index - 1].failure)
    }
  }
})

test('累计后按执行量和工具调用量分别加权，空分母返回零', () => {
  const first: Batch = {
    count: 3, failures: 1, wrongFlow: 0, toolCalls: 5, offTask: 1,
    retries: 1, totalSeconds: 240, tokens: 1800, interventions: 1,
  }
  const next: Batch = {
    count: 7, failures: 0, wrongFlow: 2, toolCalls: 15, offTask: 0,
    retries: 3, totalSeconds: 360, tokens: 5200, interventions: 2,
  }
  const total = summarize([first, next])
  expect(total.count).toBe(10)
  expect(metrics(total)).toEqual({
    duration: 60, success: 90, failure: 10, misroute: 20,
    focus: 95, retry: 0.4, tokens: 700, human: 0.3,
  })
  expect(Object.values(metrics(summarize([])))).toEqual(Array(8).fill(0))
  expect(metrics({ ...first, toolCalls: 0, offTask: 0 }).focus).toBe(0)
})

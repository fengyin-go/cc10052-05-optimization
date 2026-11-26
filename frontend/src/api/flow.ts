/** 口径退役 × 窗口领取流程的接口封装。
 * 所有资格/影响结论都以服务端返回为准，前端不自行推断业务状态。
 */
import { request } from './client'

export type AnyRecord = Record<string, any>

async function readJson<T>(response: Response): Promise<T> {
  let data: any = null
  try {
    data = await response.json()
  } catch {
    data = null
  }
  if (!response.ok) {
    const message = data?.message ?? `接口返回 ${response.status}`
    throw new Error(message)
  }
  return data as T
}

async function getJson<T = AnyRecord>(path: string): Promise<T> {
  return readJson<T>(await request(path))
}

async function postJson<T = AnyRecord>(path: string, body: AnyRecord = {}): Promise<T> {
  return readJson<T>(
    await request(path, { method: 'POST', body: JSON.stringify(body) }),
  )
}

export type ImpactItem = AnyRecord
export type ImpactPack = AnyRecord & {
  ok: boolean
  impacts: ImpactItem[]
  summary?: AnyRecord
  replacement?: AnyRecord | null
}
export type Eligibility = AnyRecord & {
  eligible: boolean
  qualification_id?: string
  decision?: string
  caliber?: string
  reason?: string
}
export type FlowResult = AnyRecord & {
  ok: boolean
  message: string
}

export function fetchRetirementImpact(metricId: number | string): Promise<ImpactPack> {
  return getJson(`/api/metric_catalog/${metricId}/retirement-impact`)
}

export function confirmRetirement(
  metricId: number | string,
  body: AnyRecord = {},
): Promise<FlowResult> {
  return postJson(`/api/metric_catalog/${metricId}/retire`, body)
}

export function listRetirements(): Promise<{ items: AnyRecord[] }> {
  return getJson('/api/retirements')
}

export function getRetirement(id: number | string): Promise<AnyRecord> {
  return getJson(`/api/retirements/${id}`)
}

export function fetchWindowBoard(): Promise<{ windows: AnyRecord[]; batches: AnyRecord[] }> {
  return getJson('/api/window_scheduler/board')
}

export function fetchEligibility(windowRef: number | string): Promise<Eligibility> {
  return getJson(`/api/window_scheduler/windows/${windowRef}/eligibility`)
}

export function claimWindow(
  windowRef: number | string,
  body: AnyRecord = {},
): Promise<FlowResult> {
  return postJson(`/api/window_scheduler/windows/${windowRef}/claim`, body)
}

export function manualWindow(
  windowRef: number | string,
  reason = '',
): Promise<FlowResult> {
  return postJson(`/api/window_scheduler/windows/${windowRef}/manual`, { reason })
}

export function replayWindow(
  windowRef: number | string,
): Promise<FlowResult> {
  return postJson(`/api/window_scheduler/windows/${windowRef}/replay`, {})
}

export function triggerNextWindow(metricCode = 'RATE'): Promise<FlowResult> {
  return postJson('/api/window_scheduler/trigger-next', { metric_code: metricCode })
}

export function listBatches(): Promise<{ items: AnyRecord[] }> {
  return getJson('/api/window_scheduler/batches')
}

/** 流程数据发生变化时通知同页的其它面板刷新。 */
export const FLOW_CHANGED_EVENT = 'metric-flow-changed'

export function notifyFlowChanged(): void {
  window.dispatchEvent(new CustomEvent(FLOW_CHANGED_EVENT))
}

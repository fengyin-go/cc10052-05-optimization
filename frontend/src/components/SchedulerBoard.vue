<template>
  <section class="flow-panel scheduler-board" data-testid="window-scheduler-board">
    <div class="flow-panel-head">
      <h3>窗口领取与调度批次</h3>
      <div class="head-actions">
        <label class="metric-pick">
          指标
          <select v-model="metricCode" data-testid="next-window-metric">
            <option value="RATE">RATE</option>
          </select>
        </label>
        <button
          class="btn primary"
          type="button"
          data-testid="trigger-next-window"
          :disabled="busy === 'next'"
          @click="triggerNext"
        >
          <span data-testid="next-window-btn">{{ busy === 'next' ? '调度中…' : '触发下一窗口' }}</span>
        </button>
        <button class="btn ghost" type="button" data-testid="reload-board" @click="load">刷新资格</button>
      </div>
    </div>

    <p class="hint">
      领取资格每次都由服务端按当前口径/退役状态重新核发；长时间停留的旧页面状态不会成为绕过退役的依据。
    </p>

    <p v-if="feedback" class="flow-feedback" :class="feedbackOk ? 'ok-text' : 'error-text'"
       data-testid="scheduler-feedback">
      {{ feedback }}
    </p>

    <table class="data-table windows-table" data-testid="windows-table">
      <thead>
        <tr>
          <th>窗口</th>
          <th>指标</th>
          <th>受理/领取/执行</th>
          <th>服务端执行资格与退役结论</th>
          <th>申请口径</th>
          <th>实际口径</th>
          <th>正式计算</th>
          <th>下一步</th>
        </tr>
      </thead>
      <tbody>
        <tr
          v-for="w in windows"
          :key="String(w.id)"
          :data-testid="`window-row-${w.id}`"
          :data-window-code="w.窗口编码"
          :data-window-no="w.窗口编号"
          :data-status="w.status"
        >
          <td>
            <strong>{{ w.窗口名称 || w.窗口编号 }}</strong>
            <div class="muted tiny">{{ w.窗口编码 }}</div>
          </td>
          <td>{{ w.指标编码 }}</td>
          <td>
            <span class="state-pill">{{ w.受理状态 || '已受理' }}</span>
            <div class="tiny muted">
              {{ w.领取状态 || '—' }} / {{ w.执行状态 || w.status }}
            </div>
          </td>
          <td class="elig-cell" :data-testid="`eligibility-${w.id}`">
            <div :class="w.eligibility?.eligible ? 'elig-ok' : 'elig-block'">
              {{ w.eligibility?.资格 || w.eligibility?.下一步 || '待判定' }}
            </div>
            <div class="tiny conclusion">{{ w.eligibility?.退役结论 }}</div>
            <div class="tiny muted">原因：{{ w.eligibility?.reason || w.eligibility?.原因 || '—' }}</div>
          </td>
          <td>{{ w.申请口径版本 || w.口径版本 || '—' }}</td>
          <td>
            <strong :data-testid="`window-actual-caliber-${w.窗口编号 || w.id}`">
              {{ w.实际口径版本 || w.eligibility?.actual_caliber || '—' }}
            </strong>
          </td>
          <td>
            <span v-if="w.official_job" :data-testid="`official-job-${w.窗口编号 || w.id}`">
              #{{ w.official_job.id }} {{ w.official_job.口径版本 }}
            </span>
            <span v-else class="muted">无</span>
          </td>
          <td class="actions-cell">
            <!-- 待领取：以服务端资格发起领取 -->
            <button
              v-if="showClaim(w)"
              class="btn primary small"
              type="button"
              :data-testid="`action-${w.id}-领取`"
              :disabled="busy === keyOf(w)"
              @click="claim(w)"
            >
              <span :data-testid="`claim-${w.id}`">
                <span data-testid="claim-btn">
                  <span :data-testid="`claim-window-${w.窗口编号 || w.id}`">{{ busy === keyOf(w) ? '领取中…' : '领取' }}</span>
                </span>
              </span>
            </button>

            <!-- 已完成/已确认：按原口径复算 -->
            <button
              v-if="showReplay(w)"
              class="btn small"
              type="button"
              :data-testid="`action-${w.id}-复算`"
              :disabled="busy === keyOf(w)"
              @click="replay(w)"
            >
              <span :data-testid="`replay-window-${w.窗口编号 || w.id}`">按原口径复算</span>
            </button>

            <button
              class="btn small warn"
              type="button"
              :data-testid="`action-${w.id}-转人工处理`"
              :disabled="busy === keyOf(w)"
              @click="manual(w)"
            >
              转人工处理
            </button>

            <input
              v-model="manualReasons[w.id]"
              class="manual-reason"
              type="text"
              placeholder="转人工原因（可留空）"
              :data-testid="`manual-reason-${w.id}`"
            />
          </td>
        </tr>
        <tr v-if="!windows.length">
          <td colspan="8" class="empty-state">暂无窗口台账数据</td>
        </tr>
      </tbody>
    </table>

    <h4 class="batch-title">调度批次（每批带对应口径、退役结论与原因）</h4>
    <table class="data-table batches-table" data-testid="dispatch-batches">
      <thead>
        <tr>
          <th>批次号</th>
          <th>窗口</th>
          <th>类型/处置</th>
          <th>对应口径</th>
          <th>退役结论</th>
          <th>原因</th>
          <th>状态</th>
        </tr>
      </thead>
      <tbody>
        <tr
          v-for="b in batches"
          :key="String(b.id)"
          :data-testid="`batch-row-${b.id}`"
          :data-disposition="b.处置方式"
        >
          <td>{{ b.批次号 }}</td>
          <td>{{ b.窗口名称 || b.窗口编号 || '—' }}<div class="tiny muted">{{ b.窗口编码 }}</div></td>
          <td>{{ b.批次类型 }} / <strong>{{ b.处置方式 }}</strong></td>
          <td :data-testid="`batch-caliber-${b.id}`">{{ b.对应口径 || b.实际口径版本 }}</td>
          <td class="conclusion-cell" :data-testid="`batch-conclusion-${b.id}`">{{ b.退役结论 }}</td>
          <td class="reason-cell" :data-testid="`batch-reason-${b.id}`">{{ b.原因 }}</td>
          <td>{{ b.status }}</td>
        </tr>
        <tr v-if="!batches.length">
          <td colspan="7" class="empty-state" data-testid="batches-empty">
            退役确认并领取/调度后，这里可核对每个调度批次的退役结论与实际口径
          </td>
        </tr>
      </tbody>
    </table>
  </section>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, reactive, ref } from 'vue'

import {
  claimWindow,
  fetchEligibility,
  fetchWindowBoard,
  manualWindow,
  notifyFlowChanged,
  replayWindow,
  triggerNextWindow,
  FLOW_CHANGED_EVENT,
  type AnyRecord,
} from '@/api/flow'

const windows = ref<AnyRecord[]>([])
const batches = ref<AnyRecord[]>([])
const busy = ref('')
const feedback = ref('')
const feedbackOk = ref(true)
const metricCode = ref('RATE')
const manualReasons = reactive<Record<string, string>>({})

function keyOf(w: AnyRecord): string {
  return String(w.窗口编码 || w.id)
}

function showClaim(w: AnyRecord): boolean {
  if (w.official_job) return false
  if (w.status === '已完成' || w.status === '已确认') return false
  return true
}

function showReplay(w: AnyRecord): boolean {
  return Boolean(w.official_job) || w.status === '已完成' || w.status === '已确认'
}

function say(ok: boolean, message: string) {
  feedbackOk.value = ok
  feedback.value = message
}

async function load() {
  try {
    const board = await fetchWindowBoard()
    windows.value = board.windows || []
    batches.value = [...(board.batches || [])].reverse()
  } catch (error) {
    say(false, error instanceof Error ? error.message : '窗口看板读取失败')
  }
}

/**
 * 领取：先取服务端最新资格令牌，再凭令牌领取。
 * 若令牌恰好在竞态中过期（例如另一个页面刚确认退役），自动按最新资格重试一次，
 * 但口径仍完全以服务端重判结果为准 —— 旧页面状态无法绕过退役。
 */
async function claim(w: AnyRecord) {
  const ref = keyOf(w)
  busy.value = ref
  feedback.value = ''
  try {
    let elig = await fetchEligibility(ref)
    let result = await claimWindow(ref, {
      qualification_id: elig.qualification_id,
      caliber: elig.caliber,
      client_status: w.status,
    })

    if (!result.ok && result.stale) {
      elig = await fetchEligibility(ref)
      result = await claimWindow(ref, {
        qualification_id: elig.qualification_id,
        caliber: elig.caliber,
      })
      if (result.ok) {
        say(true, `页面停留期间口径状态已变化，已按服务端最新资格处理：${result.message}`)
      }
    }

    if (!result.ok) throw new Error(result.message)
    if (!feedback.value) say(true, result.message)
    notifyFlowChanged()
    await load()
  } catch (error) {
    say(false, error instanceof Error ? error.message : '领取失败')
  } finally {
    busy.value = ''
  }
}

async function replay(w: AnyRecord) {
  const ref = keyOf(w)
  busy.value = ref
  try {
    const result = await replayWindow(ref)
    if (!result.ok) throw new Error(result.message)
    say(true, result.message)
    notifyFlowChanged()
    await load()
  } catch (error) {
    say(false, error instanceof Error ? error.message : '复算失败')
  } finally {
    busy.value = ''
  }
}

async function manual(w: AnyRecord) {
  const ref = keyOf(w)
  busy.value = ref
  try {
    const reason = manualReasons[String(w.id)]?.trim() ?? ''
    const result = await manualWindow(ref, reason)
    if (!result.ok) throw new Error(result.message)
    say(true, result.message)
    notifyFlowChanged()
    await load()
  } catch (error) {
    say(false, error instanceof Error ? error.message : '转人工失败')
  } finally {
    busy.value = ''
  }
}

async function triggerNext() {
  busy.value = 'next'
  try {
    const result = await triggerNextWindow(metricCode.value)
    if (!result.ok) throw new Error(result.message)
    say(true, result.message)
    notifyFlowChanged()
    await load()
  } catch (error) {
    say(false, error instanceof Error ? error.message : '触发下一窗口失败')
  } finally {
    busy.value = ''
  }
}

function onChange() {
  void load()
}

onMounted(() => {
  void load()
  window.addEventListener(FLOW_CHANGED_EVENT, onChange)
})
onUnmounted(() => window.removeEventListener(FLOW_CHANGED_EVENT, onChange))
</script>

<style scoped>
.scheduler-board { background: #fff; border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; margin-bottom: 14px; }
.flow-panel-head { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; }
.flow-panel-head h3 { margin: 0; font-size: 15px; }
.head-actions { display: flex; gap: 8px; align-items: center; }
.metric-pick { font-size: 12px; color: var(--muted); display: flex; gap: 4px; align-items: center; }
.metric-pick select { padding: 5px 8px; border: 1px solid var(--border); border-radius: 6px; }
.hint { font-size: 12px; color: var(--muted); margin: 8px 0; }
.flow-feedback { font-size: 13px; margin: 6px 0 10px; }
.ok-text { color: #15803d; }
.error-text { color: #b42318; }
.tiny { font-size: 11px; }
.muted { color: var(--muted); }
.state-pill { font-size: 12px; background: #eef2ff; border-radius: 999px; padding: 1px 8px; }
.elig-cell { min-width: 220px; max-width: 300px; }
.elig-ok { color: #15803d; font-size: 12.5px; font-weight: 600; }
.elig-block { color: #b42318; font-size: 12.5px; font-weight: 600; }
.conclusion { color: #92400e; margin: 2px 0; }
.actions-cell { min-width: 170px; }
.actions-cell .btn { margin-bottom: 4px; margin-right: 4px; }
.btn.small { padding: 3px 10px; font-size: 12px; }
.btn.warn { border-color: #fca5a5; color: #b42318; }
.manual-reason { width: 100%; margin-top: 4px; padding: 3px 6px; font-size: 11px; border: 1px solid var(--border); border-radius: 5px; }
.batch-title { margin: 16px 0 6px; font-size: 14px; }
.conclusion-cell { font-size: 12px; color: #92400e; max-width: 280px; }
.reason-cell { font-size: 12px; color: #475569; max-width: 240px; }
</style>

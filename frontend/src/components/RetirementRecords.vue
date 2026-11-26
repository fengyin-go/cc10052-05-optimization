<template>
  <section class="flow-panel retirement-records" data-testid="retirement-records">
    <div class="flow-panel-head">
      <h3>退役记录与受影响窗口</h3>
      <button class="btn ghost" type="button" data-testid="reload-retirements" @click="load">刷新</button>
    </div>

    <p v-if="!records.length" class="muted" data-testid="no-retirement">
      暂无退役记录。对「已生效」口径发起退役后，可在同一条记录里核对受影响窗口、实际口径与下一步。
    </p>

    <div data-testid="retirement-list">
    <article
      v-for="rec in records"
      :key="String(rec.id)"
      class="retire-record"
      :data-testid="`retirement-record-${rec.id}`"
      :data-retirement-no="rec.退役单号"
    >
      <header class="record-head">
        <div>
          <strong data-testid="retirement-record-no">{{ rec.退役单号 }}</strong>
          <span class="record-metric">
            {{ rec.指标编码 }} <del>{{ rec.口径版本 }}</del>
            <span v-if="rec.替代口径版本"> → <b>{{ rec.替代口径版本 }}</b></span>
          </span>
          <span class="tag tag-completed">{{ rec.退役状态 || rec.status }}</span>
        </div>
        <div class="record-meta">
          <span>{{ rec.发起人 }} · {{ formatTime(rec.确认时间) }}</span>
          <button
            class="link"
            type="button"
            :data-testid="`toggle-record-${rec.id}`"
            @click="toggle(rec.id)"
          >
            {{ expanded.has(rec.id) ? '收起受影响窗口' : `查看受影响窗口（${rec.impacts?.length ?? 0}）` }}
          </button>
          <button
            class="link"
            type="button"
            :data-testid="`record-goto-scheduler-${rec.id}`"
            @click="goScheduler"
          >
            去窗口调度器处理 →
          </button>
        </div>
      </header>

      <div v-if="expanded.has(rec.id)" class="record-impacts" data-testid="record-impact-list">
        <table class="data-table impact-table">
          <thead>
            <tr>
              <th>窗口</th>
              <th>窗口状态</th>
              <th>退役结论</th>
              <th>计划口径</th>
              <th>实际采用的口径</th>
              <th>下一步操作</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="item in rec.impacts"
              :key="String(item.window_id)"
              :data-testid="`record-impact-row-${item.窗口编号 || item.window_id}`"
              :data-bucket="item.bucket"
            >
              <td>{{ item.窗口名称 || item.窗口编码 }}<div class="muted tiny">{{ item.窗口编码 }}</div></td>
              <td>
                <span>{{ item.受理状态 }}</span>
                <div class="muted tiny">{{ item.window_status }} / {{ item.领取状态 || '—' }}</div>
              </td>
              <td class="conclusion-cell">{{ item.退役结论 }}</td>
              <td>{{ item.计划口径版本 || '—' }}</td>
              <td>
                <strong :data-testid="`record-actual-caliber-${item.窗口编号}`">
                  {{ item.实际口径版本 || '待处理' }}
                </strong>
              </td>
              <td class="next-cell">
                <!-- 待领取：下一步是领取（以服务端资格发起） -->
                <button
                  v-if="canClaim(item)"
                  class="btn primary small"
                  type="button"
                  :data-testid="`record-claim-${item.窗口编号 || item.window_id}`"
                  :disabled="busyKey === keyOf(item)"
                  @click="claim(item)"
                >
                  {{ busyKey === keyOf(item) ? '处理中…' : '领取窗口' }}
                </button>
                <!-- 已完成/已确认：下一步是按原口径复算 -->
                <button
                  v-else-if="item.next_action === 'replay' || item.bucket === 'completed'"
                  class="btn small"
                  type="button"
                  :data-testid="`record-replay-${item.窗口编号 || item.window_id}`"
                  :disabled="busyKey === keyOf(item)"
                  @click="replay(item)"
                >
                  按原口径复算
                </button>
                <button
                  v-else-if="item.next_action === 'manual' || item.bucket === 'manual'"
                  class="btn small warn"
                  type="button"
                  :data-testid="`record-manual-${item.窗口编号 || item.window_id}`"
                  :disabled="busyKey === keyOf(item)"
                  @click="manual(item)"
                >
                  转人工处理
                </button>
                <span v-else class="muted">—</span>
              </td>
            </tr>
          </tbody>
        </table>
        <p v-if="feedback" class="flow-feedback" :class="feedbackOk ? 'ok-text' : 'error-text'"
           data-testid="record-action-feedback">
          {{ feedback }}
        </p>
      </div>
    </article>
    </div>
  </section>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import {
  claimWindow,
  fetchEligibility,
  listRetirements,
  manualWindow,
  notifyFlowChanged,
  replayWindow,
  FLOW_CHANGED_EVENT,
  type AnyRecord,
} from '@/api/flow'

const router = useRouter()
const records = ref<AnyRecord[]>([])
const expanded = ref<Set<number>>(new Set())
const busyKey = ref('')
const feedback = ref('')
const feedbackOk = ref(true)

function keyOf(item: AnyRecord): string {
  return String(item.窗口编码 || item.window_id)
}

function canClaim(item: AnyRecord): boolean {
  if (item.已有正式计算) return false
  if (item.bucket === 'pending_claim') return true
  // 后端回填后已完成的窗口不再展示领取
  return item.next_action === 'claim' && item.bucket !== 'completed'
}

async function load() {
  try {
    const data = await listRetirements()
    records.value = data.items || []
    // 默认展开全部退役记录的受影响窗口，保证「同一记录中查看」无需额外展开；
    // 用户仍可通过每条记录的开关收起。
    if (expanded.value.size === 0 && records.value.length) {
      expanded.value = new Set(records.value.map((r) => Number(r.id)))
    }
  } catch {
    records.value = []
  }
}

function toggle(id: number) {
  const next = new Set(expanded.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  expanded.value = next
}

function showFeedback(ok: boolean, message: string) {
  feedbackOk.value = ok
  feedback.value = message
}

async function claim(item: AnyRecord) {
  const ref = keyOf(item)
  busyKey.value = ref
  feedback.value = ''
  try {
    // 始终先取服务端最新资格（含资格令牌与应采用口径），再凭令牌领取
    const elig = await fetchEligibility(ref)
    if (elig.stale || (!elig.eligible && elig.qualification_id === undefined)) {
      // 正常不会进到这：刚取的资格；保留分支以明确语义
    }
    const result = await claimWindow(ref, {
      qualification_id: elig.qualification_id,
      caliber: elig.caliber,
    })
    if (!result.ok) throw new Error(result.message)
    showFeedback(true, result.message)
    notifyFlowChanged()
    await load()
  } catch (error) {
    showFeedback(false, error instanceof Error ? error.message : '领取失败')
  } finally {
    busyKey.value = ''
  }
}

async function replay(item: AnyRecord) {
  const ref = keyOf(item)
  busyKey.value = ref
  try {
    const result = await replayWindow(ref)
    if (!result.ok) throw new Error(result.message)
    showFeedback(true, result.message)
    notifyFlowChanged()
  } catch (error) {
    showFeedback(false, error instanceof Error ? error.message : '复算失败')
  } finally {
    busyKey.value = ''
  }
}

async function manual(item: AnyRecord) {
  const ref = keyOf(item)
  busyKey.value = ref
  try {
    const result = await manualWindow(ref, '退役影响清单判定无可用替代口径，转人工核对')
    if (!result.ok) throw new Error(result.message)
    showFeedback(true, result.message)
    notifyFlowChanged()
    await load()
  } catch (error) {
    showFeedback(false, error instanceof Error ? error.message : '转人工失败')
  } finally {
    busyKey.value = ''
  }
}

function goScheduler() {
  void router.push('/window_scheduler')
}

function formatTime(value?: string): string {
  if (!value) return ''
  return String(value).replace('T', ' ').slice(0, 19)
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
.retirement-records { background: #fff; border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; margin: 14px 0; }
.flow-panel-head { display: flex; justify-content: space-between; align-items: center; }
.flow-panel-head h3 { margin: 0 0 8px; font-size: 15px; }
.muted { color: var(--muted); font-size: 13px; }
.tiny { font-size: 11px; }
.retire-record { border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; margin-top: 10px; }
.record-head { display: flex; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.record-metric { margin-left: 10px; font-size: 13px; }
.record-meta { display: flex; gap: 12px; align-items: center; font-size: 12px; color: var(--muted); }
.tag { font-size: 12px; border-radius: 999px; padding: 1px 8px; border: 1px solid #86efac; background: #dcfce7; }
.impact-table { margin-top: 10px; }
.conclusion-cell { font-size: 12.5px; color: #92400e; max-width: 320px; }
.next-cell { white-space: nowrap; }
.btn.small { padding: 3px 10px; font-size: 12px; }
.btn.warn { border-color: #fca5a5; color: #b42318; }
.flow-feedback { margin: 8px 0 0; font-size: 13px; }
.ok-text { color: #15803d; }
.error-text { color: #b42318; }
</style>

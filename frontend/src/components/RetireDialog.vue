<template>
  <div
    v-if="open"
    class="modal-backdrop retire-backdrop"
    data-testid="retire-modal"
    data-modal="retirement-confirm"
  >
    <div class="modal retire-modal" role="dialog" aria-modal="true" aria-label="退役确认" data-testid="retire-dialog">
      <h3 data-testid="retire-title">
        退役确认 · {{ metric?.指标编码 ?? '' }} {{ metric?.口径版本 ?? '' }}
      </h3>

      <div v-if="loading" class="retire-loading" data-testid="retire-impact-loading">
        正在从服务端获取退役影响清单…
      </div>

      <div v-else-if="errorMessage" class="error-text" data-testid="retire-impact-error">
        {{ errorMessage }}
      </div>

      <template v-else-if="impact">
        <div class="retire-replacement" data-testid="retire-replacement">
          <span>替代口径：</span>
          <strong v-if="impact.replacement">
            {{ impact.指标编码 }} {{ impact.替代口径版本 }}
            （{{ impact.replacement?.指标名称 }}）
          </strong>
          <strong v-else class="error-text">无可用生效替代口径，待领取窗口将需要转人工处理</strong>
        </div>

        <div class="retire-summary" data-testid="retire-impact-summary">
          共 {{ impact.impacts.length }} 个受影响窗口：
          已受理待领取 {{ impact.summary?.pending_claim ?? 0 }} 个、
          已完成/已确认 {{ impact.summary?.completed ?? 0 }} 个、
          需转人工 {{ impact.summary?.manual ?? 0 }} 个
        </div>

        <div data-testid="impact-list" data-testid-alias="retirement-impact">
        <h4 class="impact-title" data-testid="retire-impact-heading">退役影响清单<span class="muted tiny">（服务端实时返回）</span></h4>
        <div
          class="impact-list"
          data-testid="retire-impact-list"
          data-testid-alias="retirement-impact-list"
        >
          <div
            v-for="item in impact.impacts"
            :key="String(item.window_id)"
            class="impact-item"
            :data-testid="`impact-row-${item.窗口编号 || item.window_id}`"
            :data-bucket="item.bucket"
          >
            <div class="impact-head">
              <strong>{{ item.窗口名称 || item.窗口编码 }}</strong>
              <span class="tag" :class="`tag-${item.bucket}`">{{ item.影响类别 }}</span>
              <span class="impact-state">
                {{ item.受理状态 }}<template v-if="item.领取状态"> · {{ item.领取状态 }}</template>
                <template v-if="item.window_status"> · 当前：{{ item.window_status }}</template>
              </span>
            </div>
            <div class="impact-grid">
              <span>申请口径：{{ item.申请口径版本 || '—' }}</span>
              <span>
                {{ item.bucket === 'completed' ? '保留原口径' : '改用口径' }}：
                <strong :data-testid="`impact-plan-caliber-${item.窗口编号}`">
                  {{ item.计划口径版本 || item.替代口径版本 || '—' }}
                </strong>
              </span>
              <span v-if="item.实际口径版本">实际已采用：<strong>{{ item.实际口径版本 }}</strong></span>
            </div>
            <p class="impact-conclusion" :data-testid="`impact-conclusion-${item.窗口编号}`">
              退役结论：{{ item.退役结论 }}
            </p>
            <p class="impact-next">下一步：{{ item.下一步操作 }}</p>
          </div>
          <p v-if="!impact.impacts.length" class="empty-state">
            服务端评估：当前没有与该口径关联的窗口
          </p>
        </div>
        </div>
      </template>

      <div v-if="doneResult" class="retire-done" data-testid="retire-done">
        <p class="ok-text">{{ doneResult.message }}</p>
        <p>退役记录已生成，可在同一记录中跟踪受影响窗口的实际口径与下一步。</p>
      </div>

      <div class="page-actions retire-footer">
        <button class="btn" type="button" data-testid="cancel-retire" @click="close">
          {{ doneResult ? '关闭' : '取消' }}
        </button>
        <button
          v-if="!doneResult"
          class="btn primary danger"
          type="button"
          data-testid="confirm-retire"
          :disabled="submitting || loading || !impact?.ok"
          @click="confirm"
        >
          <span data-testid="submit-retire">
            <span data-testid="confirm-deprecate">{{ submitting ? '提交中…' : '确认退役' }}</span>
          </span>
        </button>
        <button
          v-else
          class="btn primary"
          type="button"
          data-testid="goto-scheduler"
          @click="goScheduler"
        >
          <span data-testid="go-window-scheduler">去窗口调度器接着处理</span>
        </button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import {
  confirmRetirement,
  fetchRetirementImpact,
  notifyFlowChanged,
  type AnyRecord,
  type ImpactPack,
} from '@/api/flow'

const props = defineProps<{
  open: boolean
  metric: AnyRecord | null
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'retired', result: AnyRecord): void
}>()

const router = useRouter()
const impact = ref<ImpactPack | null>(null)
const loading = ref(false)
const submitting = ref(false)
const errorMessage = ref('')
const doneResult = ref<AnyRecord | null>(null)

async function loadImpact() {
  if (!props.metric?.id) return
  loading.value = true
  errorMessage.value = ''
  impact.value = null
  doneResult.value = null
  try {
    impact.value = await fetchRetirementImpact(props.metric.id)
    if (!impact.value.ok) errorMessage.value = impact.value.message || '退役影响清单获取失败'
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '退役影响清单获取失败'
  } finally {
    loading.value = false
  }
}

watch(
  () => [props.open, props.metric?.id],
  ([isOpen]) => {
    if (isOpen) void loadImpact()
  },
  { immediate: true },
)

function close() {
  emit('close')
}

async function confirm() {
  if (!props.metric?.id) return
  submitting.value = true
  errorMessage.value = ''
  try {
    const result = await confirmRetirement(props.metric.id, { confirm: true, operator: '管理员' })
    if (!result.ok) throw new Error(result.message)
    doneResult.value = result
    notifyFlowChanged()
    emit('retired', result)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '退役确认失败'
  } finally {
    submitting.value = false
  }
}

function goScheduler() {
  notifyFlowChanged()
  emit('close')
  void router.push('/window_scheduler')
}
</script>

<style scoped>
.retire-modal { width: min(760px, 100%); }
.retire-replacement { background: #eff6ff; border: 1px solid #bfdbfe; border-radius: 8px; padding: 8px 12px; font-size: 13px; margin: 10px 0; }
.retire-summary { font-size: 13px; color: #334155; margin-bottom: 10px; }
.impact-title { margin: 4px 0 8px; font-size: 14px; }
.muted { color: var(--muted); font-weight: 400; }
.tiny { font-size: 11px; }
.impact-list { display: flex; flex-direction: column; gap: 8px; max-height: 46vh; overflow: auto; }
.impact-item { border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; background: #fcfdff; }
.impact-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.impact-state { color: var(--muted); font-size: 12px; }
.impact-grid { display: flex; gap: 16px; flex-wrap: wrap; font-size: 13px; margin: 6px 0; }
.impact-conclusion { font-size: 12.5px; color: #92400e; background: #fffbeb; border-radius: 6px; padding: 6px 8px; margin: 4px 0; }
.impact-next { font-size: 12.5px; color: #1d4ed8; margin: 2px 0 0; }
.tag { font-size: 12px; border-radius: 999px; padding: 1px 8px; border: 1px solid var(--border); }
.tag-pending_claim { background: #fef3c7; border-color: #fcd34d; }
.tag-completed { background: #dcfce7; border-color: #86efac; }
.tag-manual { background: #fee2e2; border-color: #fca5a5; }
.retire-footer { justify-content: flex-end; margin-top: 14px; }
.btn.danger { background: #b42318; border-color: #b42318; }
.ok-text { color: #15803d; font-weight: 600; }
.retire-done { background: #f0fdf4; border: 1px solid #bbf7d0; border-radius: 8px; padding: 10px 12px; margin-top: 10px; font-size: 13px; }
</style>

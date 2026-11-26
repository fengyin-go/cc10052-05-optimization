"""窗口调度器领域服务：管理指标窗口的滚动调度、粒度控制与执行状态回写。

数据链路位置：调度驱动层，按指标口径的聚合窗口驱动计算作业滚动执行，并把
每次窗口的执行结果同步给数据时效监控判定新鲜度。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.services import retirement_flow as flow
from app.services.base import BaseModuleService
from app.store import store


class WindowSchedulerService(BaseModuleService):
    MODULE = "window_scheduler"
    ENTITY = "调度计划"
    OPERATION_TERM = "计算"
    LIST_FIELDS = [
        "计划名称", "指标编码", "窗口粒度", "下次窗口", "上次状态",
        "窗口编号", "窗口编码", "窗口名称", "受理状态", "领取状态", "实际口径版本",
    ]
    REQUIRED_FIELDS = ["计划名称", "指标编码", "窗口粒度"]
    STATUS_ORDER = ["待执行", "执行中", "已完成", "执行失败"]
    ACTION_RULES = {"立即执行": "执行中", "暂停计划": "待执行"}
    NEGATIVE_ACTIONS = []

    CLAIM_ACTIONS = {
        "领取", "领取窗口", "作业领取", "领取并执行", "claim", "acquire",
    }
    EXECUTE_ACTIONS = {"执行", "启动", "启动作业", "execute", "run"}
    MANUAL_ACTIONS = {"转人工", "转人工处理", "人工处理", "transfer_manual", "manual"}
    REPLAY_ACTIONS = {"复算", "回放", "按原口径复算", "原口径回放", "replay"}
    NEXT_ACTIONS = {"触发下一窗口", "调度下一窗口", "下一窗口", "trigger_next", "next_window"}
    ELIGIBILITY_ACTIONS = {"资格", "领取资格", "执行资格", "校验资格", "eligibility"}

    def _is_window_row(self, entry: dict[str, Any]) -> bool:
        return entry.get("记录类型") == "窗口" or bool(entry.get("窗口编号") or entry.get("窗口编码"))

    def list_entries(self, *, filters=None, keyword=None, status=None, page=1, size=20):
        """兼容窗口双状态：主状态「已受理」+ 领取状态「待领取」。
        按 已受理/待领取 过滤时，窗口行的任一状态字段命中即返回。"""
        if status not in ("已受理", "待领取"):
            return super().list_entries(
                filters=filters, keyword=keyword, status=status, page=page, size=size)

        rows, _ = super().list_entries(
            filters=filters, keyword=keyword, status=None, page=1, size=1_000_000)
        rows = [
            r for r in rows
            if r.get("status") == status
            or r.get("受理状态") == status
            or r.get("领取状态") == status
        ]
        total = len(rows)
        start = (page - 1) * size
        return rows[start:start + size], total

    def run_action(
        self,
        entry_id: int,
        action: str,
        context: dict[str, Any] | None = None,
    ):
        context = context or {}
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"

        # 触发下一窗口不依赖具体行 id（但仍允许挂在任意计划行动作上）
        if action in self.NEXT_ACTIONS:
            result = flow.trigger_next_window(context)
            return result.get("window") or entry, result["message"], self._extra(result)

        if action in self.ELIGIBILITY_ACTIONS:
            decision = flow.issue_qualification(entry)
            return entry, "服务端资格判定完成", {
                "ok": True, "eligibility": decision, "qualification": decision,
                "资格": decision, "eligible": decision.get("eligible"),
            }

        if action in self.REPLAY_ACTIONS:
            result = flow.replay_window(entry_id, context)
            return result.get("window") or entry, result["message"], self._extra(result)

        if action in self.MANUAL_ACTIONS:
            result = flow.transfer_manual(entry_id, context)
            return result.get("window") or entry, result["message"], self._extra(result)

        if action in self.CLAIM_ACTIONS:
            result = flow.claim_window(entry_id, context)
            return result.get("window") or entry, result["message"], self._extra(result)

        # 窗口行上的「立即执行 / 执行」必须先过服务端资格判定，不能像旧页面那样直接翻状态
        if action in self.EXECUTE_ACTIONS or (action == "立即执行" and self._is_window_row(entry)):
            result = flow.claim_window(entry_id, context)
            return result.get("window") or entry, result["message"], self._extra(result)

        return super().run_action(entry_id, action, context)

    @staticmethod
    def _extra(result: dict[str, Any]) -> dict[str, Any]:
        return {
            "ok": bool(result.get("ok")),
            "window": result.get("window"),
            "batch": result.get("batch"),
            "batches": result.get("batches"),
            "job": result.get("job") or result.get("compute"),
            "eligibility": result.get("eligibility") or result.get("qualification"),
            "qualification": result.get("qualification") or result.get("eligibility"),
            "impacts": result.get("impacts"),
            "idempotent": result.get("idempotent"),
            "stale": result.get("stale"),
            "eligible": result.get("eligible"),
            "actual_caliber": result.get("actual_caliber"),
            "实际口径版本": result.get("实际口径版本"),
        }

    # ---- 业务扩展：窗口调度与状态回写 ----

    def trigger_window(self, entry_id: int) -> dict[str, Any]:
        """触发一次窗口调度，驱动指标计算作业并向时效监控回写状态。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None or entry.get("status") != "待执行":
            return {"ok": False, "message": "仅待执行计划可触发"}
        metric_code = str(entry.get("指标编码", ""))
        metric = next((m for m in store.rows("metric_catalog") if m.get("指标编码") == metric_code), None)
        if metric is None or metric.get("status") != "已生效":
            entry["status"] = "执行失败"
            entry["上次状态"] = "执行失败"
            entry["abnormal"] = True
            return {"ok": False, "message": f"口径 {metric_code} 未生效，调度失败"}
        entry["status"] = "已完成"
        entry["上次状态"] = "已完成"
        entry["pending"] = False
        entry["下次窗口"] = datetime.now(timezone.utc).isoformat()
        compute_rows = store.rows("metric_compute")
        compute_rows.append({
            "id": max((int(r.get("id", 0)) for r in compute_rows), default=0) + 1,
            "作业名称": f"{entry.get('计划名称', '调度')}窗口作业",
            "指标编码": metric_code,
            "计算窗口": entry.get("窗口粒度", "日窗口"),
            "窗口水位": entry.get("下次窗口", datetime.now(timezone.utc).isoformat()),
            "作业状态": "待执行",
            "status": "待执行",
            "pending": True,
            "abnormal": False,
        })
        return {"ok": True, "message": f"窗口已调度，作业已创建（{entry.get('窗口粒度', '')}）"}

    def pause_plan(self, entry_id: int, reason: str) -> dict[str, Any]:
        """暂停调度计划并通知数据时效监控进入延迟观察。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None or entry.get("status") != "执行中":
            return {"ok": False, "message": "仅执行中计划可暂停"}
        if not reason.strip():
            return {"ok": False, "message": "暂停必须填写原因"}
        entry["status"] = "待执行"
        entry["上次状态"] = "已暂停"
        entry["pending"] = True
        entry["暂停原因"] = reason
        freshness_rows = store.rows("data_freshness")
        matched = [f for f in freshness_rows if f.get("监控对象") == f"window_scheduler:{entry_id}"]
        for row in matched:
            row["status"] = "延迟"
            row["时效等级"] = "延迟"
            row["pending"] = True
        return {"ok": True, "message": f"计划已暂停（{reason}），时效监控进入延迟观察"}

    def batch_trigger_due(self) -> dict[str, Any]:
        """批量触发全部到期窗口。"""
        due_rows = [r for r in store.rows(self.MODULE) if r.get("status") == "待执行"]
        done, failed = 0, 0
        for row in due_rows:
            if self.trigger_window(int(row.get("id", 0))).get("ok"):
                done += 1
            else:
                failed += 1
        return {"ok": True, "message": f"批量调度完成：成功 {done}，失败 {failed}"}

    def consume_from_metric_catalog(self, metric_code: str) -> list[dict[str, Any]]:
        """读取指标口径中心该口径的版本信息，校验调度口径一致性。"""
        return [
            {"口径版本": m.get("口径版本", ""), "聚合窗口": m.get("聚合窗口", ""), "状态": m.get("status", "")}
            for m in store.rows("metric_catalog")
            if m.get("指标编码") == metric_code
        ]

    def rollback_window(self, entry_id: int, to_window: str) -> dict[str, Any]:
        """回退窗口重算：把下次窗口拨回并重建计算作业。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None or not to_window.strip():
            return {"ok": False, "message": "计划不存在或回退窗口为空"}
        if to_window >= str(entry.get("下次窗口", "")):
            return {"ok": False, "message": "回退窗口必须早于当前下次窗口"}
        entry["下次窗口"] = to_window
        entry["status"] = "待执行"
        entry["pending"] = True
        entry["回退标记"] = to_window
        return {"ok": True, "message": f"窗口已回退到 {to_window}，等待重算"}

    def produce_to_anomaly_metric(self, entry_id: int) -> dict[str, Any]:
        """把连续执行失败的计划登记为指标异常事件。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None or str(entry.get("上次状态", "")) != "执行失败":
            return {"ok": False, "message": "计划无连续失败记录"}
        anomaly_rows = store.rows("anomaly_metric")
        anomaly_rows.append({
            "id": max((int(r.get("id", 0)) for r in anomaly_rows), default=0) + 1,
            "异常编号": f"AN-WS-{entry_id}",
            "指标编码": entry.get("指标编码", ""),
            "基线区间": entry.get("窗口粒度", ""),
            "观测值": "调度连续失败",
            "异常评分": "0.8",
            "status": "待确认",
            "pending": True,
            "abnormal": False,
        })
        return {"ok": True, "message": "调度失败已登记为异常事件"}

    def export_plan_timeline(self, metric_code: str) -> list[dict[str, Any]]:
        """导出指标的调度时间线，供指标查询服务展示刷新策略。"""
        return [
            {
                "计划名称": r.get("计划名称", ""),
                "窗口粒度": r.get("窗口粒度", ""),
                "下次窗口": r.get("下次窗口", ""),
                "上次状态": r.get("上次状态", ""),
            }
            for r in store.rows(self.MODULE) if r.get("指标编码") == metric_code
        ]

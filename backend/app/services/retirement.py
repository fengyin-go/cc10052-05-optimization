"""退役记录与调度批次的通用资源服务。

流程逻辑都在 retirement_flow 中；这里只声明列表字段，让通用资源路由
也能查询 /api/metric_retirement 与 /api/dispatch_batch。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services import retirement_flow as flow


class MetricRetirementService(BaseModuleService):
    MODULE = "metric_retirement"
    ENTITY = "退役记录"
    LIST_FIELDS = ["退役单号", "指标编码", "口径版本", "替代口径版本", "发起人", "退役状态", "确认时间"]
    REQUIRED_FIELDS: list[str] = []
    STATUS_ORDER = ["已退役"]
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS: list[str] = []

    def list_entries(self, *, filters=None, keyword=None, status=None, page=1, size=20):
        # 用回填后的记录（含最新实际口径），其余过滤/分页仍走基类逻辑
        rows = flow.list_retirements()
        # 直接复用基类的过滤分页：临时把 store 行替换为回填视图代价大，
        # 这里内联同样的过滤语义。
        rows = list(rows)
        for field, expected in (filters or {}).items():
            if field in self.LIST_FIELDS:
                rows = [r for r in rows if expected.casefold() in str(r.get(field, "")).casefold()]
        if keyword:
            field = self.LIST_FIELDS[0]
            rows = [r for r in rows if keyword.casefold() in str(r.get(field, "")).casefold()]
        if status:
            rows = [r for r in rows if r.get("status") == status or r.get("退役状态") == status]
        total = len(rows)
        start = (page - 1) * size
        return rows[start:start + size], total

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        return flow.get_retirement(entry_id)


class DispatchBatchService(BaseModuleService):
    MODULE = "dispatch_batch"
    ENTITY = "调度批次"
    LIST_FIELDS = [
        "批次号", "调度批次", "窗口编号", "窗口名称", "指标编码",
        "批次类型", "处置方式", "实际口径版本", "退役结论", "原因", "status",
    ]
    REQUIRED_FIELDS: list[str] = []
    STATUS_ORDER = ["已执行", "已转人工", "已受理", "已复算"]
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS: list[str] = []

"""口径退役 × 窗口领取流程的专用接口。

通用资源路由 /api/{module}/... 之外，这里补齐：
- 退役影响清单预览 / 退役确认 / 退役记录查询；
- 窗口资格判定、领取、执行、转人工、原口径复算、触发下一窗口；
- 调度批次查询。

为兼容不同调用习惯，同一能力挂了若干路径别名；业务逻辑只有
app.services.retirement_flow 一份。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from app.services import retirement_flow as flow

router = APIRouter(prefix="/api", tags=["退役与窗口领取流程"])


class FlowPayload(BaseModel):
    # 全部字段可选：流程层只把它们当参考，权威结论由服务端重算。
    model_config = {"extra": "allow"}

    replacement_id: int | str | None = None
    replacement: str | dict[str, Any] | None = None
    replacement_version: str | None = None
    operator: str | None = None
    reason: str | None = None
    confirm: bool | None = None

    window_id: int | str | None = None
    window: int | str | dict[str, Any] | None = None
    window_no: str | None = None
    window_code: str | None = None
    qualification_id: str | None = None
    qid: str | None = None
    caliber: str | None = None
    client_status: str | None = None
    metric_code: str | None = None
    指标编码: str | None = None
    idempotency_key: str | None = None


def _body(payload: FlowPayload | None) -> dict[str, Any]:
    return payload.model_dump() if payload is not None else {}


# ============================ 退役影响清单 / 确认 ============================

@router.get("/metric_catalog/{metric_ref}/retirement-impact")
@router.get("/metric_catalog/{metric_ref}/retire-impact")
@router.get("/metric_catalog/{metric_ref}/deprecation-impact")
@router.get("/metric_catalog/{metric_ref}/impact")
@router.get("/metric_catalog/{metric_ref}/retirement-preview")
def retirement_impact(metric_ref: str, replacement: str | None = None,
                      replacement_version: str | None = None) -> dict[str, Any]:
    payload = {"replacement": replacement, "replacement_version": replacement_version}
    return flow.build_impact(metric_ref, payload)


@router.get("/metric_catalog/retire-impact/{metric_ref}")
@router.get("/retirements/impact/{metric_ref}")
def retirement_impact_prefixed(metric_ref: str, replacement_version: str | None = None) -> dict[str, Any]:
    return flow.build_impact(metric_ref, {"replacement_version": replacement_version})


@router.post("/metric_catalog/{metric_ref}/retire-preview")
def retirement_impact_post(metric_ref: str, payload: FlowPayload | None = None) -> dict[str, Any]:
    return flow.build_impact(metric_ref, _body(payload))


@router.post("/metric_catalog/{metric_ref}/retire")
@router.post("/metric_catalog/{metric_ref}/deprecate")
@router.post("/metric_catalog/{metric_ref}/confirm-retire")
@router.post("/metric_catalog/{metric_ref}/retirement")
def retire_metric(metric_ref: str, payload: FlowPayload | None = None) -> dict[str, Any]:
    return flow.confirm_retirement(metric_ref, _body(payload))


@router.post("/metric_catalog/retire")
def retire_metric_collection(payload: FlowPayload) -> dict[str, Any]:
    data = _body(payload)
    ref = data.get("id") or data.get("entry_id") or data.get("metric_id") or data.get("metric")
    return flow.confirm_retirement(ref, data)


# ============================ 退役记录 ============================

def _retirement_page() -> dict[str, Any]:
    items = flow.list_retirements()
    return {"ok": True, "items": items, "total": len(items), "page": 1, "size": max(len(items), 1),
            "records": items, "retirements": items}


@router.get("/retirements")
@router.get("/retirement")
@router.get("/metric_retirement_records")
@router.get("/retirement-records")
@router.get("/deprecations")
def list_retirements_alias() -> dict[str, Any]:
    return _retirement_page()


@router.get("/retirements/{rid}")
@router.get("/retirement/{rid}")
def get_retirement_alias(rid: str) -> dict[str, Any]:
    record = flow.get_retirement(rid)
    if record is None:
        return {"ok": False, "message": f"退役记录 {rid} 不存在"}
    return {"ok": True, **record}


@router.get("/metric_catalog/retirements")
def list_retirements_nested() -> dict[str, Any]:
    return _retirement_page()


@router.get("/metric_catalog/retirements/{rid}")
def get_retirement_nested(rid: str) -> dict[str, Any]:
    return get_retirement_alias(rid)


# ============================ 窗口看板 / 资格 ============================

@router.get("/window_scheduler/board")
def scheduler_board() -> dict[str, Any]:
    return flow.scheduler_board()


@router.get("/window_scheduler/windows")
@router.get("/window_scheduler/window-list")
def list_windows() -> dict[str, Any]:
    board = flow.scheduler_board()
    items = board["windows"]
    return {"ok": True, "items": items, "total": len(items), "page": 1,
            "size": max(len(items), 1), "windows": items}


@router.get("/windows")
@router.get("/scheduler/windows")
def list_windows_alias() -> dict[str, Any]:
    return list_windows()


@router.get("/window_scheduler/batches")
@router.get("/window_scheduler/dispatch-batches")
@router.get("/window_scheduler/batch-list")
@router.get("/dispatch_batches")
@router.get("/batches")
def list_batches(window_id: str | None = None) -> dict[str, Any]:
    items = flow.list_batches(window_id)
    return {"ok": True, "items": items, "total": len(items), "page": 1,
            "size": max(len(items), 1), "batches": items, "dispatch_batches": items}


@router.get("/window_scheduler/windows/{wid}")
@router.get("/windows/{wid}")
def get_window(wid: str) -> dict[str, Any]:
    window = flow.find_window(wid)
    if window is None:
        return {"ok": False, "message": f"窗口 {wid} 不存在"}
    data = dict(window)
    data["eligibility"] = flow.issue_qualification(window)
    data["batches"] = flow.list_batches(window.get("id"))
    return {"ok": True, **data}


@router.get("/window_scheduler/windows/{wid}/eligibility")
@router.get("/window_scheduler/windows/{wid}/qualification")
@router.get("/windows/{wid}/eligibility")
@router.get("/scheduler/windows/{wid}/eligibility")
def window_eligibility(wid: str) -> dict[str, Any]:
    window = flow.find_window(wid)
    if window is None:
        return {"ok": False, "eligible": False, "message": f"窗口 {wid} 不存在"}
    decision = flow.issue_qualification(window)
    return {"ok": True, **decision}


# ============================ 领取 / 执行 / 人工 / 复算 ============================

@router.post("/window_scheduler/windows/{wid}/claim")
@router.post("/windows/{wid}/claim")
@router.post("/scheduler/windows/{wid}/claim")
def claim_window(wid: str, payload: FlowPayload | None = None) -> dict[str, Any]:
    return flow.claim_window(wid, _body(payload))


@router.post("/window_scheduler/claim")
def claim_window_collection(payload: FlowPayload) -> dict[str, Any]:
    data = _body(payload)
    return flow.claim_window(data.get("window_id") or data.get("window"), data)


# 短路径别名：/api/window_scheduler/{窗口}/claim|execute|manual|replay|eligibility
@router.get("/window_scheduler/{wid}/eligibility")
@router.get("/window_scheduler/{wid}/qualification")
def window_eligibility_short(wid: str) -> dict[str, Any]:
    window = flow.find_window(wid)
    if window is None:
        return {"ok": False, "eligible": False, "message": f"窗口 {wid} 不存在"}
    decision = flow.issue_qualification(window)
    return {"ok": True, **decision}


@router.post("/window_scheduler/{wid}/claim")
@router.post("/window_scheduler/{wid}/receive")
def claim_window_short(wid: str, payload: FlowPayload | None = None) -> dict[str, Any]:
    return flow.claim_window(wid, _body(payload))


@router.post("/window_scheduler/windows/{wid}/eligibility")
@router.post("/window_scheduler/windows/{wid}/qualify")
@router.post("/window_scheduler/{wid}/qualify")
def window_eligibility_post(wid: str, payload: FlowPayload | None = None) -> dict[str, Any]:
    window = flow.find_window(wid)
    if window is None:
        return {"ok": False, "eligible": False, "message": f"窗口 {wid} 不存在"}
    decision = flow.issue_qualification(window)
    return {"ok": True, **decision}


@router.post("/window_scheduler/{wid}/execute")
def execute_window_short(wid: str, payload: FlowPayload | None = None) -> dict[str, Any]:
    return flow.execute_window(wid, _body(payload))


@router.post("/window_scheduler/{wid}/manual")
def manual_window_short(wid: str, payload: FlowPayload | None = None) -> dict[str, Any]:
    return flow.transfer_manual(wid, _body(payload))


@router.post("/window_scheduler/{wid}/replay")
def replay_window_short(wid: str, payload: FlowPayload | None = None) -> dict[str, Any]:
    return flow.replay_window(wid, _body(payload))


@router.post("/metric_compute/claim")
def claim_compute_collection(payload: FlowPayload) -> dict[str, Any]:
    data = _body(payload)
    return flow.claim_window(data.get("window_id") or data.get("window"), data)


@router.post("/window_scheduler/windows/{wid}/execute")
@router.post("/windows/{wid}/execute")
def execute_window(wid: str, payload: FlowPayload | None = None) -> dict[str, Any]:
    return flow.execute_window(wid, _body(payload))


@router.post("/window_scheduler/windows/{wid}/manual")
@router.post("/window_scheduler/windows/{wid}/transfer-manual")
@router.post("/windows/{wid}/manual")
def manual_window(wid: str, payload: FlowPayload | None = None) -> dict[str, Any]:
    return flow.transfer_manual(wid, _body(payload))


@router.post("/window_scheduler/windows/{wid}/replay")
@router.post("/windows/{wid}/replay")
@router.post("/metric_compute/windows/{wid}/replay")
def replay_window(wid: str, payload: FlowPayload | None = None) -> dict[str, Any]:
    return flow.replay_window(wid, _body(payload))


@router.post("/window_scheduler/replay")
@router.post("/metric_compute/replay")
def replay_window_collection(payload: FlowPayload) -> dict[str, Any]:
    data = _body(payload)
    return flow.replay_window(data.get("window_id") or data.get("window"), data)


@router.post("/window_scheduler/trigger-next")
@router.post("/window_scheduler/next-window")
@router.post("/window_scheduler/windows/next")
@router.post("/scheduler/trigger-next")
def trigger_next(payload: FlowPayload | None = None) -> dict[str, Any]:
    return flow.trigger_next_window(_body(payload))


@router.post("/window_scheduler/next")
def trigger_next_alias(payload: FlowPayload | None = None) -> dict[str, Any]:
    return flow.trigger_next_window(_body(payload))

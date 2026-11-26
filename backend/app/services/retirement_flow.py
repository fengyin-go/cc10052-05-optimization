"""口径退役 × 窗口领取 的一致性流程。

这是本次改造的核心领域逻辑，路由层与各模块服务都只做薄分派，所有状态判断
集中在这里，保证：

1. 退役前返回服务端实时计算的「退役影响清单」；
2. 窗口领取资格永远以服务端当下的口径/退役状态重新判定，不信客户端回传的
   旧状态、旧口径或旧资格令牌；
3. 同一窗口重复发起只保留一份正式计算（按幂等键去重）；
4. 实际执行 / 转人工 / 原口径复算 / 新窗口受理，都生成带「口径 + 原因 +
   退役结论」的调度批次；
5. 已跑完且确认的历史窗口始终能用原口径回放。

当前实现使用 app.store 的内存表，函数式写法方便路由与服务层复用。
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any

from app.store import store

# ---- 常量：状态 / 结论代码（同时给中文文案，接口两种风格都返回） ----

WINDOW_TABLE = "window_scheduler"
CATALOG_TABLE = "metric_catalog"
COMPUTE_TABLE = "metric_compute"
RETIRE_TABLE = "metric_retirement"
BATCH_TABLE = "dispatch_batch"
API_TABLE = "metric_api"

PENDING_CLAIM = "待领取"
ACCEPTED = "已受理"
COMPLETED = "已完成"
CONFIRMED = "已确认"
MANUAL = "已转人工"

REASON_RETIRED_SWITCH = (
    "指标 {code} {ver} 已退役；该窗口退役前已受理但尚未被作业领取，"
    "领取资格改按已生效的替代口径 {rep} 核发"
)
REASON_NO_REPLACEMENT = "指标 {code} {ver} 已退役且没有可用的生效替代口径，不能自动执行，转人工处理"
REASON_STALE_QUALIFICATION = (
    "领取资格来自口径退役之前的旧页面/旧令牌，服务端口径版本已变化，"
    "旧状态不能作为绕过退役的依据；请按最新资格重新领取"
)
CONCLUSION_SWITCH = "RETIRED_SWITCH_REPLACEMENT"
CONCLUSION_MANUAL = "RETIRED_NO_REPLACEMENT_MANUAL"
CONCLUSION_REPLAY = "HISTORICAL_ORIGINAL_CALIBER_REPLAYABLE"
CONCLUSION_EFFECTIVE = "CALIBER_EFFECTIVE"
CONCLUSION_NEW_AFTER_RETIRE = "ACCEPTED_AFTER_RETIREMENT_USES_CURRENT"
CONCLUSION_ALREADY_DONE = "WINDOW_ALREADY_OFFICIAL_COMPUTED"

_LOCK = threading.RLock()
# 资格令牌与口径版本修订号：退役确认会推进 revision，使旧页面拿到的资格失效。
_QUALIFICATIONS: dict[str, dict[str, Any]] = {}
_STATE = {"revision": 1, "qual_seq": 0}


# ============================== 基础工具 ==============================

def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def next_id(rows: list[dict[str, Any]]) -> int:
    return max((int(r.get("id", 0) or 0) for r in rows), default=0) + 1


def _version_tuple(version: Any) -> tuple[int, ...]:
    text = str(version or "v0").strip().lstrip("vV")
    parts: list[int] = []
    for piece in text.split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts or [0])


def window_rows() -> list[dict[str, Any]]:
    """窗口台账：window_scheduler 表中 记录类型=窗口 的行。

    若历史数据没有打 记录类型 标记，则把带「窗口编号/窗口编码」字段的行也视作窗口。
    """
    rows = store.rows(WINDOW_TABLE)
    typed = [r for r in rows if r.get("记录类型") == "窗口"]
    if typed:
        return typed
    return [r for r in rows if r.get("窗口编号") or r.get("窗口编码")]


def find_window(ref: Any) -> dict[str, Any] | None:
    """按 窗口编码 / 窗口编号 / 窗口名称 / 主键 定位窗口。

    注意必须先匹配窗口业务编号（如 "01"、"WIN-01"、"01号窗口"），再退到数字主键，
    否则 "01" 会被 int 化后误匹配到 id=1 的普通计划行。
    """
    if ref is None or str(ref).strip() == "":
        return None
    text = str(ref).strip()
    windows = window_rows()
    # 1) 业务编码/编号/名称/主键 在窗口台账内精确匹配
    for key in ("窗口编码", "窗口编号", "窗口名称", "id"):
        for row in windows:
            if str(row.get(key, "")) == text:
                return row
    # 2) 数字主键：窗口台账没命中时，允许直接命中 window_scheduler 表中的行
    if text.isdigit():
        hit = store.find(WINDOW_TABLE, int(text))
        if hit is not None:
            return hit
    # 3) 宽松包含：例如传 "01号" 或 "WIN-01" 的一部分
    for key in ("窗口名称", "窗口编码", "窗口编号", "计划名称"):
        for row in windows:
            value = str(row.get(key, ""))
            if value and (text in value or value in text):
                return row
    return None


def metric_versions(code: str) -> list[dict[str, Any]]:
    return [m for m in store.rows(CATALOG_TABLE) if str(m.get("指标编码", "")) == str(code)]


def find_metric(ref: Any) -> dict[str, Any] | None:
    if ref is None:
        return None
    if isinstance(ref, dict):
        return ref
    text = str(ref).strip()
    if text.isdigit():
        row = store.find(CATALOG_TABLE, int(text))
        if row is not None:
            return row
    rows = store.rows(CATALOG_TABLE)
    # RATE@v1 / RATE:v1 / RATE-v1
    if "@" in text or ":" in text:
        sep = "@" if "@" in text else ":"
        code, ver = text.split(sep, 1)
        hit = next((m for m in rows if m.get("指标编码") == code and str(m.get("口径版本")) == ver), None)
        if hit:
            return hit
    for row in rows:
        if str(row.get("指标编码", "")) == text:
            return row
    return None


def effective_replacement(code: str, retired_version: str | None = None) -> dict[str, Any] | None:
    """找到该指标当前可作为替代的生效口径：显式标记优先，否则取最高生效版本。"""
    versions = [
        m for m in metric_versions(code)
        if m.get("status") == "已生效" and str(m.get("口径版本", "")) != str(retired_version or "")
    ]
    flagged = [m for m in versions if m.get("是否替代口径") is True or m.get("替代口径") is True]
    pool = flagged or versions
    if not pool:
        return None
    return sorted(pool, key=lambda m: _version_tuple(m.get("口径版本")), reverse=True)[0]


def caliber_label(metric: dict[str, Any] | None, version: str | None = None) -> str:
    if not metric and not version:
        return ""
    code = metric.get("指标编码", "") if metric else ""
    ver = version or (metric.get("口径版本", "") if metric else "")
    return f"{code} {ver}".strip()


# ============================== 正式计算与批次 ==============================

def official_compute(window: dict[str, Any]) -> dict[str, Any] | None:
    code = window.get("窗口编码") or f"WIN-{window.get('窗口编号')}"
    metric = window.get("指标编码")
    key = f"{metric}|{code}|official"
    for job in store.rows(COMPUTE_TABLE):
        if job.get("幂等键") == key:
            return job
    no = window.get("窗口编号")
    for job in store.rows(COMPUTE_TABLE):
        if job.get("正式") is not True and job.get("official") is not True:
            continue
        if metric and job.get("指标编码") and job.get("指标编码") != metric:
            continue
        if code and job.get("窗口编码") == code:
            return job
        if no and str(job.get("窗口编号", "")) == str(no):
            return job
    return None


def list_batches(window_ref: Any = None) -> list[dict[str, Any]]:
    rows = list(store.rows(BATCH_TABLE))
    if window_ref is None:
        return rows
    window = find_window(window_ref)
    if window is None:
        return []
    wid = window.get("id")
    code = window.get("窗口编码")
    no = window.get("窗口编号")
    metric = window.get("指标编码")
    return [
        b for b in rows
        if b.get("window_id") == wid
        or (code and b.get("窗口编码") == code
            and (not metric or not b.get("指标编码") or b.get("指标编码") == metric))
        or (no and str(b.get("窗口编号", "")) == str(no)
            and (not metric or not b.get("指标编码") or b.get("指标编码") == metric))
    ]


def create_batch(
    *,
    window: dict[str, Any] | None,
    batch_type: str,
    disposition: str,
    actual_version: str,
    conclusion: str,
    conclusion_code: str,
    reason: str,
    requested_version: str | None = None,
    metric_code: str | None = None,
    job_id: int | None = None,
    status_text: str | None = None,
    idempotency_key: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    rows = store.rows(BATCH_TABLE)
    if idempotency_key:
        existing = next((b for b in rows if b.get("幂等键") == idempotency_key), None)
        if existing is not None:
            return existing
    bid = next_id(rows)
    code = metric_code or (window.get("指标编码") if window else "")
    win_no = str(window.get("窗口编号", "") or "") if window else ""
    win_code = window.get("窗口编码", "") if window else ""
    win_name = window.get("窗口名称", "") if window else ""
    batch_no = f"BATCH-{win_code or (f'WIN-{win_no}' if win_no else code)}-{batch_type}-{bid}"
    batch: dict[str, Any] = {
        "id": bid,
        "批次号": batch_no,
        "调度批次": batch_no,
        "批次名称": f"{win_name or code or '调度'}-{batch_type}",
        "window_id": window.get("id") if window else None,
        "窗口编号": win_no,
        "窗口编码": win_code,
        "窗口名称": win_name,
        "指标编码": code,
        "批次类型": batch_type,
        "触发类型": batch_type,
        "处置方式": disposition,
        "requested_caliber": requested_version or "",
        "申请口径版本": requested_version or "",
        "caliber": actual_version or "",
        "口径版本": actual_version or "",
        "caliber_version": actual_version or "",
        "actual_caliber": actual_version or "",
        "actual_caliber_version": actual_version or "",
        "实际口径版本": actual_version or "",
        "对应口径": f"{code} {actual_version}".strip(),
        "retirement_conclusion": conclusion,
        "退役结论": conclusion,
        "conclusion_code": conclusion_code,
        "reason": reason,
        "原因": reason,
        "作业id": job_id,
        "计算作业id": job_id,
        "status": status_text or disposition,
        "时间": now_iso(),
        "幂等键": idempotency_key or "",
        "pending": False,
        "abnormal": disposition == MANUAL,
    }
    if extra:
        batch.update(extra)
    rows.append(batch)
    return batch


def create_official_compute(
    window: dict[str, Any],
    actual_version: str,
    *,
    requested_version: str,
    conclusion: str,
    reason: str,
) -> dict[str, Any]:
    """创建（或幂等返回）该窗口唯一的正式计算。"""
    existing = official_compute(window)
    if existing is not None:
        return existing
    rows = store.rows(COMPUTE_TABLE)
    win_code = window.get("窗口编码") or f"WIN-{window.get('窗口编号')}"
    key = f"{window.get('指标编码')}|{win_code}|official"
    job = {
        "id": next_id(rows),
        "作业名称": f"{window.get('窗口名称') or win_code}正式计算",
        "指标编码": window.get("指标编码", ""),
        "计算窗口": window.get("窗口名称") or window.get("窗口编号") or win_code,
        "窗口编号": window.get("窗口编号", ""),
        "窗口编码": win_code,
        "窗口水位": now_iso(),
        "作业状态": "已完成",
        "status": "已完成",
        "pending": False,
        "abnormal": False,
        "口径版本": actual_version,
        "实际口径版本": actual_version,
        "申请口径版本": requested_version,
        "计算类型": "正式计算",
        "正式": True,
        "official": True,
        "退役结论": conclusion,
        "原因": reason,
        "幂等键": key,
        "结果值": f"0.{1200 + (int(window.get('window_seq') or window.get('窗口编号') or 1) * 37) % 800:04d}",
    }
    rows.append(job)
    return job


# ============================== 资格判定 ==============================

def _is_terminal_window(window: dict[str, Any]) -> bool:
    status = str(window.get("status", ""))
    return status in (COMPLETED, CONFIRMED, "执行完成") or window.get("confirmed") is True


def resolve_eligibility(window: dict[str, Any]) -> dict[str, Any]:
    """服务端权威资格判定：永远基于当前仓储中的口径/退役状态。"""
    code = str(window.get("指标编码", ""))
    requested = str(
        window.get("申请口径版本")
        or window.get("原始口径版本")
        or window.get("口径版本")
        or ""
    )
    actual_existing = official_compute(window)

    base: dict[str, Any] = {
        "window_id": window.get("id"),
        "窗口编号": window.get("窗口编号", ""),
        "窗口编码": window.get("窗口编码", ""),
        "窗口名称": window.get("窗口名称", ""),
        "指标编码": code,
        "requested_caliber": requested,
        "申请口径版本": requested,
        "window_status": window.get("status", ""),
        "受理状态": window.get("受理状态", ACCEPTED),
        "领取状态": window.get("领取状态", ""),
    }

    # 已有正式计算：重复请求一律幂等返回，绝不产出第二份正式计算。
    if actual_existing is not None:
        actual_ver = str(actual_existing.get("实际口径版本") or actual_existing.get("口径版本") or requested)
        base.update({
            "eligible": True,
            "claimable": False,
            "execution_eligible": False,
            "replayable": True,
            "idempotent": True,
            "资格": "已领取并已产出正式计算（重复发起将幂等返回）",
            "eligibility": "already_official",
            "decision": "already_done",
            "next_action": "replay_or_view",
            "下一步": "查看唯一正式计算 / 按原口径复算",
            "caliber": actual_ver,
            "actual_caliber": actual_ver,
            "实际口径版本": actual_ver,
            "对应口径": caliber_label(find_metric(f"{code}@{actual_ver}"), actual_ver),
            "retirement_conclusion": CONCLUSION_ALREADY_DONE,
            "退役结论": "该窗口已有正式计算，重复发起不会生成第二份",
            "reason": "窗口幂等键已存在正式计算",
            "原因": "窗口幂等键已存在正式计算",
            "job_id": actual_existing.get("id"),
        })
        return base

    # 已跑完/已确认但缺计算记录（极端情况）：允许原口径复算。
    if _is_terminal_window(window):
        base.update({
            "eligible": True,
            "claimable": False,
            "execution_eligible": False,
            "replayable": True,
            "eligibility": "completed_replay_only",
            "decision": "replay_original",
            "next_action": "replay",
            "资格": "无重复执行资格，但具备原口径复算资格",
            "下一步": "按原口径复算 / 回放",
            "caliber": requested,
            "actual_caliber": requested,
            "实际口径版本": requested,
            "对应口径": f"{code} {requested}".strip(),
            "retirement_conclusion": CONCLUSION_REPLAY,
            "退役结论": "窗口已跑完并确认，原口径归档保留，可按原口径复算",
            "reason": "已完成且确认的历史窗口不受口径退役阻断",
            "原因": "已完成且确认的历史窗口不受口径退役阻断",
        })
        return base

    requested_metric = next(
        (m for m in metric_versions(code) if str(m.get("口径版本", "")) == requested),
        None,
    )
    requested_retired = requested_metric is not None and requested_metric.get("status") == "已废弃"
    requested_effective = requested_metric is not None and requested_metric.get("status") == "已生效"

    if requested and not requested_retired and (requested_effective or requested_metric is None):
        # 口径仍生效（或口径记录已不在但没有退役标记）：按原口径执行。
        base.update({
            "eligible": True,
            "claimable": True,
            "execution_eligible": True,
            "manual_required": False,
            "eligibility": "claim_original",
            "decision": "execute_original",
            "next_action": "claim",
            "资格": "具备领取/执行资格（按原生效口径）",
            "下一步": "领取并按申请口径执行",
            "caliber": requested,
            "actual_caliber": requested,
            "实际口径版本": requested,
            "对应口径": f"{code} {requested}".strip(),
            "retirement_conclusion": CONCLUSION_EFFECTIVE,
            "退役结论": "申请口径当前生效，可按原口径受理执行",
            "reason": f"口径 {code} {requested} 当前为生效状态",
            "原因": f"口径 {code} {requested} 当前为生效状态",
        })
        return base

    # 申请口径已退役：寻找替代口径。
    replacement = effective_replacement(code, requested)
    if replacement is not None:
        rep_ver = str(replacement.get("口径版本", ""))
        reason = REASON_RETIRED_SWITCH.format(code=code, ver=requested, rep=rep_ver)
        base.update({
            "eligible": True,
            "claimable": True,
            "execution_eligible": True,
            "manual_required": False,
            "eligibility": "claim_switch_replacement",
            "decision": "switch_execute",
            "next_action": "claim",
            "资格": f"具备领取/执行资格（退役口径不可用，须改用替代口径 {rep_ver}）",
            "下一步": f"领取并改用替代口径 {rep_ver} 执行",
            "replacement_id": replacement.get("id"),
            "replacement_version": rep_ver,
            "替代口径版本": rep_ver,
            "caliber": rep_ver,
            "actual_caliber": rep_ver,
            "实际口径版本": rep_ver,
            "planned_caliber": rep_ver,
            "计划口径版本": rep_ver,
            "对应口径": caliber_label(replacement, rep_ver),
            "requested_caliber_status": "已退役",
            "retirement_conclusion": CONCLUSION_SWITCH,
            "退役结论": f"申请口径 {code} {requested} 已退役，本窗口改用替代口径 {rep_ver}",
            "reason": reason,
            "原因": reason,
        })
        return base

    reason = REASON_NO_REPLACEMENT.format(code=code, ver=requested)
    base.update({
        "eligible": False,
        "claimable": False,
        "execution_eligible": False,
        "manual_required": True,
        "eligibility": "manual_required",
        "decision": "manual",
        "next_action": "manual",
        "资格": "不具备自动执行资格（无可用替代口径，须转人工）",
        "下一步": "转人工处理（无可用替代口径）",
        "caliber": requested,
        "actual_caliber": requested,
        "实际口径版本": requested,
        "对应口径": f"{code} {requested}（已退役）".strip(),
        "retirement_conclusion": CONCLUSION_MANUAL,
        "退役结论": f"申请口径 {code} {requested} 已退役且无替代口径，需转人工",
        "reason": reason,
        "原因": reason,
    })
    return base


def issue_qualification(window: dict[str, Any]) -> dict[str, Any]:
    decision = resolve_eligibility(window)
    with _LOCK:
        _STATE["qual_seq"] += 1
        qid = f"QUAL-{window.get('id')}-{_STATE['revision']}-{_STATE['qual_seq']}"
        qual = {
            "qualification_id": qid,
            "qid": qid,
            "window_id": window.get("id"),
            "window_code": window.get("窗口编码"),
            "revision": _STATE["revision"],
            "decision": decision.get("decision"),
            "caliber": decision.get("caliber"),
            "eligible": decision.get("eligible"),
            "issued_at": now_iso(),
        }
        _QUALIFICATIONS[qid] = qual
    decision["qualification_id"] = qid
    decision["qid"] = qid
    decision["server_time"] = now_iso()
    decision["catalog_revision"] = _STATE["revision"]
    decision["caliber_version"] = decision.get("caliber", "")
    decision["actual_caliber_version"] = decision.get("actual_caliber", "")
    return decision


def check_qualification(qid: Any, window: dict[str, Any]) -> tuple[bool, str]:
    """校验客户端回传的资格令牌。没带令牌不算错（服务端会实时重判）；
    带了但来自旧修订号，则坚决拒绝，防止旧页面绕过退役。"""
    if not qid:
        return True, ""
    qual = _QUALIFICATIONS.get(str(qid))
    if qual is None:
        return False, "资格令牌不存在或已失效，请以服务端返回的最新资格重新领取"
    if qual.get("window_id") != window.get("id"):
        return False, "资格令牌与窗口不匹配"
    if int(qual.get("revision", 0)) != _STATE["revision"]:
        return False, REASON_STALE_QUALIFICATION
    return True, ""


# ============================== 退役影响清单 ==============================

def _classify_impact(window: dict[str, Any], metric: dict[str, Any],
                     replacement: dict[str, Any] | None) -> dict[str, Any]:
    code = str(metric.get("指标编码", ""))
    ver = str(metric.get("口径版本", ""))
    requested = str(window.get("申请口径版本") or window.get("口径版本") or ver)
    existing = official_compute(window)
    batches = list_batches(window)
    actual_version = (
        (existing or {}).get("实际口径版本")
        or (existing or {}).get("口径版本")
        or next((b.get("实际口径版本") for b in reversed(batches) if b.get("实际口径版本")), "")
        or window.get("实际口径版本")
        or ""
    )

    impact: dict[str, Any] = {
        "window_id": window.get("id"),
        "id": window.get("id"),
        "window_no": window.get("窗口编号", ""),
        "window_code": window.get("窗口编码", ""),
        "accepted": True,
        "need_switch": False,
        "can_claim": False,
        "can_replay": False,
        "need_manual": False,
        "窗口编号": window.get("窗口编号", ""),
        "窗口编码": window.get("窗口编码", ""),
        "窗口名称": window.get("窗口名称") or window.get("计划名称", ""),
        "计划名称": window.get("计划名称", ""),
        "window_status": window.get("status", ""),
        "窗口状态": window.get("status", ""),
        "受理状态": window.get("受理状态", ACCEPTED),
        "领取状态": window.get("领取状态", ""),
        "执行状态": window.get("执行状态", ""),
        "confirmed": bool(window.get("confirmed") or window.get("status") == CONFIRMED),
        "指标编码": code,
        "requested_caliber": requested,
        "申请口径版本": requested,
        "actual_caliber": actual_version,
        "实际口径版本": actual_version,
        "已有正式计算": existing is not None,
        "job_id": (existing or {}).get("id"),
    }

    if existing is not None or _is_terminal_window(window):
        original = (existing or {}).get("申请口径版本") or requested or ver
        impact.update({
            "bucket": "completed",
            "影响类别": "已完成/已确认",
            "decision": "replay_original",
            "can_replay": True,
            "处置建议": "保留原口径，可回放复算",
            "next_action": "replay",
            "下一步操作": "按原口径复算",
            "next_action_label": "按原口径复算",
            "planned_caliber": original,
            "计划口径版本": original,
            "actual_caliber": actual_version or original,
            "实际口径版本": actual_version or original,
            "替代口径版本": "",
            "conclusion_code": CONCLUSION_REPLAY,
            "退役结论": "已跑完且确认的历史窗口，按原口径归档保留，可按原口径复算",
            "reason": "历史正式计算已确认，退役不追溯",
            "原因": "历史正式计算已确认，退役不追溯",
        })
        return impact

    # 未完成、未产出正式计算：已受理待领取（或执行中但无正式结果）
    if replacement is not None:
        rep_ver = str(replacement.get("口径版本", ""))
        reason = REASON_RETIRED_SWITCH.format(code=code, ver=ver, rep=rep_ver)
        impact.update({
            "bucket": "pending_claim",
            "影响类别": "已受理·待领取",
            "decision": "switch_execute",
            "need_switch": True,
            "can_claim": True,
            "处置建议": f"领取时改用替代口径 {rep_ver}",
            "next_action": "claim",
            "下一步操作": "领取窗口",
            "next_action_label": "领取并改用 " + rep_ver,
            "replacement_id": replacement.get("id"),
            "替代口径版本": rep_ver,
            "planned_caliber": rep_ver,
            "计划口径版本": rep_ver,
            "actual_caliber": actual_version or "",
            "conclusion_code": CONCLUSION_SWITCH,
            "退役结论": f"窗口已受理未领取，退役后领取资格改按替代口径 {rep_ver} 核发",
            "reason": reason,
            "原因": reason,
        })
        return impact

    reason = REASON_NO_REPLACEMENT.format(code=code, ver=ver)
    impact.update({
        "bucket": "manual",
        "影响类别": "已受理·无替代口径",
        "decision": "manual",
        "need_manual": True,
        "处置建议": "转人工处理",
        "next_action": "manual",
        "下一步操作": "转人工处理",
        "next_action_label": "转人工处理",
        "替代口径版本": "",
        "planned_caliber": ver,
        "计划口径版本": ver,
        "actual_caliber": actual_version or "",
        "conclusion_code": CONCLUSION_MANUAL,
        "退役结论": "窗口已受理但无可用替代口径，领取将被拒绝并转人工",
        "reason": reason,
        "原因": reason,
    })
    return impact


def build_impact(metric_ref: Any, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """生成退役影响清单（不落库），供确认界面展示。"""
    payload = payload or {}
    metric = find_metric(metric_ref)
    if metric is None:
        return {"ok": False, "message": "口径不存在，无法生成退役影响清单"}
    code = str(metric.get("指标编码", ""))
    ver = str(metric.get("口径版本", ""))

    replacement = None
    rep_ref = payload.get("replacement_id") or payload.get("replacement") or payload.get("替代口径")
    if rep_ref:
        if isinstance(rep_ref, (int, str)) and str(rep_ref).isdigit():
            replacement = store.find(CATALOG_TABLE, int(str(rep_ref)))
        elif isinstance(rep_ref, dict):
            replacement = rep_ref
        else:
            replacement = find_metric(rep_ref) or next(
                (m for m in metric_versions(code) if str(m.get("口径版本")) == str(rep_ref)), None)
    if replacement is None and payload.get("replacement_version"):
        rep_ver = str(payload["replacement_version"])
        replacement = next((m for m in metric_versions(code) if str(m.get("口径版本")) == rep_ver), None)
    if replacement is None:
        replacement = effective_replacement(code, ver)

    impacts = [_classify_impact(w, metric, replacement) for w in metric_windows(code, ver)]
    summary = {
        "影响窗口总数": len(impacts),
        "待领取数": sum(1 for i in impacts if i["bucket"] == "pending_claim"),
        "已完成数": sum(1 for i in impacts if i["bucket"] == "completed"),
        "转人工数": sum(1 for i in impacts if i["bucket"] == "manual"),
        "pending_claim": sum(1 for i in impacts if i["bucket"] == "pending_claim"),
        "completed": sum(1 for i in impacts if i["bucket"] == "completed"),
        "manual": sum(1 for i in impacts if i["bucket"] == "manual"),
    }
    return {
        "ok": True,
        "message": f"已生成 {code} {ver} 的退役影响清单，共 {len(impacts)} 个相关窗口",
        "metric": metric,
        "指标编码": code,
        "口径版本": ver,
        "replacement": replacement,
        "替代口径": replacement,
        "替代口径版本": (replacement or {}).get("口径版本", ""),
        "impacts": impacts,
        "影响清单": impacts,
        "windows": impacts,
        "summary": summary,
        "影响汇总": summary,
    }


def metric_windows(code: str, ver: str | None = None) -> list[dict[str, Any]]:
    """与该口径相关的窗口：同指标，且申请/原始/实际口径命中该版本，或没有版本标记。"""
    result = []
    for w in window_rows():
        if str(w.get("指标编码", "")) != str(code):
            continue
        if ver:
            versions = {
                str(w.get("申请口径版本", "")),
                str(w.get("原始口径版本", "")),
                str(w.get("口径版本", "")),
            }
            if ver not in versions and not official_compute(w):
                # 新版本窗口（申请口径已经是别的版本）不属于本次退役影响面
                requested = str(w.get("申请口径版本") or w.get("口径版本") or "")
                if requested and requested != ver:
                    continue
        result.append(w)
    result.sort(key=lambda w: int(w.get("window_seq") or w.get("id") or 0))
    return result


# ============================== 退役确认 ==============================

def confirm_retirement(metric_ref: Any, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """确认退役：服务端重算影响清单 → 口径置废 → 落退役记录 → 作废旧资格。"""
    payload = payload or {}
    with _LOCK:
        metric = find_metric(metric_ref)
        if metric is None:
            return {"ok": False, "message": "口径不存在，不能退役"}
        metric_id = metric.get("id")
        code = str(metric.get("指标编码", ""))
        ver = str(metric.get("口径版本", ""))

        # 幂等：该口径已有退役记录，直接返回原记录（可能已被后续领取更新实际口径）
        existing_record = next(
            (r for r in store.rows(RETIRE_TABLE) if r.get("metric_id") == metric_id
             or (r.get("指标编码") == code and str(r.get("口径版本")) == ver)),
            None,
        )
        already_deprecated = metric.get("status") == "已废弃"
        if existing_record is not None and (already_deprecated or payload.get("idempotent_reuse", True)):
            hydrated = get_retirement(existing_record["id"])
            hydrated["ok"] = True
            hydrated["idempotent"] = True
            message = f"口径 {code} {ver} 已退役，返回既有退役记录"
            hydrated["message"] = message
            return {
                "ok": True,
                "idempotent": True,
                "message": message,
                "retirement": hydrated,
                "record": hydrated,
                "entry": hydrated,
                "id": hydrated.get("id"),
                "retirement_id": hydrated.get("id"),
                "impacts": hydrated.get("impacts", []),
                "affected_windows": hydrated.get("impacts", []),
                "goto": "/window_scheduler",
            }

        # 兼容通用动作接口的既有行为：草稿/生效口径都允许执行「废弃口径」；
        # 主场景针对「已生效」口径。已废弃但缺退役单时也允许补建记录。
        impact_pack = build_impact(metric, payload)
        impacts = impact_pack["impacts"]
        replacement = impact_pack.get("replacement")

        # 1) 口径状态流转（保留原 deprecate_metric 的查询接口联动下线）
        metric["status"] = "已废弃"
        metric["pending"] = False
        metric["口径状态"] = "已退役"
        api_rows = [
            a for a in store.rows(API_TABLE)
            if a.get("指标编码") == code and a.get("status") == "已上线"
        ]
        for api in api_rows:
            api["status"] = "已下线"
            api["pending"] = False

        # 2) 落退役记录（含影响清单快照）
        rows = store.rows(RETIRE_TABLE)
        rid = next_id(rows)
        record = {
            "id": rid,
            "退役单号": f"RET-{rid:03d}",
            "status": "已退役",
            "退役状态": "已确认退役",
            "metric_id": metric_id,
            "指标定义id": metric_id,
            "指标编码": code,
            "指标名称": metric.get("指标名称", ""),
            "口径版本": ver,
            "退役口径": caliber_label(metric, ver),
            "replacement_id": (replacement or {}).get("id"),
            "替代口径版本": (replacement or {}).get("口径版本", ""),
            "替代口径": caliber_label(replacement) if replacement else "",
            "发起人": payload.get("operator") or payload.get("发起人") or "管理员",
            "确认时间": now_iso(),
            "reason": payload.get("reason") or payload.get("退役原因") or "口径治理：启用替代口径",
            "退役原因": payload.get("reason") or payload.get("退役原因") or "口径治理：启用替代口径",
            "impacts": impacts,
            "受影响窗口": impacts,
            "影响汇总": impact_pack["summary"],
            "revision": _STATE["revision"] + 1,
            "pending": False,
            "abnormal": False,
        }
        rows.append(record)

        # 3) 推进修订号：退役前发出的资格令牌修订号过期，旧页面无法绕过。
        # 保留令牌本身，这样能给出明确的「旧资格已失效」结论而不是笼统的不存在。
        _STATE["revision"] += 1

        return {
            "ok": True,
            "message": (
                f"口径 {code} {ver} 已确认退役，影响 {len(impacts)} 个窗口；"
                f"可前往窗口调度器按服务端资格处理待领取窗口"
                + (f"，联动下线 {len(api_rows)} 个查询接口" if api_rows else "")
            ),
            "retirement": record,
            "record": record,
            "entry": record,
            "id": rid,
            "retirement_id": rid,
            "impact": impact_pack,
            "impacts": impacts,
            "affected_windows": impacts,
            "impact_list": impacts,
            "影响清单": impacts,
            "goto": "/window_scheduler",
            "next_route": "/window_scheduler",
        }


def get_retirement(ref: Any) -> dict[str, Any] | None:
    rows = store.rows(RETIRE_TABLE)
    record: dict[str, Any] | None = None
    if str(ref).isdigit():
        record = store.find(RETIRE_TABLE, int(str(ref)))
    if record is None:
        record = next((r for r in rows if r.get("退役单号") == ref), None)
    if record is None:
        return None
    # 用窗口/批次/正式计算的最新状态回填「实际采用的口径」与下一步
    metric = find_metric(record.get("metric_id")) or find_metric(f"{record.get('指标编码')}@{record.get('口径版本')}")
    replacement = None
    if record.get("replacement_id"):
        replacement = store.find(CATALOG_TABLE, int(record["replacement_id"]))
    impacts = []
    for snap in record.get("impacts", []):
        window = find_window(snap.get("window_id")) or find_window(snap.get("窗口编码"))
        if window is not None and metric is not None:
            fresh = _classify_impact(window, metric, replacement)
            # 保留快照里的计划口径，实际口径用最新事实
            fresh["计划口径版本"] = snap.get("计划口径版本", fresh.get("计划口径版本"))
            fresh["planned_caliber"] = snap.get("planned_caliber", fresh.get("planned_caliber"))
            impacts.append(fresh)
        else:
            impacts.append(snap)
    hydrated = dict(record)
    hydrated["impacts"] = impacts
    hydrated["受影响窗口"] = impacts
    hydrated["windows"] = impacts
    return hydrated


def list_retirements() -> list[dict[str, Any]]:
    return [get_retirement(r["id"]) or r for r in store.rows(RETIRE_TABLE)]


# ============================== 领取 / 执行 / 人工 / 复算 ==============================

def claim_window(window_ref: Any, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """以服务端资格领取窗口；成功即产出唯一正式计算与「实际执行」批次。

    不信客户端回传的 caliber / status；若带了退役前签发的 qualification_id，
    服务端拒绝，杜绝旧页面绕过退役。
    """
    payload = payload or {}
    with _LOCK:
        window = find_window(window_ref or payload.get("window_id") or payload.get("id")
                             or payload.get("window") or payload.get("窗口编号"))
        if window is None:
            return {"ok": False, "message": "窗口不存在，无法领取", "eligible": False}

        qid = payload.get("qualification_id") or payload.get("qid") or payload.get("资格令牌")
        ok_q, q_msg = check_qualification(qid, window)
        if not ok_q:
            return {
                "ok": False,
                "eligible": False,
                "stale": True,
                "code": "QUALIFICATION_STALE",
                "message": q_msg,
                "reason": q_msg,
                "window": window,
            }

        # 重复发起：已有正式计算直接幂等返回，绝不产生第二份
        existing = official_compute(window)
        if existing is not None:
            batches = list_batches(window.get("id"))
            batch = next((b for b in reversed(batches) if b.get("处置方式") == "实际执行"),
                         batches[-1] if batches else None)
            window["领取状态"] = window.get("领取状态") or "已领取"
            return {
                "ok": True,
                "idempotent": True,
                "eligible": True,
                "already_done": True,
                "message": f"{window.get('窗口名称') or '该窗口'}已领取并完成，重复发起不会产出第二份正式计算",
                "window": window,
                "job": existing,
                "entry": window,
                "batch": batch,
                "dispatch_batch": batch,
                "batches": batches,
                "actual_caliber": existing.get("实际口径版本") or existing.get("口径版本"),
                "实际口径版本": existing.get("实际口径版本") or existing.get("口径版本"),
            }

        decision = issue_qualification(window)
        if not decision.get("eligible"):
            return {
                "ok": False,
                "eligible": False,
                "manual_required": True,
                "qualification": decision,
                "eligibility": decision,
                "message": "服务端未核发执行资格：" + decision.get("reason", "需转人工处理"),
                "reason": decision.get("reason"),
                "window": window,
            }

        actual_ver = str(decision.get("caliber", ""))
        requested_ver = str(decision.get("requested_caliber", ""))
        conclusion = str(decision.get("退役结论", ""))
        reason = str(decision.get("reason", ""))

        # 状态推进：已受理待领取 -> 已领取 -> 执行 -> 同步完成（本平台作业均为即时结算）
        window["领取状态"] = "已领取"
        window["status"] = "执行中"
        window["pending"] = True

        job = create_official_compute(
            window, actual_ver,
            requested_version=requested_ver,
            conclusion=conclusion, reason=reason,
        )
        batch = create_batch(
            window=window,
            batch_type="领取执行",
            disposition="实际执行",
            actual_version=actual_ver,
            requested_version=requested_ver,
            conclusion=conclusion,
            conclusion_code=str(decision.get("retirement_conclusion", "")),
            reason=reason,
            job_id=job.get("id"),
            status_text="已执行",
            idempotency_key=f"{window.get('指标编码')}|{window.get('窗口编码')}|claim-execute",
        )
        window["status"] = COMPLETED
        window["上次状态"] = COMPLETED
        window["执行状态"] = COMPLETED
        window["pending"] = False
        window["abnormal"] = False
        window["实际口径版本"] = actual_ver
        window["最近批次id"] = batch.get("id")

        return {
            "ok": True,
            "idempotent": False,
            "eligible": True,
            "message": f"{window.get('窗口名称')}领取成功，已按 {decision.get('对应口径')} 完成唯一正式计算",
            "window": window,
            "entry": window,
            "job": job,
            "compute": job,
            "batch": batch,
            "dispatch_batch": batch,
            "eligibility": decision,
            "qualification": decision,
            "actual_caliber": actual_ver,
            "实际口径版本": actual_ver,
        }


def execute_window(window_ref: Any, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """执行已领取窗口；未领取时退化为 claim（保持单一正式计算）。"""
    window = find_window(window_ref or (payload or {}).get("window_id"))
    if window is None:
        return {"ok": False, "message": "窗口不存在"}
    if official_compute(window) is not None:
        return claim_window(window, payload)
    if window.get("领取状态") != "已领取":
        return claim_window(window, payload)
    return claim_window(window, payload)


def transfer_manual(window_ref: Any, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """把窗口转人工处理：必须留下带口径与原因的调度批次。"""
    payload = payload or {}
    with _LOCK:
        window = find_window(window_ref or payload.get("window_id") or payload.get("id"))
        if window is None:
            return {"ok": False, "message": "窗口不存在，不能转人工"}
        decision = resolve_eligibility(window)
        requested_ver = str(decision.get("requested_caliber") or window.get("申请口径版本")
                            or window.get("口径版本") or "")
        # 人工批次记录「对应口径」：有替代则记下可改用的版本，否则保留被阻断的申请口径
        caliber_ver = str(decision.get("caliber") or requested_ver)
        reason = str(payload.get("reason") or payload.get("原因") or "").strip()
        if not reason:
            reason = str(decision.get("reason") or "管理员判断口径切换需人工核对，转人工处理")
        manual_reason = reason

        window["status"] = MANUAL
        window["领取状态"] = "待人工处理"
        window["执行状态"] = "已转人工"
        window["pending"] = True
        window["abnormal"] = True
        window["人工原因"] = manual_reason

        batch = create_batch(
            window=window,
            batch_type="转人工处理",
            disposition=MANUAL,
            actual_version=caliber_ver,
            requested_version=requested_ver,
            conclusion=str(decision.get("退役结论", "人工接管，口径待确认")),
            conclusion_code=str(decision.get("retirement_conclusion", "MANUAL")),
            reason=manual_reason,
            status_text=MANUAL,
            extra={"manual": True, "转人工": True},
        )
        window["最近批次id"] = batch.get("id")
        return {
            "ok": True,
            "message": f"{window.get('窗口名称')}已转人工处理，批次 {batch.get('批次号')} 已记录口径与原因",
            "window": window,
            "entry": window,
            "batch": batch,
            "batches": list_batches(window.get("id")),
        }


def replay_window(window_ref: Any, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """已跑完/已确认窗口按原口径回放复算；复算结果不标记为正式，不影响唯一正式计算。"""
    payload = payload or {}
    with _LOCK:
        window = find_window(window_ref or payload.get("window_id") or payload.get("id"))
        if window is None:
            return {"ok": False, "message": "窗口不存在，不能复算"}
        official = official_compute(window)
        if official is None and not _is_terminal_window(window):
            return {
                "ok": False,
                "eligible": False,
                "message": "只有曾跑完且已确认的窗口能按原口径复算；该窗口尚未完成",
                "window": window,
            }
        original_ver = str(
            (official or {}).get("实际口径版本")
            or (official or {}).get("口径版本")
            or window.get("原始口径版本")
            or window.get("申请口径版本")
            or window.get("口径版本")
            or ""
        )
        code = str(window.get("指标编码", ""))
        reason = str(payload.get("reason") or payload.get("原因")
                     or "历史窗口已完成并确认，按原口径回放复算")
        rows = store.rows(COMPUTE_TABLE)
        replay_job = {
            "id": next_id(rows),
            "作业名称": f"{window.get('窗口名称') or window.get('窗口编号')}原口径复算",
            "指标编码": code,
            "计算窗口": window.get("窗口名称") or window.get("窗口编号"),
            "窗口编号": window.get("窗口编号", ""),
            "窗口编码": window.get("窗口编码", ""),
            "窗口水位": now_iso(),
            "作业状态": "已完成",
            "status": "已完成",
            "pending": False,
            "abnormal": False,
            "口径版本": original_ver,
            "实际口径版本": original_ver,
            "申请口径版本": original_ver,
            "计算类型": "复算",
            "正式": False,
            "official": False,
            "replay": True,
            "原正式计算id": (official or {}).get("id"),
            "退役结论": CONCLUSION_REPLAY,
            "原因": reason,
            "幂等键": f"{code}|{window.get('窗口编码')}|replay|{next_id(rows)}",
            "结果值": (official or {}).get("结果值", "0.1180"),
        }
        rows.append(replay_job)
        batch = create_batch(
            window=window,
            batch_type="原口径复算",
            disposition="原口径复算",
            actual_version=original_ver,
            requested_version=original_ver,
            conclusion="历史已确认窗口按退役前原口径回放，复算结果与正式计算分开留存",
            conclusion_code=CONCLUSION_REPLAY,
            reason=reason,
            job_id=replay_job["id"],
            status_text="已复算",
        )
        return {
            "ok": True,
            "message": f"{window.get('窗口名称')}已按原口径 {code} {original_ver} 完成回放复算",
            "window": window,
            "job": replay_job,
            "compute": replay_job,
            "batch": batch,
            "actual_caliber": original_ver,
            "实际口径版本": original_ver,
            "official_job_id": (official or {}).get("id"),
        }


def trigger_next_window(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """受理并创建下一段调度窗口。退役后新窗口直接采用当前生效口径，
    并生成带退役结论/口径/原因的受理批次。"""
    payload = payload or {}
    with _LOCK:
        code = str(payload.get("metric_code") or payload.get("指标编码") or "RATE")
        current = effective_replacement(code, None)
        # effective_replacement 会排除空版本；这里取该指标最高生效版本
        effective_versions = [m for m in metric_versions(code) if m.get("status") == "已生效"]
        if not effective_versions:
            return {"ok": False, "message": f"指标 {code} 没有生效口径，不能受理新窗口；请先指定替代口径或转人工"}
        current = sorted(effective_versions, key=lambda m: _version_tuple(m.get("口径版本")), reverse=True)[0]
        current_ver = str(current.get("口径版本", ""))
        retired_exists = any(m.get("status") == "已废弃" for m in metric_versions(code))

        windows = metric_windows(code)
        seq = max((int(w.get("window_seq") if w.get("window_seq") is not None
                       else str(w.get("窗口编号", "0")).lstrip("0") or "0") for w in windows), default=-1) + 1
        # 允许调用方指定期望编号，避免并发/重试产生跳号
        if payload.get("window_no") or payload.get("窗口编号"):
            no = str(payload.get("window_no") or payload.get("窗口编号"))
            seq = int(no) if no.isdigit() else seq
        no = f"{seq:02d}"
        win_code = payload.get("window_code") or payload.get("窗口编码") or f"WIN-{no}"
        # 窗口编码全局唯一：若该编号已被别的指标占用，加上指标前缀，避免串窗口
        if not payload.get("window_code") and not payload.get("窗口编码"):
            clash = next((w for w in window_rows() if str(w.get("窗口编码")) == win_code
                          and str(w.get("指标编码")) != code), None)
            if clash is not None:
                win_code = f"WIN-{code}-{no}"
        win_name = f"{no}号窗口"

        # 同指标同编号窗口已存在：幂等返回，不重复受理
        existed = next((w for w in window_rows()
                        if str(w.get("指标编码")) == code
                        and (str(w.get("窗口编码")) == str(win_code)
                            or str(w.get("窗口编号")) == str(no))), None)
        if existed is not None:
            return {
                "ok": True,
                "idempotent": True,
                "message": f"{win_name}已受理，返回既有窗口",
                "window": existed,
                "entry": existed,
                "batch": (list_batches(existed.get("id")) or [None])[0],
            }

        rows = store.rows(WINDOW_TABLE)
        window = {
            "id": next_id(rows),
            "记录类型": "窗口",
            "status": ACCEPTED,
            "pending": True,
            "abnormal": False,
            "计划名称": f"{code}-{win_name}",
            "指标编码": code,
            "窗口粒度": payload.get("granularity") or payload.get("窗口粒度") or current.get("聚合窗口") or "日窗口",
            "下次窗口": now_iso(),
            "上次状态": ACCEPTED,
            "窗口编号": no,
            "窗口编码": win_code,
            "窗口名称": win_name,
            "window_seq": seq,
            "受理状态": ACCEPTED,
            "领取状态": PENDING_CLAIM,
            "执行状态": "未执行",
            "确认状态": "未确认",
            "confirmed": False,
            "申请口径版本": current_ver,
            "口径版本": current_ver,
            "原始口径版本": current_ver,
            "实际口径版本": current_ver,
            "退役后受理": retired_exists,
        }
        rows.append(window)

        if retired_exists:
            conclusion = CONCLUSION_NEW_AFTER_RETIRE
            conclusion_text = (
                f"口径 {code} 存在已退役版本；本窗口在退役确认后受理，"
                f"直接采用现行口径 {current_ver}，不会产生退役版本的计算结果"
            )
            reason = f"退役后新受理窗口必须使用当前生效口径 {current_ver}"
        else:
            conclusion = CONCLUSION_EFFECTIVE
            conclusion_text = f"口径 {code} {current_ver} 生效中，新窗口按该口径受理"
            reason = "按当前生效口径滚动调度"

        batch = create_batch(
            window=window,
            batch_type="调度下一窗口",
            disposition="窗口受理",
            actual_version=current_ver,
            requested_version=current_ver,
            conclusion=conclusion_text,
            conclusion_code=conclusion,
            reason=reason,
            status_text=ACCEPTED,
            idempotency_key=f"{code}|{win_code}|accept",
        )
        window["最近批次id"] = batch.get("id")
        return {
            "ok": True,
            "message": f"下一窗口 {win_name} 已受理，采用口径 {code} {current_ver}",
            "window": window,
            "entry": window,
            "batch": batch,
            "actual_caliber": current_ver,
            "实际口径版本": current_ver,
        }


def scheduler_board() -> dict[str, Any]:
    """窗口调度器看板：每个窗口附带服务端实时资格判定。"""
    windows = []
    for w in window_rows():
        item = dict(w)
        item["eligibility"] = resolve_eligibility(w)
        item["资格"] = item["eligibility"].get("资格") or item["eligibility"].get("下一步")
        item["batches"] = list_batches(w.get("id"))
        official = official_compute(w)
        item["official_job"] = official
        item["正式计算数"] = 1 if official else 0
        windows.append(item)
    batches = list_batches()
    return {
        "ok": True,
        "windows": windows,
        "items": windows,
        "total": len(windows),
        "batches": batches,
        "dispatch_batches": batches,
        "revision": _STATE["revision"],
    }

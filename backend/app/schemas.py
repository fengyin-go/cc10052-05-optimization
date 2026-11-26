"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    # 允许把退役影响清单、资格、批次等扩展结论直接放在动作响应顶层，
    # 前端与脚本都能直接读取；未声明字段也不会被过滤。
    model_config = ConfigDict(extra="allow")

    ok: bool
    message: str
    entry: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    # 兼容退役确认 / 资格领取等流程可能携带的额外字段（替代口径、资格令牌、
    # 客户端旧状态等）；服务端只把它们作为参考，权威结论一律重新计算。
    model_config = ConfigDict(extra="allow")

    action: str
    remark: str | None = None

    # 退役流程
    confirm: bool | None = None
    preview: bool | None = None
    replacement_id: int | str | None = None
    replacement: str | dict[str, Any] | None = None
    replacement_version: str | None = None
    operator: str | None = None
    reason: str | None = None

    # 窗口领取流程
    window_id: int | str | None = None
    window: int | str | dict[str, Any] | None = None
    qualification_id: str | None = None
    qid: str | None = None
    caliber: str | None = None
    口径版本: str | None = None
    client_status: str | None = None
    idempotency_key: str | None = None

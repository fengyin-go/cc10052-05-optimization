"""业务路由汇总：退役/领取流程路由先注册，通用资源路由兜底。"""
from __future__ import annotations

from app.routers import flow, resource

ROUTERS = [flow, resource]

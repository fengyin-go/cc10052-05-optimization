"""运行配置：端口、跨域、运行环境。"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    app_name: str = "实验指标分析与归因评估平台"
    env: str = "local"
    port: int = 8022
    allowed_origins: list[str] = field(
        default_factory=lambda: [
            "http://127.0.0.1:5202",
            "http://localhost:5202",
        ]
    )
    # 允许任意本地端口（vite/preview/临时静态服务）直连接口，便于本地 E2E。
    allowed_origin_regex: str = r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$"
    page_size_default: int = 20
    page_size_max: int = 200


settings = Settings()

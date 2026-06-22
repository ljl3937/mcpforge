"""结构化日志

使用 structlog 提供结构化日志输出，支持 JSON 和文本格式。
记录每次工具调用的详细信息，用于监控和调试。
"""

from __future__ import annotations

import logging
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

import structlog

from mcpforge.config import LoggingConfig


def setup_logging(config: LoggingConfig) -> None:
    """配置结构化日志

    Args:
        config: 日志配置
    """
    # 确定日志级别
    level_map = {
        "debug": logging.DEBUG,
        "info": logging.INFO,
        "warning": logging.WARNING,
        "error": logging.ERROR,
        "critical": logging.CRITICAL,
    }
    level = level_map.get(config.level, logging.INFO)

    # 确定输出目标
    if config.output == "stdout":
        output = sys.stdout
    else:
        output = open(config.output, "a", encoding="utf-8")

    # 配置 structlog
    if config.format == "json":
        # JSON 格式（生产环境）
        structlog.configure(
            processors=[
                structlog.contextvars.merge_contextvars,
                structlog.processors.add_log_level,
                structlog.processors.StackInfoRenderer(),
                structlog.dev.set_exc_info,
                structlog.processors.TimeStamper(fmt="iso"),
                structlog.processors.JSONRenderer(),
            ],
            wrapper_class=structlog.make_filtering_bound_logger(level),
            context_class=dict,
            logger_factory=structlog.PrintLoggerFactory(file=output),
            cache_logger_on_first_use=True,
        )
    else:
        # 文本格式（开发环境）
        structlog.configure(
            processors=[
                structlog.contextvars.merge_contextvars,
                structlog.processors.add_log_level,
                structlog.processors.StackInfoRenderer(),
                structlog.dev.set_exc_info,
                structlog.processors.TimeStamper(fmt="%H:%M:%S"),
                structlog.dev.ConsoleRenderer(),
            ],
            wrapper_class=structlog.make_filtering_bound_logger(level),
            context_class=dict,
            logger_factory=structlog.PrintLoggerFactory(file=output),
            cache_logger_on_first_use=True,
        )


class RequestLogger:
    """请求日志记录器

    记录每次工具调用的详细信息，用于监控和审计。
    """

    def __init__(self, output: Optional[str] = None):
        """初始化请求日志记录器

        Args:
            output: 输出目标，None 表示使用 structlog，否则写入文件
        """
        self.output = output
        self.logger = structlog.get_logger("mcpforge.requests")

    def log_request(
        self,
        method: str,
        tool: Optional[str] = None,
        server: Optional[str] = None,
        duration_ms: Optional[float] = None,
        status: str = "success",
        error: Optional[str] = None,
        client: Optional[str] = None,
        input_size: Optional[int] = None,
        output_size: Optional[int] = None,
    ) -> None:
        """记录一次请求

        Args:
            method: MCP 方法名（如 tools/call）
            tool: 工具名称（如果是工具调用）
            server: Server 名称
            duration_ms: 耗时（毫秒）
            status: 状态（success/error）
            error: 错误信息
            client: 客户端标识
            input_size: 输入大小（字节）
            output_size: 输出大小（字节）
        """
        log_data = {
            "timestamp": datetime.utcnow().isoformat() + "Z",
            "method": method,
            "status": status,
        }

        if tool:
            log_data["tool"] = tool
        if server:
            log_data["server"] = server
        if duration_ms is not None:
            log_data["duration_ms"] = round(duration_ms, 2)
        if error:
            log_data["error"] = error
        if client:
            log_data["client"] = client
        if input_size is not None:
            log_data["input_size"] = input_size
        if output_size is not None:
            log_data["output_size"] = output_size

        if status == "success":
            self.logger.info("request_completed", **log_data)
        else:
            self.logger.error("request_failed", **log_data)

    def get_stats(self) -> dict:
        """获取基础统计信息

        注意：这是一个简化实现，实际应该从数据库或日志文件中统计。
        """
        return {
            "note": "Stats not implemented in MVP. Use log aggregation tools.",
        }

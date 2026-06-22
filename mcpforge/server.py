"""FastAPI 网关核心

MCPForge 的核心服务，提供：
- 统一 /mcp 端点（Streamable HTTP）
- 工具聚合和路由
- 请求处理和响应
- 与 Registry 集成
"""

from __future__ import annotations

import json
import time
from contextlib import asynccontextmanager
from typing import Any, Dict, Optional

import structlog
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from mcpforge.config import MCPForgeConfig, load_config, find_config_file
from mcpforge.logger import RequestLogger, setup_logging
from mcpforge.protocol import (
    JsonRpcError,
    JsonRpcRequest,
    JsonRpcResponse,
    MCPMethod,
    create_initialize_result,
    create_text_content,
    create_tools_list_result,
    INTERNAL_ERROR,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
)
from mcpforge.registry import Registry
from mcpforge.auth import APIKeyMiddleware
from mcpforge.access_control import AccessControl, create_access_control_from_config
from mcpforge.rate_limiter import RateLimiter, RateLimitMiddleware, create_rate_limiter_from_config
from mcpforge.tool_filter import ToolFilter, create_tool_filter_from_config

logger = structlog.get_logger()


class MCPForgeGateway:
    """MCPForge 网关核心

    管理 FastAPI 应用、Registry 和请求处理。
    """

    def __init__(self, config: MCPForgeConfig):
        self.config = config
        self.registry = Registry()
        self.request_logger = RequestLogger()
        self.app: Optional[FastAPI] = None
        
        # 治理层组件
        self.access_control: Optional[AccessControl] = None
        self.rate_limiter: Optional[RateLimiter] = None
        self.tool_filter: Optional[ToolFilter] = None
        
        # 从配置初始化治理层
        if config.auth:
            self.access_control = create_access_control_from_config(config.auth.model_dump())
            self.tool_filter = create_tool_filter_from_config(config.auth.model_dump())
        
        if config.rate_limit:
            self.rate_limiter = create_rate_limiter_from_config(config.rate_limit.model_dump())

    def create_app(self) -> FastAPI:
        """创建 FastAPI 应用"""

        @asynccontextmanager
        async def lifespan(app: FastAPI):
            """应用生命周期管理"""
            logger.info("mcpforge_starting", host=self.config.gateway.host, port=self.config.gateway.port)

            # 加载并启动所有 Server
            await self.registry.load_from_config(self.config)

            # 启动健康检查
            await self.registry.start_health_check(interval=30)

            logger.info(
                "mcpforge_started",
                servers=self.registry.list_servers(),
                tools_count=len(self.registry.get_all_tools()),
            )

            yield

            # 关闭所有 Server
            logger.info("mcpforge_shutting_down")
            await self.registry.shutdown()
            logger.info("mcpforge_stopped")

        app = FastAPI(
            title="MCPForge Gateway",
            description="轻量级 MCP 协议网关",
            version="0.1.0",
            lifespan=lifespan,
        )

        # 注册中间件（注意：中间件执行顺序是后注册的先执行）
        # 1. 限流中间件（在认证之后执行）
        if self.rate_limiter:
            app.add_middleware(RateLimitMiddleware, rate_limiter=self.rate_limiter)
        
        # 2. 认证中间件（最先执行）
        if self.config.auth and self.config.auth.api_keys:
            api_keys = {key_config.key for key_config in self.config.auth.api_keys}
            app.add_middleware(APIKeyMiddleware, api_keys=api_keys)

        # 注册路由
        self._register_routes(app)

        self.app = app
        return app

    def _register_routes(self, app: FastAPI) -> None:
        """注册路由"""

        @app.get("/")
        async def root():
            """根路径"""
            return {
                "name": "MCPForge Gateway",
                "version": "0.1.0",
                "status": "running",
                "servers": self.registry.list_servers(),
                "tools_count": len(self.registry.get_all_tools()),
            }

        @app.get("/health")
        async def health():
            """健康检查"""
            health_status = await self.registry.health_check()
            all_healthy = all(health_status.values()) if health_status else True
            return {
                "status": "healthy" if all_healthy else "degraded",
                "servers": health_status,
            }

        @app.post("/mcp")
        async def mcp_endpoint(request: Request):
            """MCP 协议端点（Streamable HTTP）

            处理所有 MCP JSON-RPC 请求：
            - initialize: 初始化连接
            - tools/list: 获取工具列表
            - tools/call: 调用工具
            - 其他方法：透传到对应 Server
            """
            start_time = time.time()

            try:
                # 解析请求体
                body = await request.body()
                try:
                    data = json.loads(body.decode("utf-8"))
                except json.JSONDecodeError as e:
                    return self._error_response(None, PARSE_ERROR, f"JSON parse error: {e}")

                # 处理批量请求
                if isinstance(data, list):
                    if len(data) == 0:
                        return self._error_response(None, INVALID_REQUEST, "Empty batch request")
                    # MVP 只处理第一个请求
                    data = data[0]

                # 解析 JSON-RPC 请求
                try:
                    rpc_request = JsonRpcRequest.from_dict(data)
                except JsonRpcError as e:
                    return self._error_response(data.get("id"), e.code, e.message)

                # 获取客户端信息
                client = request.headers.get("user-agent", "unknown")

                # 获取 API Key
                api_key = getattr(request.state, "api_key", None)

                # 路由请求
                response = await self._handle_request(rpc_request, client, api_key)

                # 记录请求日志
                duration_ms = (time.time() - start_time) * 1000
                self._log_request(rpc_request, response, duration_ms, client)

                # 返回响应
                if rpc_request.is_notification:
                    return Response(status_code=204)  # 通知不需要响应体

                return JSONResponse(content=response.to_dict())

            except Exception as e:
                logger.error("unhandled_exception", error=str(e), exc_info=True)
                return self._error_response(None, INTERNAL_ERROR, f"Internal error: {e}")

        @app.get("/tools")
        async def list_tools():
            """列出所有可用工具（REST API）"""
            tools = self.registry.get_all_tools()
            return {
                "tools": [tool.to_dict() for tool in tools],
                "count": len(tools),
            }

        @app.get("/servers")
        async def list_servers():
            """列出所有 Server（REST API）"""
            servers = self.registry.list_servers()
            health = await self.registry.health_check()
            return {
                "servers": [
                    {"name": name, "healthy": health.get(name, False)}
                    for name in servers
                ],
                "count": len(servers),
            }

    async def _handle_request(self, request: JsonRpcRequest, client: str, api_key: Optional[str] = None) -> JsonRpcResponse:
        """处理 JSON-RPC 请求"""
        method = request.method

        try:
            # 生命周期方法
            if method == MCPMethod.INITIALIZE.value:
                return JsonRpcResponse.success(
                    id=request.id,
                    result=create_initialize_result(),
                )

            elif method == MCPMethod.INITIALIZED.value:
                # 通知，不需要响应
                return JsonRpcResponse(id=None, result={})

            elif method == MCPMethod.SHUTDOWN.value:
                # 关闭连接
                return JsonRpcResponse.success(id=request.id, result={})

            # 工具方法
            elif method == MCPMethod.TOOLS_LIST.value:
                tools = self.registry.get_all_tools()
                
                # 应用工具过滤
                if self.tool_filter and api_key:
                    tools = [t for t in tools if self.tool_filter.is_tool_allowed(api_key, t.name)]
                
                return JsonRpcResponse.success(
                    id=request.id,
                    result=create_tools_list_result(tools),
                )

            elif method == MCPMethod.TOOLS_CALL.value:
                # 提取工具名称和参数
                params = request.params or {}
                tool_name = params.get("name")
                arguments = params.get("arguments", {})

                if not tool_name:
                    return JsonRpcResponse.make_error(
                        id=request.id,
                        code=INVALID_REQUEST,
                        message="Missing tool name",
                    )

                # 检查工具权限
                if self.tool_filter and api_key:
                    if not self.tool_filter.is_tool_allowed(api_key, tool_name):
                        return JsonRpcResponse.make_error(
                            id=request.id,
                            code=INVALID_REQUEST,
                            message=f"Tool not allowed: {tool_name}",
                        )

                # 调用工具
                try:
                    result = await self.registry.call_tool(tool_name, arguments)
                    return JsonRpcResponse.success(id=request.id, result=result)
                except JsonRpcError as e:
                    return JsonRpcResponse.make_error(id=request.id, code=e.code, message=e.message)

            # 资源方法（MVP 简单实现）
            elif method == MCPMethod.RESOURCES_LIST.value:
                return JsonRpcResponse.success(id=request.id, result={"resources": []})

            elif method == MCPMethod.PROMPTS_LIST.value:
                return JsonRpcResponse.success(id=request.id, result={"prompts": []})

            # 未知方法
            else:
                return JsonRpcResponse.make_error(
                    id=request.id,
                    code=METHOD_NOT_FOUND,
                    message=f"Method not found: {method}",
                )

        except Exception as e:
            logger.error("request_handler_error", method=method, error=str(e))
            return JsonRpcResponse.make_error(
                id=request.id,
                code=INTERNAL_ERROR,
                message=f"Handler error: {e}",
            )

    def _error_response(self, id: Optional[str | int], code: int, message: str) -> JSONResponse:
        """创建错误响应"""
        response = JsonRpcResponse.make_error(id=id, code=code, message=message)
        return JSONResponse(content=response.to_dict())

    def _log_request(
        self,
        request: JsonRpcRequest,
        response: JsonRpcResponse,
        duration_ms: float,
        client: str,
    ) -> None:
        """记录请求日志"""
        method = request.method
        tool = None
        server = None

        # 提取工具和 Server 信息
        if method == MCPMethod.TOOLS_CALL and request.params:
            tool = request.params.get("name")
            if tool:
                server = self.registry.find_tool_server(tool)

        status = "error" if response.error else "success"
        error = response.error.get("message") if response.error else None

        self.request_logger.log_request(
            method=method,
            tool=tool,
            server=server,
            duration_ms=duration_ms,
            status=status,
            error=error,
            client=client,
        )


def create_gateway(config: MCPForgeConfig) -> MCPForgeGateway:
    """创建网关实例"""
    gateway = MCPForgeGateway(config)
    gateway.create_app()
    return gateway


def run_server(config: MCPForgeConfig) -> None:
    """启动服务器"""
    import uvicorn

    # 配置日志
    setup_logging(config.logging)

    # 创建网关
    gateway = create_gateway(config)

    # 启动 uvicorn
    uvicorn.run(
        gateway.app,
        host=config.gateway.host,
        port=config.gateway.port,
        log_level="info",
    )

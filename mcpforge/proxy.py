"""Server 代理层

管理 MCP Server 的生命周期和通信：
- StdioProxy：stdio 类型 Server 的子进程管理
- HttpProxy：HTTP 类型 Server 的代理转发
- 统一的代理接口，支持健康检查和工具调用
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import structlog

from mcpforge.config import HttpServerConfig, StdioServerConfig
from mcpforge.protocol import (
    JsonRpcError,
    JsonRpcRequest,
    JsonRpcResponse,
    StdioTransport,
    ToolDefinition,
    INTERNAL_ERROR,
    METHOD_NOT_FOUND,
)

logger = structlog.get_logger()


# ─── 代理基类 ─────────────────────────────────────────────────────────────────

class ServerProxy(ABC):
    """Server 代理基类"""

    def __init__(self, name: str):
        self.name = name
        self._tools: List[ToolDefinition] = []
        self._initialized = False

    @abstractmethod
    async def start(self) -> None:
        """启动 Server"""
        pass

    @abstractmethod
    async def stop(self) -> None:
        """停止 Server"""
        pass

    @abstractmethod
    async def is_healthy(self) -> bool:
        """健康检查"""
        pass

    @abstractmethod
    async def send_request(self, request: JsonRpcRequest) -> JsonRpcResponse:
        """发送请求并接收响应"""
        pass

    async def initialize(self) -> None:
        """初始化 Server（调用 initialize 方法）"""
        if self._initialized:
            return

        init_req = JsonRpcRequest(
            method="initialize",
            params={
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "MCPForge", "version": "0.1.0"},
            },
            id=1,
        )
        resp = await self.send_request(init_req)
        if resp.error:
            raise JsonRpcError(
                resp.error.get("code", INTERNAL_ERROR),
                f"Initialize failed: {resp.error.get('message')}",
            )

        # 发送 initialized 通知
        initialized_notify = JsonRpcRequest(method="initialized")
        await self.send_request(initialized_notify)

        self._initialized = True
        logger.info("server_initialized", server=self.name)

    async def list_tools(self) -> List[ToolDefinition]:
        """获取工具列表"""
        req = JsonRpcRequest(method="tools/list", id=2)
        resp = await self.send_request(req)
        if resp.error:
            raise JsonRpcError(
                resp.error.get("code", INTERNAL_ERROR),
                f"tools/list failed: {resp.error.get('message')}",
            )

        tools_data = resp.result.get("tools", [])
        self._tools = [
            ToolDefinition(
                name=t["name"],
                description=t.get("description", ""),
                inputSchema=t.get("inputSchema", {}),
                server_name=self.name,
            )
            for t in tools_data
        ]
        return self._tools

    async def call_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """调用工具"""
        req = JsonRpcRequest(
            method="tools/call",
            params={"name": tool_name, "arguments": arguments},
            id=3,
        )
        resp = await self.send_request(req)
        if resp.error:
            raise JsonRpcError(
                resp.error.get("code", INTERNAL_ERROR),
                f"tools/call failed: {resp.error.get('message')}",
            )
        return resp.result

    def get_tools(self) -> List[ToolDefinition]:
        """获取已缓存的工具列表"""
        return self._tools


# ─── stdio 代理 ───────────────────────────────────────────────────────────────

class StdioProxy(ServerProxy):
    """stdio 类型 Server 代理

    管理子进程的生命周期，通过 stdin/stdout 进行 JSON-RPC 通信。
    """

    def __init__(self, name: str, config: StdioServerConfig):
        super().__init__(name)
        self.config = config
        self._process: Optional[asyncio.subprocess.Process] = None
        self._request_id = 10  # 从 10 开始，避免与初始化冲突

    async def start(self) -> None:
        """启动子进程"""
        if self._process is not None:
            logger.warning("server_already_started", server=self.name)
            return

        logger.info(
            "starting_stdio_server",
            server=self.name,
            command=self.config.command,
            args=self.config.args,
        )

        # 准备环境变量
        env = os.environ.copy()
        env.update(self.config.env)

        try:
            self._process = await asyncio.create_subprocess_exec(
                self.config.command,
                *self.config.args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                cwd=self.config.cwd,
            )
            logger.info(
                "stdio_server_started",
                server=self.name,
                pid=self._process.pid,
            )
        except Exception as e:
            logger.error(
                "stdio_server_start_failed",
                server=self.name,
                error=str(e),
            )
            raise

    async def stop(self) -> None:
        """停止子进程"""
        if self._process is None:
            return

        logger.info("stopping_stdio_server", server=self.name)

        # 发送 shutdown 请求
        try:
            shutdown_req = JsonRpcRequest(method="shutdown", id=999)
            await self.send_request(shutdown_req)
        except Exception as e:
            logger.warning("shutdown_request_failed", server=self.name, error=str(e))

        # 终止进程
        try:
            self._process.terminate()
            await asyncio.wait_for(self._process.wait(), timeout=5.0)
        except asyncio.TimeoutError:
            logger.warning("server_terminate_timeout", server=self.name)
            self._process.kill()
            await self._process.wait()
        finally:
            self._process = None
            self._initialized = False
            logger.info("stdio_server_stopped", server=self.name)

    async def is_healthy(self) -> bool:
        """检查进程是否存活"""
        if self._process is None:
            return False
        return self._process.returncode is None

    async def send_request(self, request: JsonRpcRequest) -> JsonRpcResponse:
        """发送请求并接收响应"""
        if self._process is None:
            raise JsonRpcError(INTERNAL_ERROR, f"Server {self.name} not started")

        # 分配 ID（如果是请求而不是通知）
        if not request.is_notification:
            request.id = self._request_id
            self._request_id += 1

        # 编码并发送
        encoded = StdioTransport.encode_message(request.to_dict())
        self._process.stdin.write(encoded)
        await self._process.stdin.drain()

        # 通知不需要响应
        if request.is_notification:
            return JsonRpcResponse(id=None, result={})

        # 读取响应
        try:
            response_data = await asyncio.wait_for(
                StdioTransport.read_message(self._process.stdout),
                timeout=self.config.timeout,
            )
        except asyncio.TimeoutError:
            raise JsonRpcError(INTERNAL_ERROR, f"Request timeout after {self.config.timeout}s")

        if response_data is None:
            raise JsonRpcError(INTERNAL_ERROR, "Server closed connection")

        # 解析响应
        if "error" in response_data:
            return JsonRpcResponse(
                id=response_data.get("id"),
                error=response_data["error"],
            )
        else:
            return JsonRpcResponse(
                id=response_data.get("id"),
                result=response_data.get("result", {}),
            )


# ─── HTTP 代理 ─────────────────────────────────────────────────────────────────

class HttpProxy(ServerProxy):
    """HTTP 类型 Server 代理

    使用 httpx 转发请求到远程 MCP Server。
    """

    def __init__(self, name: str, config: HttpServerConfig):
        super().__init__(name)
        self.config = config
        self._client: Optional[httpx.AsyncClient] = None

    async def start(self) -> None:
        """创建 HTTP 客户端"""
        if self._client is not None:
            logger.warning("http_client_already_created", server=self.name)
            return

        logger.info("creating_http_client", server=self.name, url=self.config.url)

        self._client = httpx.AsyncClient(
            base_url=self.config.url,
            headers=self.config.headers,
            timeout=self.config.timeout,
        )

    async def stop(self) -> None:
        """关闭 HTTP 客户端"""
        if self._client is not None:
            await self._client.aclose()
            self._client = None
            self._initialized = False
            logger.info("http_client_closed", server=self.name)

    async def is_healthy(self) -> bool:
        """检查 HTTP 端点是否可达"""
        if self._client is None:
            return False

        try:
            # 发送一个简单的请求测试连通性
            req = JsonRpcRequest(method="ping", id=999)
            resp = await self.send_request(req)
            return resp.error is None or resp.error.get("code") == METHOD_NOT_FOUND
        except Exception as e:
            logger.warning("health_check_failed", server=self.name, error=str(e))
            return False

    async def send_request(self, request: JsonRpcRequest) -> JsonRpcResponse:
        """发送 HTTP 请求"""
        if self._client is None:
            raise JsonRpcError(INTERNAL_ERROR, f"HTTP client for {self.name} not created")

        try:
            response = await self._client.post(
                "/mcp",
                json=request.to_dict(),
                headers={"Content-Type": "application/json"},
            )
            response.raise_for_status()
            data = response.json()

            if "error" in data:
                return JsonRpcResponse(id=data.get("id"), error=data["error"])
            else:
                return JsonRpcResponse(id=data.get("id"), result=data.get("result", {}))

        except httpx.TimeoutException:
            raise JsonRpcError(INTERNAL_ERROR, f"HTTP request timeout after {self.config.timeout}s")
        except httpx.HTTPStatusError as e:
            raise JsonRpcError(INTERNAL_ERROR, f"HTTP error: {e.response.status_code}")
        except Exception as e:
            raise JsonRpcError(INTERNAL_ERROR, f"HTTP request failed: {e}")


# ─── 代理工厂 ─────────────────────────────────────────────────────────────────

def create_proxy(name: str, config) -> ServerProxy:
    """根据配置创建对应的代理实例"""
    if isinstance(config, StdioServerConfig):
        return StdioProxy(name, config)
    elif isinstance(config, HttpServerConfig):
        return HttpProxy(name, config)
    else:
        raise ValueError(f"Unknown server config type: {type(config)}")

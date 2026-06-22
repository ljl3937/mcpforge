"""Registry - Server 注册/发现/健康检查

管理所有 MCP Server 的生命周期：
- 从配置加载并启动 Server
- 提供 Server 发现和查询
- 定期健康检查
- 工具聚合和路由
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

import structlog

from mcpforge.config import MCPForgeConfig, ServerConfig
from mcpforge.protocol import JsonRpcError, JsonRpcRequest, ToolDefinition, INTERNAL_ERROR
from mcpforge.proxy import ServerProxy, create_proxy

logger = structlog.get_logger()


class Registry:
    """Server 注册中心

    管理所有 MCP Server 代理的生命周期，提供统一的工具发现和调用接口。
    """

    def __init__(self):
        self._proxies: Dict[str, ServerProxy] = {}
        self._health_check_task: Optional[asyncio.Task] = None
        self._tools_cache: Dict[str, ToolDefinition] = {}  # tool_name -> ToolDefinition

    async def load_from_config(self, config: MCPForgeConfig) -> None:
        """从配置加载所有 Server"""
        enabled_servers = config.get_enabled_servers()
        logger.info("loading_servers", count=len(enabled_servers))

        for name, server_config in enabled_servers.items():
            try:
                await self.add_server(name, server_config)
            except Exception as e:
                logger.error("failed_to_add_server", server=name, error=str(e))

    async def add_server(self, name: str, config: ServerConfig) -> None:
        """添加并启动 Server"""
        if name in self._proxies:
            logger.warning("server_already_exists", server=name)
            await self.remove_server(name)

        logger.info("adding_server", server=name, transport=config.transport)

        # 创建代理
        proxy = create_proxy(name, config)
        self._proxies[name] = proxy

        # 启动 Server
        await proxy.start()

        # 初始化
        try:
            await proxy.initialize()
            # 获取工具列表
            tools = await proxy.list_tools()
            # 更新工具缓存
            for tool in tools:
                self._tools_cache[tool.name] = tool
            logger.info("server_ready", server=name, tools_count=len(tools))
        except Exception as e:
            logger.error("server_init_failed", server=name, error=str(e))
            # 启动失败，移除
            await self.remove_server(name)
            raise

    async def remove_server(self, name: str) -> None:
        """移除并停止 Server"""
        if name not in self._proxies:
            logger.warning("server_not_found", server=name)
            return

        logger.info("removing_server", server=name)

        proxy = self._proxies[name]

        # 从工具缓存中移除该 Server 的工具
        tools_to_remove = [
            tool_name for tool_name, tool_def in self._tools_cache.items()
            if tool_def.server_name == name
        ]
        for tool_name in tools_to_remove:
            del self._tools_cache[tool_name]

        # 停止并移除代理
        await proxy.stop()
        del self._proxies[name]

        logger.info("server_removed", server=name, tools_removed=len(tools_to_remove))

    def get_server(self, name: str) -> Optional[ServerProxy]:
        """获取 Server 代理"""
        return self._proxies.get(name)

    def list_servers(self) -> List[str]:
        """列出所有 Server 名称"""
        return list(self._proxies.keys())

    def get_all_tools(self) -> List[ToolDefinition]:
        """获取所有可用工具"""
        return list(self._tools_cache.values())

    def get_tool(self, tool_name: str) -> Optional[ToolDefinition]:
        """获取工具定义"""
        return self._tools_cache.get(tool_name)

    def find_tool_server(self, tool_name: str) -> Optional[str]:
        """查找工具所属的 Server"""
        tool_def = self._tools_cache.get(tool_name)
        if tool_def:
            return tool_def.server_name
        return None

    async def call_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """调用工具

        自动路由到对应的 Server。
        """
        server_name = self.find_tool_server(tool_name)
        if not server_name:
            raise JsonRpcError(INTERNAL_ERROR, f"Tool not found: {tool_name}")

        proxy = self._proxies.get(server_name)
        if not proxy:
            raise JsonRpcError(INTERNAL_ERROR, f"Server not available: {server_name}")

        return await proxy.call_tool(tool_name, arguments)

    async def health_check(self) -> Dict[str, bool]:
        """检查所有 Server 的健康状态"""
        results = {}
        for name, proxy in self._proxies.items():
            try:
                is_healthy = await proxy.is_healthy()
                results[name] = is_healthy
                if not is_healthy:
                    logger.warning("server_unhealthy", server=name)
            except Exception as e:
                logger.error("health_check_error", server=name, error=str(e))
                results[name] = False
        return results

    async def refresh_tools(self) -> None:
        """刷新所有 Server 的工具列表"""
        logger.info("refreshing_tools")
        self._tools_cache.clear()

        for name, proxy in self._proxies.items():
            try:
                tools = await proxy.list_tools()
                for tool in tools:
                    self._tools_cache[tool.name] = tool
                logger.info("tools_refreshed", server=name, count=len(tools))
            except Exception as e:
                logger.error("tools_refresh_failed", server=name, error=str(e))

    async def start_health_check(self, interval: int = 30) -> None:
        """启动定期健康检查"""
        if self._health_check_task is not None:
            logger.warning("health_check_already_running")
            return

        async def _health_check_loop():
            while True:
                await asyncio.sleep(interval)
                await self.health_check()

        self._health_check_task = asyncio.create_task(_health_check_loop())
        logger.info("health_check_started", interval=interval)

    async def stop_health_check(self) -> None:
        """停止健康检查"""
        if self._health_check_task is not None:
            self._health_check_task.cancel()
            try:
                await self._health_check_task
            except asyncio.CancelledError:
                pass
            self._health_check_task = None
            logger.info("health_check_stopped")

    async def shutdown(self) -> None:
        """关闭所有 Server"""
        logger.info("shutting_down_registry", servers_count=len(self._proxies))

        await self.stop_health_check()

        # 并行停止所有 Server
        stop_tasks = [proxy.stop() for proxy in self._proxies.values()]
        await asyncio.gather(*stop_tasks, return_exceptions=True)

        self._proxies.clear()
        self._tools_cache.clear()

        logger.info("registry_shutdown_complete")

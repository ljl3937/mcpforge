"""
工具过滤模块

工具级权限控制：
- 白名单/黑名单过滤
- 按 API Key 配置不同权限
- 危险工具拦截 + 日志告警
"""

from typing import Dict, List, Optional, Set
from fastapi import Request
from fastapi.responses import JSONResponse
import structlog

logger = structlog.get_logger()


class ToolFilter:
    """工具过滤器"""
    
    def __init__(
        self,
        api_key_tool_permissions: Optional[Dict[str, Dict[str, List[str]]]] = None
    ):
        """
        初始化工具过滤器
        
        Args:
            api_key_tool_permissions: API Key 的工具权限配置
                格式: {
                    "api_key": {
                        "allowed": ["tool1", "tool2"],  # 白名单
                        "denied": ["tool3"]  # 黑名单
                    }
                }
        """
        self.api_key_tool_permissions = api_key_tool_permissions or {}
    
    def is_tool_allowed(self, api_key: Optional[str], tool_name: str) -> bool:
        """
        检查工具是否允许访问
        
        Args:
            api_key: API Key
            tool_name: 工具名称
        
        Returns:
            是否允许访问
        """
        # 如果没有配置权限，默认允许所有
        if not self.api_key_tool_permissions:
            return True
        
        # 如果没有该 API Key 的配置，默认允许
        if api_key not in self.api_key_tool_permissions:
            return True
        
        permissions = self.api_key_tool_permissions[api_key]
        
        # 检查黑名单（优先）
        denied = permissions.get("denied", [])
        if tool_name in denied:
            logger.warning(
                "tool_denied",
                api_key=api_key[:8] + "..." if api_key else "anonymous",
                tool=tool_name
            )
            return False
        
        # 检查白名单
        allowed = permissions.get("allowed", [])
        if allowed:  # 如果配置了白名单
            if tool_name not in allowed:
                logger.warning(
                    "tool_not_in_whitelist",
                    api_key=api_key[:8] + "..." if api_key else "anonymous",
                    tool=tool_name
                )
                return False
        
        return True
    
    def filter_tools_list(
        self,
        api_key: Optional[str],
        tools: List[Dict]
    ) -> List[Dict]:
        """
        过滤工具列表（用于 tools/list）
        
        Args:
            api_key: API Key
            tools: 原始工具列表
        
        Returns:
            过滤后的工具列表
        """
        if not self.api_key_tool_permissions:
            return tools
        
        return [
            tool for tool in tools
            if self.is_tool_allowed(api_key, tool.get("name", ""))
        ]
    
    def check_tool_call(
        self,
        request: Request,
        tool_name: str,
        tool_filter: "ToolFilter"
    ) -> Optional[JSONResponse]:
        """
        检查工具调用权限
        
        Args:
            request: FastAPI 请求
            tool_name: 工具名称
            tool_filter: 工具过滤器
        
        Returns:
            如果有权限问题返回 JSONResponse，否则返回 None
        """
        api_key = getattr(request.state, "api_key", None)
        
        if not self.is_tool_allowed(api_key, tool_name):
            return JSONResponse(
                status_code=403,
                content={
                    "jsonrpc": "2.0",
                    "error": {
                        "code": -32000,
                        "message": f"Tool not allowed: {tool_name}"
                    },
                    "id": None
                }
            )
        
        return None


def create_tool_filter_from_config(auth_config: Optional[Dict]) -> Optional[ToolFilter]:
    """
    从配置创建工具过滤器
    
    Args:
        auth_config: 认证配置
    
    Returns:
        ToolFilter 实例或 None
    """
    if not auth_config or "api_keys" not in auth_config:
        return None
    
    api_key_tool_permissions = {}
    for key_config in auth_config["api_keys"]:
        api_key = key_config.get("key")
        tools_config = key_config.get("tools", {})
        if api_key and tools_config:
            api_key_tool_permissions[api_key] = tools_config
    
    if not api_key_tool_permissions:
        return None
    
    return ToolFilter(api_key_tool_permissions)

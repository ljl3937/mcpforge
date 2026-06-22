"""
Server 访问控制

基于 API Key 的 Server 访问控制：
- allowed_servers 白名单，支持通配符 *
- 未授权的 Server 调用返回 403
"""

from typing import Dict, List, Optional, Set
from fastapi import Request
from fastapi.responses import JSONResponse
import structlog

logger = structlog.get_logger()


class AccessControl:
    """Server 访问控制器"""
    
    def __init__(self, api_key_permissions: Dict[str, List[str]]):
        """
        初始化访问控制器
        
        Args:
            api_key_permissions: API Key 到允许访问的 Server 列表的映射
                                例如: {"key1": ["server1", "server2"], "key2": ["*"]}
        """
        self.api_key_permissions = api_key_permissions
    
    def is_server_allowed(self, api_key: str, server_name: str) -> bool:
        """
        检查 API Key 是否有权限访问指定 Server
        
        Args:
            api_key: API Key
            server_name: Server 名称
        
        Returns:
            是否有权限
        """
        # 如果没有配置权限，默认允许所有
        if not self.api_key_permissions:
            return True
        
        # 获取该 API Key 的权限列表
        allowed_servers = self.api_key_permissions.get(api_key, [])
        
        # 如果没有配置，默认拒绝
        if not allowed_servers:
            return False
        
        # 检查是否允许所有
        if "*" in allowed_servers:
            return True
        
        # 检查是否在白名单中
        return server_name in allowed_servers
    
    def get_allowed_servers(self, api_key: str, all_servers: List[str]) -> List[str]:
        """
        获取 API Key 允许访问的 Server 列表
        
        Args:
            api_key: API Key
            all_servers: 所有可用的 Server 列表
        
        Returns:
            允许访问的 Server 列表
        """
        # 如果没有配置权限，返回所有
        if not self.api_key_permissions:
            return all_servers
        
        allowed_servers = self.api_key_permissions.get(api_key, [])
        
        # 如果允许所有
        if "*" in allowed_servers:
            return all_servers
        
        # 返回交集
        return [s for s in all_servers if s in allowed_servers]
    
    def filter_tools_by_server(self, api_key: str, tools: List[Dict]) -> List[Dict]:
        """
        根据 Server 访问控制过滤工具列表
        
        Args:
            api_key: API Key
            tools: 工具列表，每个工具包含 server_name 字段
        
        Returns:
            过滤后的工具列表
        """
        # 如果没有配置权限，返回所有
        if not self.api_key_permissions:
            return tools
        
        allowed_servers = self.api_key_permissions.get(api_key, [])
        
        # 如果允许所有
        if "*" in allowed_servers:
            return tools
        
        # 过滤工具
        return [
            tool for tool in tools
            if tool.get("server_name") in allowed_servers
        ]


def create_access_control_from_config(auth_config: Optional[Dict]) -> Optional[AccessControl]:
    """
    从配置创建访问控制器
    
    Args:
        auth_config: 认证配置
    
    Returns:
        AccessControl 实例或 None
    """
    if not auth_config or "api_keys" not in auth_config:
        return None
    
    api_key_permissions = {}
    for key_config in auth_config["api_keys"]:
        api_key = key_config.get("key")
        allowed_servers = key_config.get("allowed_servers", ["*"])
        if api_key:
            api_key_permissions[api_key] = allowed_servers
    
    return AccessControl(api_key_permissions)


def check_server_access(
    request: Request,
    server_name: str,
    access_control: Optional[AccessControl]
) -> Optional[JSONResponse]:
    """
    检查 Server 访问权限
    
    Args:
        request: FastAPI 请求
        server_name: Server 名称
        access_control: 访问控制器
    
    Returns:
        如果有权限问题返回 JSONResponse，否则返回 None
    """
    if not access_control:
        return None
    
    api_key = getattr(request.state, "api_key", None)
    if not api_key:
        return None
    
    if not access_control.is_server_allowed(api_key, server_name):
        logger.warning(
            "access_denied",
            api_key=api_key[:8] + "...",
            server=server_name
        )
        return JSONResponse(
            status_code=403,
            content={
                "jsonrpc": "2.0",
                "error": {
                    "code": -32000,
                    "message": f"Access denied to server: {server_name}"
                },
                "id": None
            }
        )
    
    return None

"""
API Key 认证中间件

支持两种认证方式：
1. Authorization: Bearer <api_key>
2. X-API-Key: <api_key>

认证信息注入到 request.state.api_key 供后续使用
"""

import secrets
from typing import Optional, Set
from fastapi import Request, HTTPException
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response
import structlog

logger = structlog.get_logger()


class APIKeyMiddleware(BaseHTTPMiddleware):
    """API Key 认证中间件"""
    
    def __init__(self, app, api_keys: Set[str]):
        super().__init__(app)
        self.api_keys = api_keys
    
    async def dispatch(self, request: Request, call_next):
        # 跳过健康检查和文档路径
        if request.url.path in ["/health", "/docs", "/redoc", "/openapi.json"]:
            return await call_next(request)
        
        # 提取 API Key
        api_key = self._extract_api_key(request)
        
        # 验证 API Key
        if not api_key or api_key not in self.api_keys:
            logger.warning(
                "auth_failed",
                path=request.url.path,
                client=request.client.host if request.client else "unknown"
            )
            return JSONResponse(
                status_code=401,
                content={
                    "jsonrpc": "2.0",
                    "error": {
                        "code": -32000,
                        "message": "Invalid or missing API key"
                    },
                    "id": None
                }
            )
        
        # 注入到请求状态
        request.state.api_key = api_key
        
        # 继续处理
        response = await call_next(request)
        return response
    
    def _extract_api_key(self, request: Request) -> Optional[str]:
        """从请求中提取 API Key"""
        # 方式 1: Authorization: Bearer <key>
        auth_header = request.headers.get("Authorization")
        if auth_header and auth_header.startswith("Bearer "):
            return auth_header[7:]
        
        # 方式 2: X-API-Key: <key>
        api_key_header = request.headers.get("X-API-Key")
        if api_key_header:
            return api_key_header
        
        return None


def generate_api_key(prefix: str = "mk") -> str:
    """生成 API Key
    
    Args:
        prefix: 密钥前缀，默认 "mk" (mcpforge key)
    
    Returns:
        格式: {prefix}_{env}_{random_hex}
        例如: mk_live_a1b2c3d4e5f6...
    """
    # 生成 32 字节随机数，转为 hex
    random_part = secrets.token_hex(32)
    return f"{prefix}_live_{random_part}"


def validate_api_key_format(api_key: str) -> bool:
    """验证 API Key 格式
    
    Args:
        api_key: 待验证的 API Key
    
    Returns:
        格式是否正确
    """
    if not api_key:
        return False
    
    parts = api_key.split("_")
    if len(parts) != 3:
        return False
    
    prefix, env, _ = parts
    if prefix not in ["mk", "mcpforge"]:
        return False
    
    if env not in ["live", "test", "dev"]:
        return False
    
    return True


def get_api_key_from_request(request: Request) -> Optional[str]:
    """从请求中获取 API Key（供其他模块使用）
    
    Args:
        request: FastAPI 请求对象
    
    Returns:
        API Key 或 None
    """
    return getattr(request.state, "api_key", None)

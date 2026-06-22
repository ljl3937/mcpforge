"""
限流中间件

基于内存的滑动窗口限流：
- 全局限流
- 按 API Key 限流
- 超限返回 429 + Retry-After header
"""

import time
from collections import defaultdict
from typing import Dict, List, Optional, Tuple
from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
import structlog

logger = structlog.get_logger()


class RateLimiter:
    """限流器"""
    
    def __init__(
        self,
        default_rpm: int = 60,
        default_rpd: int = 10000,
        per_key_limits: Optional[Dict[str, Dict[str, int]]] = None
    ):
        """
        初始化限流器
        
        Args:
            default_rpm: 默认每分钟请求数
            default_rpd: 默认每天请求数
            per_key_limits: 按 API Key 的限流配置
                           例如: {"key1": {"rpm": 30, "rpd": 5000}}
        """
        self.default_rpm = default_rpm
        self.default_rpd = default_rpd
        self.per_key_limits = per_key_limits or {}
        
        # 请求记录: {key: [timestamp1, timestamp2, ...]}
        self.requests: Dict[str, List[float]] = defaultdict(list)
    
    def _clean_old_requests(self, key: str, now: float) -> None:
        """清理超过 24 小时的请求记录"""
        if key in self.requests:
            # 保留 24 小时内的记录
            cutoff = now - 86400
            self.requests[key] = [t for t in self.requests[key] if t > cutoff]
    
    def _get_limits(self, api_key: Optional[str]) -> Tuple[int, int]:
        """获取指定 API Key 的限流配置"""
        if api_key and api_key in self.per_key_limits:
            limits = self.per_key_limits[api_key]
            return limits.get("rpm", self.default_rpm), limits.get("rpd", self.default_rpd)
        return self.default_rpm, self.default_rpd
    
    def check_rate_limit(self, api_key: Optional[str] = None) -> Tuple[bool, int]:
        """
        检查是否超过限流
        
        Args:
            api_key: API Key（可选）
        
        Returns:
            (是否允许, 重试等待秒数)
        """
        now = time.time()
        
        # 确定限流 key
        limit_key = api_key or "global"
        
        # 清理旧记录
        self._clean_old_requests(limit_key, now)
        
        # 获取限流配置
        rpm_limit, rpd_limit = self._get_limits(api_key)
        
        # 获取当前时间窗口内的请求
        requests = self.requests[limit_key]
        
        # 检查每分钟限制
        one_minute_ago = now - 60
        recent_requests = [t for t in requests if t > one_minute_ago]
        if len(recent_requests) >= rpm_limit:
            # 计算需要等待的时间
            if recent_requests:
                oldest_in_window = min(recent_requests)
                retry_after = int(60 - (now - oldest_in_window)) + 1
            else:
                retry_after = 60
            logger.warning(
                "rate_limit_exceeded",
                key=limit_key,
                limit_type="rpm",
                limit=rpm_limit,
                current=len(recent_requests)
            )
            return False, retry_after
        
        # 检查每天限制
        if len(requests) >= rpd_limit:
            logger.warning(
                "rate_limit_exceeded",
                key=limit_key,
                limit_type="rpd",
                limit=rpd_limit,
                current=len(requests)
            )
            return False, 3600  # 等待 1 小时
        
        # 记录请求
        requests.append(now)
        
        return True, 0
    
    def get_stats(self, api_key: Optional[str] = None) -> Dict:
        """获取限流统计信息"""
        now = time.time()
        limit_key = api_key or "global"
        
        self._clean_old_requests(limit_key, now)
        requests = self.requests[limit_key]
        
        one_minute_ago = now - 60
        recent_requests = [t for t in requests if t > one_minute_ago]
        
        rpm_limit, rpd_limit = self._get_limits(api_key)
        
        return {
            "key": limit_key,
            "rpm_limit": rpm_limit,
            "rpd_limit": rpd_limit,
            "rpm_used": len(recent_requests),
            "rpd_used": len(requests),
            "rpm_remaining": max(0, rpm_limit - len(recent_requests)),
            "rpd_remaining": max(0, rpd_limit - len(requests))
        }


class RateLimitMiddleware(BaseHTTPMiddleware):
    """限流中间件"""
    
    def __init__(self, app, rate_limiter: RateLimiter):
        super().__init__(app)
        self.rate_limiter = rate_limiter
    
    async def dispatch(self, request: Request, call_next):
        # 跳过健康检查和文档路径
        if request.url.path in ["/health", "/docs", "/redoc", "/openapi.json"]:
            return await call_next(request)
        
        # 获取 API Key
        api_key = getattr(request.state, "api_key", None)
        
        # 检查限流
        allowed, retry_after = self.rate_limiter.check_rate_limit(api_key)
        
        if not allowed:
            logger.warning(
                "rate_limited",
                path=request.url.path,
                api_key=api_key[:8] + "..." if api_key else "anonymous",
                retry_after=retry_after
            )
            return JSONResponse(
                status_code=429,
                content={
                    "jsonrpc": "2.0",
                    "error": {
                        "code": -32000,
                        "message": "Rate limit exceeded"
                    },
                    "id": None
                },
                headers={"Retry-After": str(retry_after)}
            )
        
        # 继续处理
        response = await call_next(request)
        return response


def create_rate_limiter_from_config(rate_limit_config: Optional[Dict]) -> Optional[RateLimiter]:
    """
    从配置创建限流器
    
    Args:
        rate_limit_config: 限流配置
    
    Returns:
        RateLimiter 实例或 None
    """
    if not rate_limit_config:
        return None
    
    default_config = rate_limit_config.get("default", {})
    per_key_config = rate_limit_config.get("per_key", {})
    
    return RateLimiter(
        default_rpm=default_config.get("requests_per_minute", 60),
        default_rpd=default_config.get("requests_per_day", 10000),
        per_key_limits=per_key_config
    )

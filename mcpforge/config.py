"""配置模型和加载

定义 MCPForge 的 YAML 配置结构，使用 Pydantic 进行类型安全验证。
支持 stdio 和 HTTP 两种 Server 传输类型。
"""

from __future__ import annotations

import os
import re
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Union

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator


# ─── 环境变量替换 ─────────────────────────────────────────────────────────────

_ENV_VAR_PATTERN = re.compile(r"\$\{(\w+)(?::([^}]*))?\}")


def _resolve_env_vars(value: Any) -> Any:
    """递归替换配置值中的 ${VAR} 或 ${VAR:default} 为环境变量值"""
    if isinstance(value, str):
        def _replacer(m: re.Match) -> str:
            var_name = m.group(1)
            default = m.group(2)
            return os.environ.get(var_name, default if default is not None else m.group(0))
        return _ENV_VAR_PATTERN.sub(_replacer, value)
    elif isinstance(value, dict):
        return {k: _resolve_env_vars(v) for k, v in value.items()}
    elif isinstance(value, list):
        return [_resolve_env_vars(item) for item in value]
    return value


# ─── 传输类型 ─────────────────────────────────────────────────────────────────

class TransportType(str, Enum):
    STDIO = "stdio"
    HTTP = "http"
    SSE = "sse"


# ─── Server 配置 ──────────────────────────────────────────────────────────────

class StdioServerConfig(BaseModel):
    """stdio 类型 Server 配置"""
    command: str
    args: List[str] = Field(default_factory=list)
    env: Dict[str, str] = Field(default_factory=dict)
    transport: Literal["stdio"] = "stdio"
    enabled: bool = True
    cwd: Optional[str] = None
    timeout: int = 30  # 启动超时（秒）


class HttpServerConfig(BaseModel):
    """HTTP/SSE 类型 Server 配置"""
    url: str
    transport: Literal["http", "sse"] = "http"
    headers: Dict[str, str] = Field(default_factory=dict)
    enabled: bool = True
    timeout: int = 30  # 请求超时（秒）


# 联合类型：Server 配置可以是 stdio 或 HTTP
ServerConfig = Union[StdioServerConfig, HttpServerConfig]


# ─── 网关配置 ─────────────────────────────────────────────────────────────────

class GatewayConfig(BaseModel):
    """网关监听配置"""
    host: str = "0.0.0.0"
    port: int = 8080
    debug: bool = False


# ─── 日志配置 ─────────────────────────────────────────────────────────────────

class LoggingConfig(BaseModel):
    """日志配置"""
    level: str = "info"
    output: str = "stdout"  # stdout 或文件路径
    format: Literal["json", "text"] = "json"

    @field_validator("level")
    @classmethod
    def validate_level(cls, v: str) -> str:
        allowed = {"debug", "info", "warning", "error", "critical"}
        if v.lower() not in allowed:
            raise ValueError(f"日志级别必须是 {allowed} 之一，收到: {v}")
        return v.lower()


# ─── 认证配置（Phase 2 预留） ─────────────────────────────────────────────────

class ApiKeyConfig(BaseModel):
    """API Key 配置"""
    key: str
    name: str
    allowed_servers: List[str] = Field(default_factory=lambda: ["*"])
    tools: Optional[Dict[str, List[str]]] = None  # {"allowed": [...], "denied": [...]}


class OAuthConfig(BaseModel):
    """OAuth 2.1 配置"""
    enabled: bool = False
    issuer: Optional[str] = None
    audience: Optional[str] = None


class AuthConfig(BaseModel):
    """认证配置"""
    api_keys: List[ApiKeyConfig] = Field(default_factory=list)
    oauth: OAuthConfig = Field(default_factory=OAuthConfig)


# ─── 限流配置（Phase 2 预留） ─────────────────────────────────────────────────

class RateLimitConfig(BaseModel):
    """限流配置"""
    requests_per_minute: int = 60
    requests_per_day: int = 10000


class RateLimitSettings(BaseModel):
    """限流设置"""
    default: RateLimitConfig = Field(default_factory=RateLimitConfig)
    per_key: Dict[str, RateLimitConfig] = Field(default_factory=dict)


# ─── 顶层配置 ─────────────────────────────────────────────────────────────────

class MCPForgeConfig(BaseModel):
    """MCPForge 顶层配置"""
    gateway: GatewayConfig = Field(default_factory=GatewayConfig)
    servers: Dict[str, Any] = Field(default_factory=dict)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    auth: Optional[AuthConfig] = None
    rate_limit: Optional[RateLimitSettings] = None

    @model_validator(mode="after")
    def parse_server_configs(self) -> "MCPForgeConfig":
        """将原始 dict 解析为具体的 Server 配置类型"""
        parsed: Dict[str, ServerConfig] = {}
        for name, raw in self.servers.items():
            # 已经是解析好的配置对象，直接使用
            if isinstance(raw, (StdioServerConfig, HttpServerConfig)):
                parsed[name] = raw
                continue
            if not isinstance(raw, dict):
                raise ValueError(f"Server '{name}' 配置必须是字典或 ServerConfig 对象")
            transport = raw.get("transport", "stdio")
            if transport == "stdio":
                parsed[name] = StdioServerConfig(**raw)
            elif transport in ("http", "sse"):
                parsed[name] = HttpServerConfig(**raw)
            else:
                raise ValueError(f"Server '{name}' 不支持的传输类型: {transport}")
        # 用解析后的结果替换
        object.__setattr__(self, "servers", parsed)
        return self

    def get_server(self, name: str) -> Optional[ServerConfig]:
        """获取指定名称的 Server 配置"""
        return self.servers.get(name)

    def get_enabled_servers(self) -> Dict[str, ServerConfig]:
        """获取所有已启用的 Server"""
        return {name: cfg for name, cfg in self.servers.items() if cfg.enabled}

    def get_stdio_servers(self) -> Dict[str, StdioServerConfig]:
        """获取所有 stdio 类型的 Server"""
        return {
            name: cfg for name, cfg in self.servers.items()
            if isinstance(cfg, StdioServerConfig) and cfg.enabled
        }

    def get_http_servers(self) -> Dict[str, HttpServerConfig]:
        """获取所有 HTTP 类型的 Server"""
        return {
            name: cfg for name, cfg in self.servers.items()
            if isinstance(cfg, HttpServerConfig) and cfg.enabled
        }


# ─── 配置加载 ─────────────────────────────────────────────────────────────────

def load_config(path: Union[str, Path]) -> MCPForgeConfig:
    """从 YAML 文件加载配置

    Args:
        path: YAML 配置文件路径

    Returns:
        MCPForgeConfig 实例

    Raises:
        FileNotFoundError: 配置文件不存在
        yaml.YAMLError: YAML 解析错误
        pydantic.ValidationError: 配置验证失败
    """
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"配置文件不存在: {path}")

    with open(path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)

    if raw is None:
        raw = {}

    # 替换环境变量
    raw = _resolve_env_vars(raw)

    return MCPForgeConfig(**raw)


def find_config_file() -> Optional[Path]:
    """按优先级查找配置文件

    搜索顺序：
    1. 当前目录 ./mcpforge.yaml
    2. 当前目录 ./mcpforge.yml
    3. ~/.config/mcpforge/mcpforge.yaml
    4. /etc/mcpforge/mcpforge.yaml
    """
    candidates = [
        Path.cwd() / "mcpforge.yaml",
        Path.cwd() / "mcpforge.yml",
        Path.home() / ".config" / "mcpforge" / "mcpforge.yaml",
        Path("/etc/mcpforge/mcpforge.yaml"),
    ]
    for p in candidates:
        if p.exists():
            return p
    return None

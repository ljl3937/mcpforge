"""MCP 协议层

实现 MCP (Model Context Protocol) 的消息格式和传输协议：
- JSON-RPC 2.0 消息（请求、响应、通知）
- stdio 传输（Content-Length 分帧）
- Streamable HTTP 传输
"""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Union

import structlog

logger = structlog.get_logger()


# ─── JSON-RPC 2.0 消息类型 ────────────────────────────────────────────────────

class JsonRpcError(Exception):
    """JSON-RPC 错误"""

    def __init__(self, code: int, message: str, data: Any = None):
        self.code = code
        self.message = message
        self.data = data
        super().__init__(f"{code}: {message}")


# 标准 JSON-RPC 错误码
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603


@dataclass
class JsonRpcRequest:
    """JSON-RPC 2.0 请求"""
    method: str
    params: Optional[Dict[str, Any]] = None
    id: Optional[Union[str, int]] = None
    jsonrpc: str = "2.0"

    @property
    def is_notification(self) -> bool:
        """通知是没有 id 的请求"""
        return self.id is None

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典"""
        result = {"jsonrpc": self.jsonrpc, "method": self.method}
        if self.params is not None:
            result["params"] = self.params
        if self.id is not None:
            result["id"] = self.id
        return result

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "JsonRpcRequest":
        """从字典创建"""
        if data.get("jsonrpc") != "2.0":
            raise JsonRpcError(INVALID_REQUEST, "Invalid JSON-RPC version")
        if "method" not in data:
            raise JsonRpcError(INVALID_REQUEST, "Missing method")
        return cls(
            method=data["method"],
            params=data.get("params"),
            id=data.get("id"),
        )


@dataclass
class JsonRpcResponse:
    """JSON-RPC 2.0 响应"""
    id: Optional[Union[str, int]]
    result: Any = None
    error_data: Optional[Dict[str, Any]] = None
    jsonrpc: str = "2.0"

    @property
    def error(self) -> Optional[Dict[str, Any]]:
        """错误信息（兼容属性）"""
        return self.error_data

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典"""
        d = {"jsonrpc": self.jsonrpc, "id": self.id}
        if self.error_data is not None:
            d["error"] = self.error_data
        else:
            d["result"] = self.result
        return d

    @classmethod
    def success(cls, id: Union[str, int], result: Any) -> "JsonRpcResponse":
        """创建成功响应"""
        return cls(id=id, result=result)

    @classmethod
    def make_error(cls, id: Optional[Union[str, int]], code: int, message: str, data: Any = None) -> "JsonRpcResponse":
        """创建错误响应"""
        error = {"code": code, "message": message}
        if data is not None:
            error["data"] = data
        return cls(id=id, error_data=error)


# ─── MCP 协议方法 ─────────────────────────────────────────────────────────────

class MCPMethod(str, Enum):
    """MCP 协议方法"""
    # 生命周期
    INITIALIZE = "initialize"
    INITIALIZED = "initialized"
    SHUTDOWN = "shutdown"

    # 工具
    TOOLS_LIST = "tools/list"
    TOOLS_CALL = "tools/call"

    # 资源
    RESOURCES_LIST = "resources/list"
    RESOURCES_READ = "resources/read"

    # 提示词
    PROMPTS_LIST = "prompts/list"
    PROMPTS_GET = "prompts/get"

    # 日志
    LOGGING_SET_LEVEL = "logging/setLevel"


@dataclass
class ToolDefinition:
    """工具定义"""
    name: str
    description: str
    inputSchema: Dict[str, Any]
    server_name: str  # 所属 Server

    def to_dict(self) -> Dict[str, Any]:
        """转换为 MCP 工具格式"""
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.inputSchema,
        }


@dataclass
class ToolCallResult:
    """工具调用结果"""
    content: List[Dict[str, Any]]
    isError: bool = False

    def to_dict(self) -> Dict[str, Any]:
        """转换为 MCP 结果格式"""
        return {
            "content": self.content,
            "isError": self.isError,
        }


# ─── stdio 传输协议 ───────────────────────────────────────────────────────────

class StdioTransport:
    """stdio 传输协议

    使用 Content-Length 头部进行消息分帧，类似 LSP 协议。
    格式：
        Content-Length: <length>\r\n
        \r\n
        <json>
    """

    @staticmethod
    async def read_message(stream: asyncio.StreamReader) -> Optional[Dict[str, Any]]:
        """从 stdin 读取一条消息

        Returns:
            解析后的 JSON 字典，EOF 时返回 None
        """
        # 读取头部
        headers: Dict[str, str] = {}
        while True:
            line = await stream.readline()
            if not line:
                return None  # EOF
            line_str = line.decode("utf-8").strip()
            if not line_str:
                break  # 空行表示头部结束
            if ":" in line_str:
                key, value = line_str.split(":", 1)
                headers[key.strip().lower()] = value.strip()

        # 检查 Content-Length
        content_length_str = headers.get("content-length")
        if not content_length_str:
            raise JsonRpcError(PARSE_ERROR, "Missing Content-Length header")

        content_length = int(content_length_str)
        if content_length <= 0:
            raise JsonRpcError(PARSE_ERROR, "Invalid Content-Length")

        # 读取消息体
        body = await stream.readexactly(content_length)
        try:
            return json.loads(body.decode("utf-8"))
        except json.JSONDecodeError as e:
            raise JsonRpcError(PARSE_ERROR, f"JSON parse error: {e}")

    @staticmethod
    def encode_message(data: Dict[str, Any]) -> bytes:
        """编码消息为 stdio 格式

        Args:
            data: 要发送的 JSON 数据

        Returns:
            编码后的字节流
        """
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
        return header + body

    @staticmethod
    async def write_message(stream: asyncio.StreamWriter, data: Dict[str, Any]) -> None:
        """写入一条消息到 stdout"""
        encoded = StdioTransport.encode_message(data)
        stream.write(encoded)
        await stream.drain()


# ─── Streamable HTTP 传输协议 ─────────────────────────────────────────────────

class HttpTransport:
    """Streamable HTTP 传输协议

    MCP 2025-06-18+ 标准：
    - POST /mcp: JSON-RPC 请求
    - GET /mcp: SSE 流（可选）
    """

    @staticmethod
    def parse_request(body: bytes) -> JsonRpcRequest:
        """解析 HTTP 请求体为 JsonRpcRequest"""
        try:
            data = json.loads(body.decode("utf-8"))
        except json.JSONDecodeError as e:
            raise JsonRpcError(PARSE_ERROR, f"JSON parse error: {e}")

        if isinstance(data, list):
            # 批量请求（MCP 支持）
            # 暂时只处理单个请求
            if len(data) == 0:
                raise JsonRpcError(INVALID_REQUEST, "Empty batch request")
            data = data[0]

        return JsonRpcRequest.from_dict(data)

    @staticmethod
    def encode_response(response: JsonRpcResponse) -> bytes:
        """编码响应为 HTTP 响应体"""
        return json.dumps(response.to_dict(), ensure_ascii=False).encode("utf-8")


# ─── 消息解析辅助 ─────────────────────────────────────────────────────────────

def parse_jsonrpc_message(data: Dict[str, Any]) -> Union[JsonRpcRequest, JsonRpcResponse]:
    """解析 JSON-RPC 消息

    根据是否有 'method' 字段判断是请求还是响应。
    """
    if "method" in data:
        return JsonRpcRequest.from_dict(data)
    elif "result" in data or "error" in data:
        # 响应
        return JsonRpcResponse(
            id=data.get("id"),
            result=data.get("result"),
            error=data.get("error"),
        )
    else:
        raise JsonRpcError(INVALID_REQUEST, "Invalid JSON-RPC message")


def create_initialize_result(
    server_name: str = "MCPForge",
    version: str = "0.1.0",
) -> Dict[str, Any]:
    """创建 initialize 响应结果"""
    return {
        "protocolVersion": "2025-06-18",
        "capabilities": {
            "tools": {"listChanged": True},
            "resources": {"listChanged": True},
            "prompts": {},
            "logging": {},
        },
        "serverInfo": {
            "name": server_name,
            "version": version,
        },
    }


def create_tools_list_result(tools: List[ToolDefinition]) -> Dict[str, Any]:
    """创建 tools/list 响应结果"""
    return {
        "tools": [tool.to_dict() for tool in tools],
    }


def create_tool_call_result(content: List[Dict[str, Any]], is_error: bool = False) -> Dict[str, Any]:
    """创建 tools/call 响应结果"""
    return {
        "content": content,
        "isError": is_error,
    }


def create_text_content(text: str) -> Dict[str, Any]:
    """创建文本内容"""
    return {
        "type": "text",
        "text": text,
    }


def create_error_content(message: str) -> Dict[str, Any]:
    """创建错误内容"""
    return {
        "type": "text",
        "text": f"Error: {message}",
    }

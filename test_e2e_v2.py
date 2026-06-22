#!/usr/bin/env python3
"""端到端测试 - 直接在 Python 中启动网关"""

import asyncio
import json
import time
import sys
from pathlib import Path

import httpx
import uvicorn

# 确保能导入 mcpforge
sys.path.insert(0, str(Path(__file__).parent))

from mcpforge.config import MCPForgeConfig, StdioServerConfig, GatewayConfig, LoggingConfig
from mcpforge.server import MCPForgeGateway

GATEWAY_URL = "http://127.0.0.1:18080"


async def run_tests():
    """运行端到端测试"""
    print("\n" + "=" * 60)
    print("🧪 MCPForge 端到端测试")
    print("=" * 60)

    # 创建配置
    config = MCPForgeConfig(
        gateway=GatewayConfig(host="127.0.0.1", port=18080),
        servers={
            "echo": StdioServerConfig(
                command="python3",
                args=["test_echo_server.py"],
                transport="stdio",
                enabled=True,
            )
        },
        logging=LoggingConfig(level="debug", output="stdout", format="text"),
    )

    # 创建网关
    gateway = MCPForgeGateway(config)
    app = gateway.create_app()

    # 启动 uvicorn（后台）
    uv_config = uvicorn.Config(app, host="127.0.0.1", port=18080, log_level="warning")
    server = uvicorn.Server(uv_config)

    # 在后台运行服务器
    server_task = asyncio.create_task(server.serve())

    # 等待服务器启动
    await asyncio.sleep(2)

    try:
        async with httpx.AsyncClient() as client:
            # 1. 测试根路径
            print("\n🏠 测试根路径...")
            resp = await client.get(f"{GATEWAY_URL}/", timeout=5.0)
            data = resp.json()
            print(f"   状态: {resp.status_code}")
            print(f"   数据: {data}")
            assert resp.status_code == 200
            print("   ✅ 通过")

            # 2. 测试健康检查
            print("\n🔍 测试健康检查...")
            resp = await client.get(f"{GATEWAY_URL}/health", timeout=5.0)
            data = resp.json()
            print(f"   状态: {resp.status_code}")
            print(f"   数据: {data}")
            assert resp.status_code == 200
            assert "echo" in data.get("servers", {}), f"echo server 应该存在: {data}"
            print("   ✅ 通过")

            # 3. 测试列出服务器
            print("\n📋 测试列出服务器...")
            resp = await client.get(f"{GATEWAY_URL}/servers", timeout=5.0)
            data = resp.json()
            print(f"   数据: {data}")
            assert data["count"] >= 1, f"至少应该有 1 个服务器: {data}"
            print("   ✅ 通过")

            # 4. 测试列出工具
            print("\n🔧 测试列出工具...")
            resp = await client.get(f"{GATEWAY_URL}/tools", timeout=5.0)
            data = resp.json()
            print(f"   数据: {data}")
            assert data["count"] >= 1, f"至少应该有 1 个工具: {data}"
            tool_names = [t["name"] for t in data["tools"]]
            assert "echo" in tool_names, f"echo 工具应该存在: {tool_names}"
            print("   ✅ 通过")

            # 5. 测试 MCP initialize
            print("\n🤝 测试 MCP initialize...")
            resp = await client.post(
                f"{GATEWAY_URL}/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "test-client", "version": "1.0.0"},
                    },
                },
                timeout=5.0,
            )
            data = resp.json()
            print(f"   数据: {json.dumps(data, indent=2, ensure_ascii=False)}")
            assert "result" in data, f"应该包含 result: {data}"
            assert "serverInfo" in data["result"]
            print("   ✅ 通过")

            # 6. 测试 MCP tools/list
            print("\n📜 测试 MCP tools/list...")
            resp = await client.post(
                f"{GATEWAY_URL}/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/list",
                    "params": {},
                },
                timeout=5.0,
            )
            data = resp.json()
            print(f"   数据: {json.dumps(data, indent=2, ensure_ascii=False)}")
            assert "result" in data
            tools = data["result"].get("tools", [])
            assert len(tools) >= 1, f"至少应该有 1 个工具: {tools}"
            print("   ✅ 通过")

            # 7. 测试 MCP tools/call
            print("\n📞 测试 MCP tools/call...")
            resp = await client.post(
                f"{GATEWAY_URL}/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "echo",
                        "arguments": {"message": "Hello MCPForge!"},
                    },
                },
                timeout=10.0,
            )
            data = resp.json()
            print(f"   数据: {json.dumps(data, indent=2, ensure_ascii=False)}")
            assert "result" in data, f"应该包含 result: {data}"
            content = data["result"].get("content", [])
            assert len(content) >= 1
            assert "Hello MCPForge!" in content[0].get("text", "")
            print("   ✅ 通过")

            # 8. 测试未知方法
            print("\n❓ 测试未知方法...")
            resp = await client.post(
                f"{GATEWAY_URL}/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "unknown/method",
                    "params": {},
                },
                timeout=5.0,
            )
            data = resp.json()
            print(f"   数据: {json.dumps(data, indent=2, ensure_ascii=False)}")
            assert "error" in data
            assert data["error"]["code"] == -32601
            print("   ✅ 通过")

        print("\n" + "=" * 60)
        print("✅ 所有 8 项测试通过！MCPForge MVP 验证成功！")
        print("=" * 60)
        return True

    except AssertionError as e:
        print(f"\n❌ 测试失败: {e}")
        return False
    except Exception as e:
        print(f"\n❌ 测试异常: {e}")
        import traceback
        traceback.print_exc()
        return False
    finally:
        # 关闭服务器
        server.should_exit = True
        await server_task


if __name__ == "__main__":
    success = asyncio.run(run_tests())
    sys.exit(0 if success else 1)

# MCPForge

> 轻量级 MCP 协议网关 — 面向个人开发者和中小团队的 MCP 治理中枢

## 特性

- ✅ **零依赖部署**：单进程启动，不需要 K8s/Docker
- ✅ **全协议支持**：stdio + Streamable HTTP + SSE
- ✅ **统一管理**：一次配置，所有 AI 客户端共享
- ✅ **可观测性**：结构化日志 + 请求追踪

## 快速开始

```bash
# 安装
pip install -e .

# 启动网关
mcpforge serve --config config/mcpforge.yaml

# 查看已注册 Server
mcpforge server list
```

## 配置示例

```yaml
# config/mcpforge.yaml
gateway:
  host: 0.0.0.0
  port: 8080

servers:
  filesystem:
    command: npx
    args: ["-y", "@modelcontextprotocol/server-filesystem", "/tmp/data"]
    transport: stdio
```

## 开发

```bash
pip install -e ".[dev]"
pytest
```

## License

MIT

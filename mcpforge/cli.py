"""CLI 命令行工具

使用 Click 实现 MCPForge 命令行界面：
- serve: 启动网关服务
- server: Server 管理（list/add/remove/health）
- config: 配置管理
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Optional

import click
import structlog

from mcpforge import __version__

logger = structlog.get_logger()


# ─── 主命令组 ─────────────────────────────────────────────────────────────────

@click.group()
@click.version_option(version=__version__, prog_name="mcpforge")
def main():
    """MCPForge - 轻量级 MCP 协议网关

    一个命令启动的 MCP 网关，让你的 AI Agent 工具调用安全、可控、可观测。
    """
    pass


# ─── serve 命令 ───────────────────────────────────────────────────────────────

@main.command()
@click.option(
    "--config",
    "-c",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="配置文件路径（默认搜索 mcpforge.yaml）",
)
@click.option("--host", "-h", default=None, help="监听地址（覆盖配置文件）")
@click.option("--port", "-p", type=int, default=None, help="监听端口（覆盖配置文件）")
@click.option("--debug", is_flag=True, help="启用调试模式")
def serve(config: Optional[Path], host: Optional[str], port: Optional[int], debug: bool):
    """启动 MCPForge 网关服务

    示例:
        mcpforge serve
        mcpforge serve --config my-config.yaml
        mcpforge serve --host 127.0.0.1 --port 8080
    """
    from mcpforge.config import load_config, find_config_file
    from mcpforge.server import run_server

    # 查找配置文件
    if config is None:
        config = find_config_file()
        if config is None:
            click.echo("❌ 错误: 未找到配置文件", err=True)
            click.echo("请创建 mcpforge.yaml 或使用 --config 指定配置文件", err=True)
            sys.exit(1)

    click.echo(f"📖 加载配置: {config}")

    try:
        cfg = load_config(config)
    except Exception as e:
        click.echo(f"❌ 配置加载失败: {e}", err=True)
        sys.exit(1)

    # 覆盖配置
    if host:
        cfg.gateway.host = host
    if port:
        cfg.gateway.port = port
    if debug:
        cfg.gateway.debug = True
        cfg.logging.level = "debug"

    click.echo(f"🚀 启动 MCPForge Gateway v{__version__}")
    click.echo(f"   监听地址: {cfg.gateway.host}:{cfg.gateway.port}")
    click.echo(f"   日志级别: {cfg.logging.level}")
    click.echo()

    # 启动服务
    try:
        run_server(cfg)
    except KeyboardInterrupt:
        click.echo("\n⏹️  正在关闭...")
    except Exception as e:
        click.echo(f"❌ 启动失败: {e}", err=True)
        sys.exit(1)


# ─── server 命令组 ────────────────────────────────────────────────────────────

@main.command()
def keygen():
    """生成 API Key"""
    from mcpforge.auth import generate_api_key
    
    key = generate_api_key()
    click.echo(f"生成的 API Key: {key}")
    click.echo("\n请将此 Key 添加到配置文件的 auth.api_keys 部分")


@main.group()
def server():
    """Server 管理命令"""
    pass


@server.command("list")
@click.option("--config", "-c", type=click.Path(exists=True, dir_okay=False, path_type=Path))
def server_list(config: Optional[Path]):
    """列出已注册的 Server

    示例:
        mcpforge server list
    """
    from mcpforge.config import load_config, find_config_file

    if config is None:
        config = find_config_file()
        if config is None:
            click.echo("❌ 未找到配置文件", err=True)
            sys.exit(1)

    try:
        cfg = load_config(config)
    except Exception as e:
        click.echo(f"❌ 配置加载失败: {e}", err=True)
        sys.exit(1)

    servers = cfg.servers
    if not servers:
        click.echo("📭 没有已注册的 Server")
        return

    click.echo(f"📋 已注册 Server ({len(servers)} 个):\n")

    for name, srv in servers.items():
        status = "✅ 启用" if srv.enabled else "❌ 禁用"
        transport = srv.transport

        if hasattr(srv, "command"):
            # stdio 类型
            detail = f"{srv.command} {' '.join(srv.args)}"
        else:
            # HTTP 类型
            detail = srv.url

        click.echo(f"  {name}")
        click.echo(f"    类型: {transport}")
        click.echo(f"    状态: {status}")
        click.echo(f"    详情: {detail}")
        click.echo()


@server.command("add")
@click.argument("name")
@click.option("--stdio", "transport_type", flag_value="stdio", help="stdio 类型 Server")
@click.option("--http", "transport_type", flag_value="http", help="HTTP 类型 Server")
@click.option("--command", "-c", help="启动命令（stdio 类型）")
@click.option("--args", "-a", multiple=True, help="启动参数（stdio 类型）")
@click.option("--url", "-u", help="Server URL（HTTP 类型）")
@click.option("--config-file", "-f", type=click.Path(path_type=Path), help="配置文件路径")
def server_add(
    name: str,
    transport_type: str,
    command: Optional[str],
    args: tuple,
    url: Optional[str],
    config_file: Optional[Path],
):
    """添加 Server

    示例:
        mcpforge server add filesystem --stdio --command npx --args -y --args @modelcontextprotocol/server-filesystem
        mcpforge server add github --http --url https://mcp.github.com
    """
    import yaml

    if config_file is None:
        config_file = Path("mcpforge.yaml")
        if not config_file.exists():
            config_file = Path("config/mcpforge.yaml")

    if not config_file.exists():
        click.echo(f"❌ 配置文件不存在: {config_file}", err=True)
        sys.exit(1)

    # 读取现有配置
    with open(config_file, "r", encoding="utf-8") as f:
        cfg_data = yaml.safe_load(f) or {}

    if "servers" not in cfg_data:
        cfg_data["servers"] = {}

    # 检查是否已存在
    if name in cfg_data["servers"]:
        click.echo(f"⚠️  Server '{name}' 已存在，是否覆盖？", err=True)
        if not click.confirm("继续"):
            return

    # 创建 Server 配置
    if transport_type == "stdio":
        if not command:
            click.echo("❌ stdio 类型需要 --command 参数", err=True)
            sys.exit(1)
        server_config = {
            "command": command,
            "args": list(args),
            "transport": "stdio",
            "enabled": True,
        }
    elif transport_type == "http":
        if not url:
            click.echo("❌ HTTP 类型需要 --url 参数", err=True)
            sys.exit(1)
        server_config = {
            "url": url,
            "transport": "http",
            "enabled": True,
        }
    else:
        click.echo("❌ 必须指定 --stdio 或 --http", err=True)
        sys.exit(1)

    cfg_data["servers"][name] = server_config

    # 写回配置文件
    with open(config_file, "w", encoding="utf-8") as f:
        yaml.dump(cfg_data, f, allow_unicode=True, default_flow_style=False, sort_keys=False)

    click.echo(f"✅ Server '{name}' 已添加到 {config_file}")


@server.command("remove")
@click.argument("name")
@click.option("--config", "-c", type=click.Path(path_type=Path))
def server_remove(name: str, config: Optional[Path]):
    """移除 Server

    示例:
        mcpforge server remove filesystem
    """
    import yaml

    if config is None:
        config = Path("mcpforge.yaml")
        if not config.exists():
            config = Path("config/mcpforge.yaml")

    if not config.exists():
        click.echo(f"❌ 配置文件不存在: {config}", err=True)
        sys.exit(1)

    # 读取配置
    with open(config, "r", encoding="utf-8") as f:
        cfg_data = yaml.safe_load(f) or {}

    if "servers" not in cfg_data or name not in cfg_data["servers"]:
        click.echo(f"❌ Server '{name}' 不存在", err=True)
        sys.exit(1)

    # 确认删除
    if not click.confirm(f"确定要删除 Server '{name}' 吗？"):
        return

    del cfg_data["servers"][name]

    # 写回配置
    with open(config, "w", encoding="utf-8") as f:
        yaml.dump(cfg_data, f, allow_unicode=True, default_flow_style=False, sort_keys=False)

    click.echo(f"✅ Server '{name}' 已移除")


@server.command("health")
@click.option("--config", "-c", type=click.Path(exists=True, dir_okay=False, path_type=Path))
def server_health(config: Optional[Path]):
    """检查 Server 健康状态

    示例:
        mcpforge server health
    """
    from mcpforge.config import load_config, find_config_file
    from mcpforge.registry import Registry

    if config is None:
        config = find_config_file()
        if config is None:
            click.echo("❌ 未找到配置文件", err=True)
            sys.exit(1)

    try:
        cfg = load_config(config)
    except Exception as e:
        click.echo(f"❌ 配置加载失败: {e}", err=True)
        sys.exit(1)

    click.echo("🔍 检查 Server 健康状态...\n")

    async def check_health():
        registry = Registry()
        try:
            await registry.load_from_config(cfg)
            health = await registry.health_check()

            for name, is_healthy in health.items():
                status = "✅ 健康" if is_healthy else "❌ 异常"
                click.echo(f"  {name}: {status}")

            await registry.shutdown()
        except Exception as e:
            click.echo(f"❌ 健康检查失败: {e}", err=True)
            await registry.shutdown()
            sys.exit(1)

    asyncio.run(check_health())


# ─── config 命令组 ────────────────────────────────────────────────────────────

@main.group()
def config():
    """配置管理命令"""
    pass


@config.command("show")
@click.option("--config", "-c", type=click.Path(exists=True, dir_okay=False, path_type=Path))
def config_show(config: Optional[Path]):
    """显示当前配置

    示例:
        mcpforge config show
    """
    from mcpforge.config import load_config, find_config_file

    if config is None:
        config = find_config_file()
        if config is None:
            click.echo("❌ 未找到配置文件", err=True)
            sys.exit(1)

    click.echo(f"📖 配置文件: {config}\n")

    with open(config, "r", encoding="utf-8") as f:
        content = f.read()

    click.echo(content)


@config.command("validate")
@click.option("--config", "-c", type=click.Path(exists=True, dir_okay=False, path_type=Path))
def config_validate(config: Optional[Path]):
    """验证配置文件

    示例:
        mcpforge config validate
    """
    from mcpforge.config import load_config, find_config_file

    if config is None:
        config = find_config_file()
        if config is None:
            click.echo("❌ 未找到配置文件", err=True)
            sys.exit(1)

    click.echo(f"🔍 验证配置: {config}")

    try:
        cfg = load_config(config)
        click.echo("✅ 配置验证通过")
        click.echo(f"   网关: {cfg.gateway.host}:{cfg.gateway.port}")
        click.echo(f"   Server 数量: {len(cfg.servers)}")
        click.echo(f"   日志级别: {cfg.logging.level}")
    except Exception as e:
        click.echo(f"❌ 配置验证失败: {e}", err=True)
        sys.exit(1)


@config.command("init")
@click.option("--output", "-o", type=click.Path(path_type=Path), default=Path("mcpforge.yaml"))
def config_init(output: Path):
    """初始化配置文件

    示例:
        mcpforge config init
        mcpforge config init --output my-config.yaml
    """
    if output.exists():
        click.echo(f"⚠️  文件已存在: {output}")
        if not click.confirm("是否覆盖？"):
            return

    template = """# MCPForge 配置文件
# 轻量级 MCP 协议网关

# 网关配置
gateway:
  host: 0.0.0.0
  port: 8080

# MCP Server 配置
servers:
  # stdio 类型 Server 示例
  filesystem:
    command: npx
    args: ["-y", "@modelcontextprotocol/server-filesystem", "/tmp/mcpforge-data"]
    transport: stdio
    enabled: true

  # HTTP 类型 Server 示例
  # github:
  #   url: https://mcp.github.com
  #   transport: http
  #   headers:
  #     Authorization: "Bearer ${GITHUB_TOKEN}"
  #   enabled: true

# 日志配置
logging:
  level: info
  output: stdout
  format: json
"""

    with open(output, "w", encoding="utf-8") as f:
        f.write(template)

    click.echo(f"✅ 配置文件已创建: {output}")
    click.echo("   运行 'mcpforge serve' 启动网关")


if __name__ == "__main__":
    main()

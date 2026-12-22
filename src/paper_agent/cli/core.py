"""paper-agent 最小命令行入口：serve / version。"""

from __future__ import annotations

import typer

from paper_agent import __version__

app = typer.Typer(
    help="PaperDesk 个人文献库智能体服务入口",
    no_args_is_help=True,
)


@app.command()
def version() -> None:
    """显示版本号。"""
    typer.echo(f"paper-agent {__version__}")


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", "--host", help="监听地址"),
    port: int = typer.Option(8000, "--port", "-p", help="监听端口"),
    reload: bool = typer.Option(False, "--reload", help="开发模式：代码改动自动重启"),
    no_login: bool = typer.Option(False, "--no-login", help="本机工作区直接进入，仅支持回环地址"),
) -> None:
    """启动 Web 服务（REST API + PaperDesk 前端界面，默认 http://127.0.0.1:8000）。"""
    import uvicorn

    if no_login and host not in {"127.0.0.1", "localhost"}:
        raise typer.BadParameter("--no-login 仅支持 127.0.0.1 或 localhost", param_hint="--host")
    typer.echo(f"PaperDesk Web 服务 -> http://{host}:{port}")
    typer.echo(f"API 文档 http://{host}:{port}/docs | Ctrl+C 停止")
    target = "paper_agent.server.app:create_local_app" if no_login else "paper_agent.server.app:app"
    uvicorn.run(target, host=host, port=port, reload=reload, factory=no_login)

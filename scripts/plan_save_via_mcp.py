"""通过 hub MCP 端点直接调用 plan_save 工具（tool_call 注册表看不到 hub server）。

用法: env -u PYTHONPATH ./venv/bin/python3 scripts/plan_save_via_mcp.py <plan_date> <draft_json_file>
"""
import asyncio
import json
import os
import sys

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import httpx2

URL = os.environ.get("HUB_MCP_URL", "http://127.0.0.1:8010/mcp")


def _token() -> str:
    tok = os.environ.get("HUB_TOKEN_DEV", "").strip()
    if tok:
        return tok
    for line in open("/opt/hub/.env", encoding="utf-8"):
        if line.startswith("HUB_TOKEN_DEV="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("HUB_TOKEN_DEV not found")


async def main(plan_date: str, draft_file: str) -> int:
    draft_json = open(draft_file, encoding="utf-8").read()
    draft = json.loads(draft_json)
    headers = {
        "Authorization": "Bearer %s" % _token(),
        "X-Hermes-Profile": "dev",
    }
    # 本机 MCP 走 127.0.0.1，环境里的 SOCKS 代理会让 httpx 报错 → trust_env=False
    http_client = httpx2.AsyncClient(headers=headers, timeout=httpx2.Timeout(300.0),
                                     trust_env=False)
    async with streamable_http_client(URL, http_client=http_client) as streams:
        # mcp>=2.3 yields (read, write); older versions yielded (read, write, _)
        read_stream, write_stream = streams[0], streams[1]
        async with ClientSession(read_stream, write_stream) as session:
            init = await session.initialize()
            tools = await session.list_tools()
            print("server:", init.server_info.name, init.server_info.version)
            print("tools:", [t.name for t in tools.tools])
            res = await session.call_tool("plan_save", {
                "plan_date": plan_date,
                "draft_json": draft_json,
                "generated_by": "hermes",
            })
            print("isError:", res.is_error)
            for c in res.content:
                text = getattr(c, "text", None)
                if text is not None:
                    print("content:", text)
            return 1 if res.is_error else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(sys.argv[1], sys.argv[2])))

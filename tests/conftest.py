import json
import os

import pytest
from mcp import Client

from refine_mcp import server
from refine_mcp.client import RefineClient

URL = os.environ.get("OPENREFINE_TEST_URL")

CSV = """id,name,city,amount,tags
007,Ada  Lovelace,Göteborg,10,a;b
2,Alan Turing,goteborg ,20,c
3,"Grace ""G"" Hopper",Göteborg,x,
4,,Lund,40,d;e;f
4,,Lund,40,d;e;f
"""


class Refine:
    """Calls the tools through a real MCP client session."""

    def __init__(self, session: Client):
        self.session = session
        self.project = 0
        self.created: list[int] = []

    async def raw(self, tool: str, /, **arguments):
        result = await self.session.call_tool(tool, arguments)
        if tool == "create_project" and not result.is_error:
            self.created.append(result.structured_content["project"])
        return result

    async def __call__(self, tool: str, /, **arguments):
        result = await self.raw(tool, project=self.project, **arguments)
        text = result.content[0].text if result.content else ""
        assert not result.is_error, text
        data = result.structured_content
        return data["result"] if data and set(data) == {"result"} else data or json.loads(text)

    async def fails(self, tool: str, /, **arguments) -> str:
        result = await self.raw(tool, **{"project": self.project, **arguments})
        assert result.is_error, f"{tool} should have failed"
        return result.content[0].text

    async def column(self, name: str) -> list:
        return [r[name] for r in (await self("get_rows", limit=200))["rows"]]


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def refine(anyio_backend, monkeypatch, tmp_path):
    if not URL:
        pytest.skip("set OPENREFINE_TEST_URL to run against OpenRefine")
    monkeypatch.setenv("REFINE_MCP_DIR", str(tmp_path))
    api = RefineClient(URL)
    monkeypatch.setattr(server, "_client", api)
    async with Client(server.mcp) as session:
        r = Refine(session)
        try:
            created = await r.raw("create_project", name="test", csv_text=CSV)
            assert not created.is_error, created.content
            r.project = created.structured_content["project"]
            yield r
        finally:
            # Only what this test made: the server may hold other people's projects.
            for project in r.created:
                await api.delete_project(project)
    await api.aclose()

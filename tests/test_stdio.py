"""The installed command, started the way an MCP client starts it."""

import sys

import pytest
from mcp import Client, StdioServerParameters


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_starts_over_stdio_and_explains_a_missing_openrefine():
    command = StdioServerParameters(
        command=sys.executable,
        args=["-m", "refine_mcp.server"],
        env={"OPENREFINE_URL": "http://127.0.0.1:9"},
    )
    async with Client(command) as session:
        tools = {t.name: t for t in (await session.list_tools()).tools}
        assert {"create_project", "replace_values", "undo", "export_recipe"} <= set(tools)
        assert all(t.description for t in tools.values())
        for t in tools.values():
            hints = t.annotations.model_dump(by_alias=True, exclude={"title"})
            assert all(isinstance(h, bool) for h in hints.values()), f"{t.name}: {hints}"
        result = await session.call_tool("list_projects", {})
    assert result.is_error
    assert "Is it running?" in result.content[0].text

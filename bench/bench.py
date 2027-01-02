"""Do typed tools help a model more than writing OpenRefine's operation JSON itself?

All variants get the same tools for reading data. They differ in how they edit:

typed     this server's editing tools
raw       one tool that accepts a list of operations as JSON, with one example
raw+docs  the same tool, with a correct example of every operation the tasks need

A run passes only if the final table is exactly right. Needs OpenRefine and an OpenAI-compatible
server with tool calling.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import time
from pathlib import Path

import httpx
from mcp import Client

from refine_mcp import operations as ops
from refine_mcp import server
from refine_mcp.client import RefineClient
from refine_mcp.operations import Filter, Replacement

READ_TOOLS = {"describe_project", "get_rows", "value_counts", "find_clusters", "get_history"}
HIDDEN = {"list_projects", "create_project", "export_data", "export_recipe", "apply_recipe"}
RAW_TOOL = {
    "type": "function",
    "function": {
        "name": "apply_operations",
        "description": "Apply operations to an OpenRefine project. operations is a JSON array in "
        "OpenRefine's operation history format (the format of Undo/Redo > Extract), for example "
        '[{"op": "core/column-rename", "oldColumnName": "a", "newColumnName": "b"}]',
        "parameters": {
            "type": "object",
            "properties": {
                "project": {"type": "integer"},
                "operations": {"type": "string", "description": "JSON array of operations"},
            },
            "required": ["project", "operations"],
        },
    },
}

_ONLY = [Filter(column="kind", condition="equals", value="x")]
# Built by the server's own code, so every example is known to work. The exception is removing
# duplicates: the server no longer uses this operation, but the published runs had it.
EXAMPLES = [
    ops.text_transform("name", "value.trim()"),
    ops.replace_text("name", "a", "b", regex=False, filters=_ONLY),
    ops.replace_values("name", [Replacement(from_values=["a", "A"], to_value="a")], None),
    ops.split_column("name", ",", regex=False, max_columns=0, keep_original=False),
    ops.rename_column("name 1", "first"),
    *ops.split_cells_into_rows(["id", "name"], "name", "|", fill_others=True),
    ops.remove_rows(_ONLY),
    {
        "op": "core/row-duplicate-removal",
        "engineConfig": ops.engine(),
        "criteria": ["name"],
    },
]
VARIANTS = ("typed", "raw", "raw+docs")


def raw_tool(documented: bool) -> dict:
    tool = json.loads(json.dumps(RAW_TOOL))
    if documented:
        tool["function"]["description"] += "\n\nExamples of operations:\n" + "\n".join(
            json.dumps(e) for e in EXAMPLES
        )
    return tool


# name, instruction, input CSV rows, expected rows (first row is the header)
TASKS = [
    (
        "merge spellings",
        "The city column has several spellings of the same cities. Make each city use its most "
        "common spelling.",
        ["id,city", "1,Stockholm", "2,stockholm", "3,Stockholm", "4,STOCKHOLM ", "5,Lund",
         "6,Lund", "7,lund", "8,Malmö"],
        [["id", "city"], ["1", "Stockholm"], ["2", "Stockholm"], ["3", "Stockholm"],
         ["4", "Stockholm"], ["5", "Lund"], ["6", "Lund"], ["7", "Lund"], ["8", "Malmö"]],
    ),
    (
        "conditional remove",
        "Remove every row where status is cancelled, in any letter case. Change nothing else.",
        ["id,status", "1,paid", "2,Cancelled", "3,open", "4,cancelled", "5,CANCELLED", "6,paid"],
        [["id", "status"], ["1", "paid"], ["3", "open"], ["6", "paid"]],
    ),
    (
        "split and rename",
        "Split the place column at the comma into two columns named city and country, without "
        "spaces around the values. The place column should be gone.",
        ["id,place", '1,"Lund, Sweden"', '2,"Oslo, Norway"', '3,"Turku, Finland"'],
        [["id", "city", "country"], ["1", "Lund", "Sweden"], ["2", "Oslo", "Norway"],
         ["3", "Turku", "Finland"]],
    ),
    (
        "cells to rows",
        "Each tag in the tags column should get its own row, with id and owner repeated on every "
        "row. Where owner is empty it must stay empty.",
        ["id,owner,tags", "1,Ada,red;blue", "2,,green;red", "3,Bo,blue"],
        [["id", "owner", "tags"], ["1", "Ada", "red"], ["1", "Ada", "blue"], ["2", "", "green"],
         ["2", "", "red"], ["3", "Bo", "blue"]],
    ),
    (
        "clean and dedupe",
        "Trim and lowercase the email column, then remove rows with duplicate emails, keeping the "
        "first of each.",
        ["id,email", "1,ada@x.se", "2, Ada@x.se", "3,bo@x.se", "4,BO@X.SE ", "5,cy@x.se"],
        [["id", "email"], ["1", "ada@x.se"], ["3", "bo@x.se"], ["5", "cy@x.se"]],
    ),
    (
        "filtered edit",
        "For rows where country is SE, remove every dash and space from the phone column. Leave "
        "the other rows exactly as they are.",
        ["id,country,phone", "1,SE,070-123 45 67", "2,NO,22-33 44", "3,SE,046-10 20 30"],
        [["id", "country", "phone"], ["1", "SE", "0701234567"], ["2", "NO", "22-33 44"],
         ["3", "SE", "046102030"]],
    ),
]  # fmt: skip

SYSTEM = (
    "You clean data in OpenRefine with the tools you have. The project id is {project}. Do exactly "
    "what is asked, check the result with get_rows, and answer 'done' when the data is right."
)


async def run(args, llm, session, api, variant, task) -> dict:
    name, instruction, rows, expected = task
    created = await session.call_tool(
        "create_project", {"name": f"bench {variant} {name}", "csv_text": "\n".join(rows) + "\n"}
    )
    project = created.structured_content["project"]
    tools = []
    for t in (await session.list_tools()).tools:
        if t.name in READ_TOOLS or (variant == "typed" and t.name not in HIDDEN):
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.input_schema,
                    },
                }
            )
    if variant != "typed":
        tools.append(raw_tool(documented=variant == "raw+docs"))
    allowed = {t["function"]["name"] for t in tools}
    messages = [
        {"role": "system", "content": SYSTEM.format(project=project)},
        {"role": "user", "content": instruction},
    ]
    out = {"variant": variant, "task": name, "calls": 0, "errors": 0, "tokens": 0, "trace": []}
    started = time.monotonic()
    try:
        for _ in range(args.max_turns):
            body = {
                "model": args.model,
                "messages": messages,
                "tools": tools,
                "max_tokens": 4000,
                "chat_template_kwargs": {"enable_thinking": args.think},
            }
            response = await llm.post("/chat/completions", json=body)
            response.raise_for_status()
            data = response.json()
            out["tokens"] += data.get("usage", {}).get("completion_tokens", 0)
            message = data["choices"][0]["message"]
            calls = message.get("tool_calls") or []
            messages.append(
                {"role": "assistant", "content": message.get("content") or "", "tool_calls": calls}
                if calls
                else {"role": "assistant", "content": message.get("content") or ""}
            )
            if not calls:
                break
            for call in calls:
                function = call["function"]
                text, failed = await execute(session, api, allowed, project, function)
                out["calls"] += 1
                out["errors"] += failed
                out["trace"].append([function["name"], function["arguments"], text[:300]])
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": text})
        else:
            out["stopped"] = "max turns"
    except (httpx.HTTPError, KeyError) as e:
        out["stopped"] = f"model server: {type(e).__name__} {e}"
    out["seconds"] = round(time.monotonic() - started, 1)
    actual = await table(api, project)
    out["passed"] = actual == expected
    if not out["passed"]:
        out["actual"] = actual
    await api.delete_project(project)
    return out


async def execute(session, api, allowed, project, function) -> tuple[str, bool]:
    name = function["name"]
    try:
        arguments = json.loads(function["arguments"] or "{}")
        if name not in allowed:
            return f"Unknown tool {name}", True
        if arguments.get("project") != project:
            return f"Wrong project id, use {project}", True
        if name == "apply_operations":
            operations = arguments["operations"]
            if isinstance(operations, str):
                operations = json.loads(operations)
            await api.apply(project, operations)
            return "ok", False
        result = await session.call_tool(name, arguments)
        return "\n".join(c.text for c in result.content), bool(result.is_error)
    except Exception as e:  # whatever goes wrong is feedback to the model
        return f"{type(e).__name__}: {e}", True


async def table(api: RefineClient, project: int) -> list[list[str]]:
    columns = await api.columns(project)
    data = await api.rows(project, limit=1000)
    result = [[c["name"] for c in columns]]
    for row in data["rows"]:
        cells = [
            row["cells"][c["cellIndex"]] if c["cellIndex"] < len(row["cells"]) else None
            for c in columns
        ]
        result.append(["" if c is None or c.get("v") is None else str(c["v"]) for c in cells])
    return result


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--llm", default="http://127.0.0.1:13305/v1", help="base URL")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--max-turns", type=int, default=12)
    parser.add_argument("--think", action="store_true", help="let the model reason first")
    parser.add_argument("--variants", nargs="+", choices=VARIANTS, default=VARIANTS)
    parser.add_argument("--task", help="run only this task")
    parser.add_argument("--out", type=Path, default=Path("bench/runs"))
    args = parser.parse_args()
    logging.getLogger("httpx").setLevel(logging.WARNING)
    api = RefineClient(os.environ.get("OPENREFINE_URL", "http://127.0.0.1:3333"))
    server._client = api
    args.out.mkdir(parents=True, exist_ok=True)
    file = args.out / f"{args.model}.{'-'.join(args.variants)}.jsonl"
    key = os.environ.get("LLM_API_KEY", "none")
    llm = httpx.AsyncClient(
        base_url=args.llm, timeout=600, headers={"Authorization": f"Bearer {key}"}
    )
    async with llm, Client(server.mcp) as session:
        with file.open("w") as f:
            for repeat in range(args.repeats):
                for task in TASKS:
                    if args.task and task[0] != args.task:
                        continue
                    for variant in args.variants:
                        result = await run(args, llm, session, api, variant, task)
                        f.write(json.dumps({"repeat": repeat, **result}, ensure_ascii=False) + "\n")
                        f.flush()
                        print(
                            "PASS" if result["passed"] else "fail",
                            f"{variant:8} {task[0]:18} calls={result['calls']}",
                            f"errors={result['errors']} {result['seconds']}s",
                            result.get("stopped", ""),
                            flush=True,
                        )
    await api.aclose()


if __name__ == "__main__":
    asyncio.run(main())

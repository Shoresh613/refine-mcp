"""Async client for the parts of OpenRefine's internal HTTP API that the server uses."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import httpx


class RefineError(Exception):
    """OpenRefine refused a request, or could not be reached."""


class RefineClient:
    def __init__(self, base_url: str = "http://127.0.0.1:3333", timeout: float = 120):
        self.base_url = base_url.rstrip("/")
        self._http = httpx.AsyncClient(base_url=self.base_url, timeout=timeout)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _send(self, method: str, command: str, **kwargs: Any) -> httpx.Response:
        try:
            response = await self._http.request(method, f"/command/core/{command}", **kwargs)
        except httpx.TimeoutException as e:
            raise RefineError(
                f"OpenRefine did not answer '{command}' in time. The step may still be running: "
                "check get_history before trying again."
            ) from e
        except httpx.HTTPError as e:
            raise RefineError(
                f"Cannot reach OpenRefine at {self.base_url}. Is it running? ({type(e).__name__})"
            ) from e
        if response.status_code >= 400:
            raise RefineError(f"OpenRefine answered HTTP {response.status_code} to '{command}'")
        return response

    @staticmethod
    def _json(response: httpx.Response, command: str) -> Any:
        try:
            data = response.json()
        except ValueError as e:
            raise RefineError(f"OpenRefine did not return JSON for '{command}'") from e
        # Errors arrive with HTTP 200 and a code in the body.
        if isinstance(data, dict) and (
            data.get("code") == "error" or data.get("status") == "error"
        ):
            message = data.get("message") or "unknown error"
            raise RefineError(re.sub(r"^(?:[a-z]\w*\.)+\w+(?:Exception|Error): ", "", message))
        return data

    async def _token(self) -> str:
        response = await self._send("GET", "get-csrf-token")
        return self._json(response, "get-csrf-token")["token"]

    async def get(self, command: str, **params: Any) -> Any:
        return self._json(await self._send("GET", command, params=params), command)

    async def post(self, command: str, **data: Any) -> Any:
        data["csrf_token"] = await self._token()
        return self._json(await self._send("POST", command, data=data), command)

    async def _upload(
        self, command: str, filename: str, content: bytes, fields: dict[str, str]
    ) -> int:
        response = await self._send(
            "POST",
            command,
            params={"csrf_token": await self._token()},
            files={"project-file": (filename, content)},
            data=fields,
        )
        match = re.search(r"project=(\d+)", response.headers.get("location", ""))
        if not match:
            raise RefineError(f"OpenRefine could not import '{filename}'")
        return int(match.group(1))

    # Projects

    async def list_projects(self) -> dict[int, dict[str, Any]]:
        data = await self.get("get-all-project-metadata")
        return {int(k): v for k, v in data["projects"].items()}

    async def create_project(
        self, filename: str, content: bytes, name: str, fmt: str, options: dict
    ) -> int:
        fields = {"project-name": name, "format": fmt, "options": json.dumps(options)}
        return await self._upload("create-project-from-upload", filename, content, fields)

    async def clone_project(self, project: int, name: str) -> int:
        response = await self._send(
            "POST",
            "export-project",
            data={"project": project, "csrf_token": await self._token()},
        )
        if not response.content.startswith(b"\x1f\x8b"):
            raise RefineError("OpenRefine could not copy the project for a preview")
        return await self._upload(
            "import-project", "project.tar.gz", response.content, {"project-name": name}
        )

    async def delete_project(self, project: int) -> None:
        await self.post("delete-project", project=project)

    async def columns(self, project: int) -> list[dict[str, Any]]:
        models = await self.get("get-models", project=project)
        return models["columnModel"]["columns"]

    # Reading

    async def rows(
        self, project: int, engine: dict | None = None, start: int = 0, limit: int = 20
    ) -> dict[str, Any]:
        return await self.post(
            "get-rows",
            project=project,
            engine=json.dumps(engine or {"facets": [], "mode": "row-based"}),
            start=start,
            limit=limit,
        )

    async def facets(self, project: int, engine: dict) -> list[dict[str, Any]]:
        data = await self.post("compute-facets", project=project, engine=json.dumps(engine))
        return data["facets"]

    async def clusters(self, project: int, engine: dict, clusterer: dict) -> list[list[dict]]:
        return await self.post(
            "compute-clusters",
            project=project,
            engine=json.dumps(engine),
            clusterer=json.dumps(clusterer),
        )

    async def preview_expression(
        self, project: int, cell_index: int, expression: str, rows: list[int]
    ) -> list[Any]:
        data = await self.post(
            "preview-expression",
            project=project,
            cellIndex=cell_index,
            expression=expression,
            rowIndices=json.dumps(rows),
        )
        return data["results"]

    async def source_separator(self, project: int) -> str | None:
        """The column separator of the file the project was created from, if it had one."""
        metadata = await self.get("get-project-metadata", project=project)
        sources = metadata.get("importOptionMetadata") or [{}]
        return sources[0].get("separator")

    async def export(self, project: int, fmt: str, separator: str | None = None) -> bytes:
        data = {"project": project, "format": fmt, "csrf_token": await self._token()}
        if separator:
            data["options"] = json.dumps({"separator": separator})
        response = await self._send(
            "POST",
            f"export-rows/export.{fmt}",
            data=data,
        )
        return response.content

    # Changing

    async def apply(self, project: int, operations: list[dict]) -> None:
        data = await self.post(
            "apply-operations", project=project, operations=json.dumps(operations)
        )
        if data.get("code") == "pending":
            await self._wait(project)
        elif data.get("code") != "ok":
            raise RefineError(f"OpenRefine rejected the steps: {json.dumps(data)[:500]}")

    async def _wait(self, project: int, seconds: float = 300) -> None:
        deadline = asyncio.get_running_loop().time() + seconds
        while (await self.get("get-processes", project=project)).get("processes"):
            if asyncio.get_running_loop().time() > deadline:
                raise RefineError("The step is still running in OpenRefine; check get_history")
            await asyncio.sleep(0.3)

    async def history(self, project: int) -> dict[str, list[dict[str, Any]]]:
        return await self.get("get-history", project=project)

    async def go_to(self, project: int, entry_id: int) -> None:
        await self.post("undo-redo", project=project, lastDoneID=entry_id)
        await self._wait(project)

    async def recipe(self, project: int) -> list[dict[str, Any]]:
        data = await self.get("get-operations", project=project)
        return data["entries"]

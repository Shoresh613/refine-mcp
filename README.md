# refine-mcp

<!-- mcp-name: io.github.Shoresh613/refine-mcp -->

[![CI](https://github.com/Shoresh613/refine-mcp/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Shoresh613/refine-mcp/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/refine-mcp)](https://pypi.org/project/refine-mcp/)

An [MCP](https://modelcontextprotocol.io) server that lets AI agents clean data in
[OpenRefine](https://openrefine.org), through steps you can preview, inspect and undo.

OpenRefine records every change as a step in the project's history. That makes it a good place for
an agent to work: you can open the project in your browser, see exactly what was done, and roll it
back. This server gives the agent specific tools such as `replace_values` and `split_column`, so it
does not have to write OpenRefine's operation JSON itself.

![A customer list before and after cleaning. Seven rows with stray spaces, different spellings of Göteborg and Malmö, and duplicates become five clean rows with separate city and country columns. Below, the steps OpenRefine recorded for each tool.](https://raw.githubusercontent.com/Shoresh613/refine-mcp/main/docs/demo.png)

*A small made-up file, cleaned with five calls to this server's editing tools. The dots mark stray
spaces. The step descriptions are OpenRefine's own.*

> Early version. Tested with OpenRefine 3.10.1 on Linux. Not affiliated with the OpenRefine project.

## Does it help?

A small benchmark gives a model six cleaning tasks, three times each. All variants read data with the
same tools and differ only in how they edit. A run passes if the final table is exactly right within
12 turns. This is Qwen3.6-35B-A3B running locally, with thinking turned off:

| Task | typed | raw | raw+docs |
|---|---|---|---|
| merge spellings | 3/3 | 0/3 | 3/3 |
| conditional remove | 3/3 | 0/3 | 3/3 |
| split and rename | 3/3 | 0/3 | 3/3 |
| cells to rows | 3/3 | 0/3 | 2/3 |
| clean and dedupe | 2/3 | 0/3 | 1/3 |
| filtered edit | 3/3 | 0/3 | 2/3 |
| **All** | 17/18 | 0/18 | 14/18 |
| Calls per run | 5.2 | 12.0 | 8.2 |
| Failed calls per run | 0.1 | 8.4 | 2.9 |

- **typed**: this server's tools.
- **raw**: one tool that takes operation JSON, with a single example.
- **raw+docs**: the same tool, plus a working example of every operation the tasks need.

Without documentation, the model guessed operation names and never got there. Good examples fixed
most of that. The typed tools passed slightly more runs than the documented JSON, but 17 against 14
of 18 is too small a difference to be sure of. The clearer gain is fewer failed calls.

This is one model and six tasks written by the author of the server. The one typed failure led to a
better hint in `remove_duplicate_rows`, added after these runs. Every run is in
[bench/results](https://github.com/Shoresh613/refine-mcp/tree/main/bench/results).

## Install

You need [uv](https://docs.astral.sh/uv/) and a running OpenRefine. Add this to your MCP client's
configuration:

```json
{
  "mcpServers": {
    "openrefine": {
      "command": "uvx",
      "args": ["refine-mcp"],
      "env": { "REFINE_MCP_DIR": "/path/to/your/data" }
    }
  }
}
```

In Claude Code:

```sh
claude mcp add openrefine -e REFINE_MCP_DIR=/path/to/your/data -- uvx refine-mcp
```

| Variable | Default | Meaning |
|---|---|---|
| `REFINE_MCP_DIR` | working directory | The only folder files are read from and written to |
| `OPENREFINE_URL` | `http://127.0.0.1:3333` | Where OpenRefine runs |

Then ask for something like: *"Create a project from customers.csv, merge the different spellings in
the city column, and export the result as customers-clean.csv."*

## Tools

| | |
|---|---|
| **Projects** | `list_projects`, `create_project`, `describe_project`, `get_rows` |
| **Find problems** | `value_counts`, `find_clusters` |
| **Edit cells** | `clean_text`, `replace_text`, `replace_values`, `transform_with_expression`, `fill_down` |
| **Edit columns** | `add_column`, `rename_column`, `remove_columns`, `split_column` |
| **Edit rows** | `split_cells_into_rows`, `remove_rows`, `remove_duplicate_rows` |
| **History** | `get_history`, `undo`, `redo`, `export_recipe`, `apply_recipe` |
| **Output** | `export_data` |

- **Preview.** Most editing tools take `preview: true`. The step runs on a temporary copy of the
  project, which is then deleted, so the preview shows what really happens. On big projects the copy
  takes time.
- **Feedback.** Every edit returns what OpenRefine did, with up to five before/after examples.
  `remove_duplicate_rows` shows removed rows, and what the kept row has instead.
- **Exact duplicates.** OpenRefine 3.10.1's own duplicate removal compares hashes, so it can also
  remove rows that are different, such as `Aa` and `BB`. This server compares the values.
- **No silent guesses.** Ambiguous dates such as 03/04/2026 are refused until the order is given, and
  a file in the wrong encoding is an error instead of broken letters. Cells that could not be
  converted, and values that were not found, are listed in the answer.
- **Short answers.** Long cell values are shortened so that they do not fill the model's context.
  `get_rows` can show them in full, or only some columns.
- **Export.** CSV files keep the separator of the imported file unless you ask for another. CSV and
  TSV are written by the server itself, so spaces and line breaks at cell edges are kept (OpenRefine
  3.10.1's own exporter removes them, [issue 7770](https://github.com/OpenRefine/OpenRefine/issues/7770)).
- **Recipes.** `export_recipe` returns the steps as OpenRefine JSON. Replay them on next month's file
  with `apply_recipe`, or in OpenRefine itself.

## Safety

- Only GREL expressions are accepted. OpenRefine also runs Jython and Clojure, which would let a
  model execute arbitrary code on your machine.
- `apply_recipe` refuses operations that reach outside the project: fetching URLs, reconciliation and
  Wikibase edits.
- Files stay inside `REFINE_MCP_DIR`, and existing files are never overwritten.
- `remove_rows` requires a filter, and unknown column names are errors. OpenRefine itself ignores a
  filter on an unknown column when reading rows, and returns all of them.
- There is no tool for deleting projects. Do that in OpenRefine.

Cell contents are sent to the model you use. Keep that in mind with personal data.

## Not supported yet

Reconciliation, transposing, sorting, record mode, and import formats other than CSV, TSV and XLSX.

## Development

```sh
docker compose up -d --build --wait     # OpenRefine 3.10.1 on localhost:3333
OPENREFINE_TEST_URL=http://127.0.0.1:3333 uv run pytest
```

Without `OPENREFINE_TEST_URL`, only the tests that need no OpenRefine run. The integration tests
create their own projects and delete them afterwards.

To repeat the benchmark with any OpenAI-compatible server that supports tool calling:

```sh
uv run python bench/bench.py --model MODEL --llm http://127.0.0.1:8080/v1
uv run python bench/report.py bench/runs
```

## Related

[openrefine_mcp](https://github.com/FiquemSabendo/openrefine_mcp) by Fiquem Sabendo was the first MCP
server for OpenRefine. It is smaller and passes operation JSON straight through. The idea was
discussed in [this forum thread](https://forum.openrefine.org/t/should-we-develop-a-mcp-server-for-openrefine/2228).

## License

MIT

"""Every tool, called over MCP against a real OpenRefine."""

import csv

import pytest

from refine_mcp import operations as ops
from refine_mcp import server

pytestmark = [pytest.mark.integration, pytest.mark.anyio]


async def test_import_keeps_text_and_describes_columns(refine):
    info = await refine("describe_project")
    assert info["rows"] == 5
    columns = {c["name"]: c for c in info["columns"]}
    assert columns["id"]["samples"][0] == "007"
    assert columns["id"]["types"] == ["str"]
    assert columns["name"]["blank"] == 2
    listed = await refine.raw("list_projects")
    assert any(p["project"] == refine.project for p in listed.structured_content["result"])


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        ({"column": "city", "condition": "equals", "value": "Göteborg"}, 2),
        ({"column": "city", "condition": "equals", "value": "Göteborg", "negate": True}, 3),
        ({"column": "name", "condition": "equals", "value": 'Grace "G" Hopper'}, 1),
        ({"column": "name", "condition": "is_blank"}, 2),
        ({"column": "name", "condition": "is_blank", "negate": True}, 3),
        ({"column": "city", "condition": "contains", "value": "BORG"}, 3),
        ({"column": "city", "condition": "matches_regex", "value": "^L.nd$"}, 2),
        ({"column": "amount", "condition": "greater_than", "value": 15}, 3),
        ({"column": "amount", "condition": "greater_than", "value": 15, "negate": True}, 1),
        ({"column": "amount", "condition": "less_than", "value": 15}, 1),
    ],
)
async def test_filters(refine, condition, expected):
    assert (await refine("get_rows", filters=[condition]))["matching"] == expected


async def test_numeric_and_equals_filters_work_on_number_cells(refine):
    await refine("clean_text", column="amount", action="to_number")
    assert await refine.column("amount") == [10, 20, "x", 40, 40]
    big = [{"column": "amount", "condition": "greater_than", "value": 15}]
    same = [{"column": "amount", "condition": "equals", "value": "40"}]
    assert (await refine("get_rows", filters=big))["matching"] == 3
    assert (await refine("get_rows", filters=same))["matching"] == 2


async def test_misspelled_filter_column_is_an_error_not_every_row(refine):
    bad = [{"column": "citty", "condition": "equals", "value": "Lund"}]
    for tool in ("get_rows", "remove_rows"):
        message = await refine.fails(tool, filters=bad)
        assert "No column 'citty'" in message and "city" in message
    assert (await refine("get_rows"))["total"] == 5


async def test_bad_regex_is_an_error_and_changes_nothing(refine):
    bad = [{"column": "city", "condition": "matches_regex", "value": "("}]
    await refine.fails("get_rows", filters=bad)
    await refine.fails("remove_rows", filters=bad)
    await refine.fails("replace_text", column="city", find="(", replace_with="", regex=True)
    assert (await refine("get_history"))["done"] == []


async def test_long_values_are_shortened_unless_asked_for(refine, tmp_path):
    long = "x" * 5000
    (tmp_path / "long.csv").write_text("id,text\n" + "".join(f"{i},{long}{i}\n" for i in range(60)))
    made = await refine.raw("create_project", name="long", path="long.csv")
    assert len(made.content[0].text) < 5000
    refine.project = made.structured_content["project"]
    row = (await refine("get_rows", limit=1))["rows"][0]
    assert row["text"].endswith("... [4801 more characters]")
    assert (await refine("get_rows", limit=1, columns=["id"]))["rows"] == [{"row": 0, "id": "0"}]

    seen, start = [], 0
    while len(seen) < 60:
        part = await refine("get_rows", limit=200, start=start, full_text=True)
        seen += [r["text"] for r in part["rows"]]
        assert ("note" in part) == (len(seen) < 60)
        start = len(seen)
    assert seen == [f"{long}{i}" for i in range(60)]
    result = await refine("clean_text", column="text", action="uppercase")
    assert len(str(result)) < 5000


async def test_clusters_inside_larger_clusters_are_left_out(refine):
    names = ["Chicago", "CHICAGO", "CChicago", "Chicagoo", "Chcago", "Boston"]
    made = await refine.raw("create_project", name="c", csv_text="city\n" + "\n".join(names) + "\n")
    refine.project = made.structured_content["project"]
    found = await refine("find_clusters", column="city", method="edit_distance")
    sets = [{v["value"] for v in c} for c in found["clusters"]]
    assert sets and not any(a <= b for a in sets for b in sets if a is not b)


async def test_find_and_merge_clusters(refine):
    found = await refine("find_clusters", column="city")
    values = {v["value"] for v in found["clusters"][0]}
    assert values == {"Göteborg", "goteborg "}
    result = await refine(
        "replace_values",
        column="city",
        replacements=[{"from_values": ["goteborg "], "to_value": "Göteborg"}],
    )
    assert result["examples"] == [{"row": 1, "city": {"before": "goteborg ", "after": "Göteborg"}}]
    counts = await refine("value_counts", column="city")
    assert counts["values"] == [
        {"value": "Göteborg", "count": 3},
        {"value": "Lund", "count": 2},
    ]


async def test_same_value_in_two_replacements_is_refused(refine):
    twice = [{"from_values": ["Lund"], "to_value": v} for v in ("A", "B")]
    assert "twice" in await refine.fails("replace_values", column="city", replacements=twice)


async def test_preview_shows_the_change_without_making_it(refine):
    before = await refine("get_rows")
    result = await refine("clean_text", column="city", action="uppercase", preview=True)
    assert "unchanged" in result["status"]
    assert result["examples"][0]["city"]["after"] == "GÖTEBORG"
    assert await refine("get_rows") == before
    assert (await refine("get_history"))["done"] == []
    listed = (await refine.raw("list_projects")).structured_content["result"]
    assert not [p for p in listed if "preview" in p["name"]], "the copy must be deleted"


async def test_failed_preview_also_deletes_its_copy(refine):
    await refine.fails(
        "transform_with_expression", column="city", expression="value.nope((", preview=True
    )
    listed = (await refine.raw("list_projects")).structured_content["result"]
    assert not [p for p in listed if "preview" in p["name"]]


async def test_text_tools(refine):
    await refine("clean_text", column="name", action="collapse_whitespace")
    await refine("replace_text", column="name", find='"G" ', replace_with="")
    await refine("replace_text", column="name", find="^A(d|l)", replace_with="E$1", regex=True)
    names = await refine.column("name")
    assert names == ["Eda Lovelace", "Elan Turing", "Grace Hopper", None, None]


async def test_filtered_change_leaves_other_rows(refine):
    only = [{"column": "id", "condition": "equals", "value": "2"}]
    await refine("clean_text", column="name", action="uppercase", filters=only)
    assert (await refine.column("name"))[:2] == ["Ada  Lovelace", "ALAN TURING"]


async def test_columns(refine):
    await refine(
        "add_column", new_column="label", based_on="id", expression="value + cells['city'].value"
    )
    await refine("rename_column", column="label", new_name="key")
    info = await refine("describe_project")
    assert [c["name"] for c in info["columns"]] == ["id", "key", "name", "city", "amount", "tags"]
    assert (await refine.column("key"))[0] == "007Göteborg"
    result = await refine("remove_columns", columns=["key", "tags"])
    assert result["columns"]["after"] == ["id", "name", "city", "amount"]


async def test_split_column_with_names(refine):
    wrong = await refine.fails("split_column", column="tags", separator=";", new_names=["t1", "t2"])
    assert "gives 3 columns" in wrong
    assert (await refine("get_history"))["done"] == []
    await refine("split_column", column="tags", separator=";", new_names=["t1", "t2", "t3"])
    row = (await refine("get_rows"))["rows"][3]
    assert (row["t1"], row["t2"], row["t3"]) == ("d", "e", "f")


async def test_split_cells_into_rows_does_not_leak_between_rows(refine):
    result = await refine("split_cells_into_rows", column="tags", separator=";")
    assert result["rows"] == {"before": 5, "after": 10}
    rows = (await refine("get_rows"))["rows"]
    assert [r["tags"] for r in rows] == ["a", "b", "c", None, "d", "e", "f", "d", "e", "f"]
    assert [r["id"] for r in rows] == ["007", "007", "2", "3", "4", "4", "4", "4", "4", "4"]
    # The names were blank from the start and must not be filled from the row above.
    assert [r["name"] for r in rows][4:] == [None] * 6
    assert set(rows[0]) == {"row", "id", "name", "city", "amount", "tags"}


async def test_split_first_column_into_rows(refine):
    await refine("transform_with_expression", column="id", expression="value + ';z'")
    await refine("split_cells_into_rows", column="id", separator=";")
    assert (await refine.column("id"))[:4] == ["007", "z", "2", "z"]
    assert (await refine.column("city"))[:2] == ["Göteborg", "Göteborg"]


async def test_fill_down(refine):
    await refine("fill_down", column="name")
    assert (await refine.column("name"))[2:] == ['Grace "G" Hopper'] * 3


async def test_remove_rows_and_duplicates(refine):
    assert (await refine("remove_duplicate_rows"))["rows"] == {"before": 5, "after": 4}
    assert "pass columns" in (await refine("remove_duplicate_rows"))["note"]
    blank = [{"column": "name", "condition": "is_blank"}]
    assert (await refine("remove_rows", filters=blank))["rows"] == {"before": 4, "after": 3}
    await refine("remove_duplicate_rows", columns=["city"])
    assert await refine.column("id") == ["007", "2"]


async def test_undo_and_redo(refine):
    original = await refine("get_rows")
    await refine("clean_text", column="city", action="uppercase")
    await refine("clean_text", column="city", action="trim")
    changed = await refine("get_rows")
    assert len((await refine("undo", steps=2))["undone"]) == 2
    assert await refine("get_rows") == original
    assert len((await refine("redo", steps=2))["done"]) == 2
    assert await refine("get_rows") == changed
    assert "Only 2 steps" in await refine.fails("undo", steps=3)


async def test_recipe_replays_on_another_project(refine):
    await refine("clean_text", column="city", action="trim")
    await refine("split_cells_into_rows", column="tags", separator=";")
    expected = await refine("get_rows")
    recipe = await refine("export_recipe")
    assert "not_replayable" not in recipe
    await refine("undo", steps=len((await refine("get_history"))["done"]))
    await refine("apply_recipe", operations=recipe["operations"])
    assert await refine("get_rows") == expected


async def test_code_in_recipes_and_expressions_is_refused(refine):
    code = "jython:import os; return os.getcwd()"
    assert "GREL" in await refine.fails("transform_with_expression", column="city", expression=code)
    step = {"op": "core/text-transform", "columnName": "city", "expression": code}
    assert "GREL" in await refine.fails("apply_recipe", operations=[step])


async def test_export_files(refine, tmp_path):
    for name in ("out.csv", "out.tsv", "out.xlsx"):
        await refine("export_data", path=name)
    assert (tmp_path / "out.csv").read_text().startswith("id,name,city,amount,tags\n007,")
    assert (tmp_path / "out.xlsx").read_bytes().startswith(b"PK")
    await refine.fails("export_data", path="out.csv")
    assert "outside" in await refine.fails("export_data", path="../out.csv")
    assert "outside" in await refine.fails("export_data", path="/tmp/x.csv")


async def test_csv_export_follows_the_imported_separator(refine, tmp_path):
    original = 'id;pris;taggar\n1;1,5;"a;b"\n'
    (tmp_path / "sv.csv").write_text(original)
    made = await refine.raw("create_project", name="sv", path="sv.csv")
    refine.project = made.structured_content["project"]
    assert (await refine("export_data", path="same.csv"))["separator"] == ";"
    assert (tmp_path / "same.csv").read_text() == original
    await refine("export_data", path="comma.csv", separator=",")
    assert (tmp_path / "comma.csv").read_text() == 'id,pris,taggar\n1,"1,5",a;b\n'
    await refine("export_data", path="tabs.tsv")
    assert (tmp_path / "tabs.tsv").read_text() == "id\tpris\ttaggar\n1\t1,5\ta;b\n"
    assert "only be chosen" in await refine.fails("export_data", path="x.xlsx", separator=";")


async def test_export_keeps_spaces_and_line_breaks_at_cell_edges(refine, tmp_path):
    data = 'id,note\n1,"  padded text  "\n2,"line one\nline two"\n'
    (tmp_path / "padded.csv").write_text(data)
    made = await refine.raw("create_project", name="padded", path="padded.csv")
    assert not made.is_error, made.content
    refine.project = made.structured_content["project"]
    await refine("export_data", path="out.csv")
    await refine("export_data", path="out.tsv")
    expected = [["id", "note"], ["1", "  padded text  "], ["2", "line one\nline two"]]
    for name, delimiter in (("out.csv", ","), ("out.tsv", "\t")):
        with open(tmp_path / name, newline="", encoding="utf-8") as f:
            assert list(csv.reader(f, delimiter=delimiter)) == expected


async def test_csv_export_keeps_the_projects_column_order(refine, tmp_path):
    csv_text = 'id,place,amount\n1,"Lund, Sweden",10\n'
    made = await refine.raw("create_project", name="order", csv_text=csv_text)
    refine.project = made.structured_content["project"]
    await refine("split_column", column="place", separator=", ", new_names=["city", "country"])
    await refine("clean_text", column="amount", action="to_number")
    await refine(
        "add_column", new_column="big", based_on="id", expression="cells['amount'].value > 5"
    )
    await refine("export_data", path="order.csv")
    expected = "id,big,city,country,amount\n1,true,Lund,Sweden,10\n"
    assert (tmp_path / "order.csv").read_text() == expected
    assert (await server.client().export(refine.project, "csv")).decode() == expected


async def test_import_files(refine, tmp_path):
    await refine("export_data", path="in.xlsx")
    made = await refine.raw("create_project", name="x", path="in.xlsx")
    assert not made.is_error, made.content
    assert made.structured_content["rows"] == 5
    (tmp_path / "sv.csv").write_bytes("namn;pris\nÅsa;1,5\n".encode("latin-1"))
    made = await refine.raw("create_project", name="sv", path="sv.csv", encoding="ISO-8859-1")
    samples = {c["name"]: c["samples"] for c in made.structured_content["columns"]}
    assert samples == {"namn": ["Åsa"], "pris": ["1,5"]}
    refused = await refine.raw("create_project", name="x", path="../secret.csv")
    assert refused.is_error and "outside" in refused.content[0].text


async def test_unknown_project_is_a_readable_error(refine):
    assert "project" in (await refine.fails("get_rows", project=1)).lower()


async def make(refine, values):
    """A project with one column, v."""
    text = "v\n" + "".join(f'"{v}"\n' for v in values)
    made = await refine.raw("create_project", name="v", csv_text=text)
    refine.project = made.structured_content["project"]


async def test_ambiguous_dates_need_an_order(refine):
    await make(refine, ["03/04/2026", "31/12/2026"])
    message = await refine.fails("clean_text", column="v", action="to_date")
    assert "'03/04/2026'" in message and "suggests dmy" in message
    assert (await refine("get_history"))["done"] == []
    result = await refine("clean_text", column="v", action="to_date", date_order="dmy")
    assert "not_converted" not in result
    assert await refine.column("v") == ["2026-04-03T00:00:00Z", "2026-12-31T00:00:00Z"]


async def test_only_real_dates_are_converted(refine):
    good = {
        "3.4.2026": "2026-03-04T00:00:00Z",
        "2026-1-2": "2026-01-02T00:00:00Z",
        "April 3, 2026": "2026-04-03T00:00:00Z",
        "03/04/2026 10:30": "2026-03-04T10:30:00Z",
    }
    # OpenRefine alone reads these as 2 March, July 2028, year 345 and 23:30 UTC.
    bad = ["02/30/2026", "31/12/2026", "12,345,6", "2026-01-02T23:30:00+02:00"]
    await make(refine, [*good, *bad])
    result = await refine("clean_text", column="v", action="to_date", date_order="mdy")
    assert await refine.column("v") == [*good.values(), *bad]
    assert result["not_converted"] == {"cells": 4, "samples": bad}


async def test_numbers_that_are_not_converted_are_reported(refine):
    await make(refine, ["1 234,50", "12.5", "n/a", "1.234,5", "-7"])
    result = await refine("clean_text", column="v", action="to_number", preview=True)
    assert result["not_converted"]["cells"] == 3
    assert "decimal_comma" in result["not_converted"]["hint"]
    result = await refine("clean_text", column="v", action="to_number", decimal_comma=True)
    assert result["not_converted"] == {"cells": 2, "samples": ["12.5", "n/a"]}
    assert await refine.column("v") == [1234.5, "12.5", "n/a", 1234.5, -7]


async def test_report_covers_only_the_filtered_rows(refine):
    only = [{"column": "amount", "condition": "contains", "value": "0"}]
    result = await refine("clean_text", column="amount", action="to_number", filters=only)
    assert "not_converted" not in result


async def test_options_for_another_action_are_refused(refine):
    for option in ({"decimal_comma": True}, {"date_order": "dmy"}):
        message = await refine.fails("clean_text", column="city", action="trim", **option)
        assert "only for" in message


async def test_values_to_replace_that_do_not_exist_are_reported(refine):
    change = [{"from_values": ["goteborg ", "Gotebrg"], "to_value": "Göteborg"}]
    result = await refine("replace_values", column="city", replacements=change)
    assert result["values_not_found"] == ["Gotebrg"]
    assert result["examples"]


@pytest.mark.parametrize("preview", [True, False])
async def test_changes_far_down_are_shown(refine, preview):
    await make(refine, [*["a"] * 8000, "b "])
    await refine("replace_text", column="v", find="a", replace_with="c")
    result = await refine("clean_text", column="v", action="trim", preview=preview)
    assert result["examples"] == [{"row": 8000, "v": {"before": "b ", "after": "b"}}]
    assert "note" not in result
    again = await refine("clean_text", column="v", action="uppercase", preview=True)
    assert len(again["examples"]) == 5
    listed = (await refine.raw("list_projects")).structured_content["result"]
    assert not [p for p in listed if p["name"].startswith("refine-mcp")]
    assert len((await refine("get_history"))["done"]) == (1 if preview else 2)


async def test_change_without_effect_says_so(refine):
    result = await refine("clean_text", column="tags", action="trim")
    assert result["note"] == "No cell was changed."


async def test_wrong_encoding_is_an_error_that_suggests_another(refine, tmp_path):
    (tmp_path / "win.csv").write_bytes("namn\nGöteborg – Åsa\n".encode("cp1252"))
    failed = await refine.raw("create_project", name="w", path="win.csv")
    assert failed.is_error and "encoding='cp1252'" in failed.content[0].text
    made = await refine.raw("create_project", name="w", path="win.csv", encoding="cp1252")
    assert made.structured_content["columns"][0]["samples"] == ["Göteborg – Åsa"]
    (tmp_path / "u16.csv").write_bytes("a;b\nÅ;1\n".encode("utf-16"))
    failed = await refine.raw("create_project", name="u", path="u16.csv")
    assert failed.is_error and "encoding='UTF-16'" in failed.content[0].text
    made = await refine.raw("create_project", name="u", path="u16.csv", encoding="UTF-16")
    assert [c["name"] for c in made.structured_content["columns"]] == ["a", "b"]
    failed = await refine.raw("create_project", name="u", path="u16.csv", encoding="nope")
    assert failed.is_error and "Unknown encoding" in failed.content[0].text


async def test_own_expressions_with_to_date_are_warned_about(refine):
    await make(refine, ["30/02/2026"])
    add = {"new_column": "d", "based_on": "v", "preview": True}
    for expression in ("value.toDate()", "toDate (value, 'dd/MM/yyyy')"):
        changed = await refine(
            "transform_with_expression", column="v", expression=expression, preview=True
        )
        added = await refine("add_column", expression=expression, **add)
        assert changed["warning"] == added["warning"] == server.TO_DATE_WARNING


async def test_working_with_converted_dates_gives_no_warning(refine):
    await make(refine, ["31/12/2026"])
    converted = await refine("clean_text", column="v", action="to_date")
    year = "value.datePart('year')"
    added = await refine("add_column", new_column="year", based_on="v", expression=year)
    assert "warning" not in converted and "warning" not in added
    assert await refine.column("year") == [2026]
    recipe = (await refine("export_recipe"))["operations"]
    await make(refine, ["30/11/2026"])
    replayed = await refine("apply_recipe", operations=recipe)
    assert "warning" not in replayed
    assert await refine.column("year") == [2026]


async def test_removed_duplicates_are_shown_with_the_row_that_was_kept(refine):
    text = "mail,phone\na@x,1\nb@x,2\na@x,\nb@x,2\na@x,9\n"
    made = await refine.raw("create_project", name="dup", csv_text=text)
    refine.project = made.structured_content["project"]
    expected = [
        {
            "removed": {"row": 2, "mail": "a@x", "phone": None},
            "kept_row": 0,
            "kept_has_instead": {"phone": "1"},
        },
        {"removed": {"row": 3, "mail": "b@x", "phone": "2"}, "kept_row": 1},
        {
            "removed": {"row": 4, "mail": "a@x", "phone": "9"},
            "kept_row": 0,
            "kept_has_instead": {"phone": "1"},
        },
    ]
    for preview in (True, False):
        result = await refine("remove_duplicate_rows", columns=["mail"], preview=preview)
        assert result["rows"] == {"before": 5, "after": 2}
        assert result["removed_rows"] == expected
    again = await refine("remove_duplicate_rows", columns=["mail"])
    assert "removed_rows" not in again


async def test_duplicates_on_blank_and_number_cells_are_matched(refine):
    await make(refine, ["1", "x", "01", "x", "1.0"])
    await refine("add_column", new_column="empty", based_on="v", expression="null")
    only = [{"column": "v", "condition": "equals", "value": "x", "negate": True}]
    await refine("clean_text", column="v", action="to_number", filters=only)
    removed = (await refine("remove_duplicate_rows"))["removed_rows"]
    assert all("kept_row" in r for r in removed)
    assert 3 in [r["removed"]["row"] for r in removed]


@pytest.mark.parametrize("preview", [True, False])
async def test_removed_duplicates_far_down_are_shown(refine, preview):
    await make(refine, [*range(8000), 7000, 3])
    result = await refine("remove_duplicate_rows", preview=preview)
    assert result["removed_rows"] == [
        {"removed": {"row": 8000, "v": "7000"}, "kept_row": 7000},
        {"removed": {"row": 8001, "v": "3"}, "kept_row": 3},
    ]
    assert (await refine("get_rows"))["total"] == (8002 if preview else 8000)
    listed = (await refine.raw("list_projects")).structured_content["result"]
    assert not [p for p in listed if p["name"].startswith("refine-mcp")]


async def test_different_rows_with_the_same_hash_are_kept(refine):
    """OpenRefine's own operation treats these as duplicates, since Java gives them one hash."""
    await make(refine, ["AaAa", "BBBB", "AaBB", "AaAa"])
    result = await refine("remove_duplicate_rows")
    assert result["removed_rows"] == [{"removed": {"row": 3, "v": "AaAa"}, "kept_row": 0}]
    assert await refine.column("v") == ["AaAa", "BBBB", "AaBB"]


async def test_duplicates_can_be_removed_again_undone_and_replayed(refine):
    text = 'refine-mcp key,b"]\nx,1\ny,1\nx,2\nx,1\n'
    made = await refine.raw("create_project", name="k", csv_text=text)
    refine.project = made.structured_content["project"]
    before = await refine("get_rows")
    first = await refine("remove_duplicate_rows")
    assert first["rows"] == {"before": 4, "after": 3}
    second = await refine("remove_duplicate_rows", columns=["refine-mcp key"])
    assert [r["kept_row"] for r in second["removed_rows"]] == [0]
    after = await refine("get_rows")
    recipe = (await refine("export_recipe"))["operations"]
    assert first["to_undo"] == f"undo with steps={len(first['steps'])}"
    await refine("undo", steps=len(first["steps"]) + len(second["steps"]))
    assert await refine("get_rows") == before
    await refine("apply_recipe", operations=recipe)
    assert await refine("get_rows") == after


async def test_rows_with_error_cells_are_not_taken_for_duplicates(refine):
    await make(refine, ["a", "b", "b"])
    step = ops.text_transform(
        "v", "if(value == 'b', value.toDate(), value)", on_error="store-error"
    )
    await server.client().apply(refine.project, [step])
    assert isinstance((await refine.column("v"))[1], dict)
    result = await refine("remove_duplicate_rows")
    assert "rows" not in result and len(await refine.column("v")) == 3

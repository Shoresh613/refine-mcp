import pytest
from pydantic import ValidationError

from refine_mcp import operations as ops
from refine_mcp.operations import Filter


def test_no_filters_selects_everything():
    assert ops.engine() == {"facets": [], "mode": "row-based"}


@pytest.mark.parametrize("condition", ["equals", "contains", "matches_regex", "greater_than"])
def test_filter_without_value_is_refused(condition):
    with pytest.raises(ValueError, match="needs a value"):
        ops.engine([Filter(column="a", condition=condition)])


def test_numeric_filter_needs_a_number():
    with pytest.raises(ValueError, match="needs a number"):
        ops.engine([Filter(column="a", condition="less_than", value="many")])


def test_quotes_cannot_break_out_of_a_grel_string():
    step = ops.replace_text("a", '"+x+"', "\\", regex=False, filters=None)
    assert step["expression"] == r'grel:value.replace("\"+x+\"", "\\")'


@pytest.mark.parametrize(("find", "literal"), [("a/b", r"/a\/b/"), (r"a\/b", r"/a\/b/")])
def test_slashes_are_escaped_once_in_regexes(find, literal):
    assert literal in ops.replace_text("a", find, "", regex=True, filters=None)["expression"]


def test_empty_search_text_is_refused():
    with pytest.raises(ValueError, match="empty"):
        ops.replace_text("a", "", "x", regex=False, filters=None)


def test_removing_rows_without_a_filter_is_refused():
    with pytest.raises(ValueError, match="at least one filter"):
        ops.remove_rows([])


def test_replacement_needs_source_values():
    with pytest.raises(ValidationError):
        ops.Replacement(from_values=[], to_value="x")


@pytest.mark.parametrize("expression", ["jython:return 1", " Clojure: 1", "python:x"])
def test_only_grel_is_allowed(expression):
    with pytest.raises(ValueError, match="Only GREL"):
        ops.text_transform("a", expression)
    with pytest.raises(ValueError, match="Only GREL"):
        ops.add_column("a", "b", expression, 0, None)


@pytest.mark.parametrize("expression", ["value", "grel:value", "value + ':'", "'a: b'"])
def test_grel_is_allowed(expression):
    ops.check_expression(expression)


@pytest.mark.parametrize(
    "op",
    [
        "core/column-addition-by-fetching-urls",
        "core/recon",
        "wikidata/perform-wikibase-edits",
        "",
        None,
    ],
)
def test_recipes_cannot_leave_the_project(op):
    with pytest.raises(ValueError, match="Step 1"):
        ops.check_recipe([{"op": op}])


def test_recipe_expressions_are_checked_at_any_depth():
    step = ops.remove_rows([Filter(column="a", condition="is_blank")])
    ops.check_recipe([step])
    step["engineConfig"]["facets"][0]["expression"] = "jython:return True"
    with pytest.raises(ValueError, match="Only GREL"):
        ops.check_recipe([step])


@pytest.mark.parametrize(
    ("values", "order"),
    [
        (["31/12/2026", "05/05/2026"], "dmy"),
        (["12-31-2026"], "mdy"),
        (["2026-01-02", "x", "3/4/26", "3 April 2026"], None),
    ],
)
def test_date_order_is_found_when_it_is_certain(values, order):
    assert ops.find_date_order(values) == order


@pytest.mark.parametrize(
    ("values", "message"),
    [
        (["03/04/2026"], "dmy or mdy"),
        (["03.04.2026", "31.12.2026"], "suggests dmy"),
        (["31/12/2026", "12/31/2026"], "mixes"),
    ],
)
def test_uncertain_date_order_is_refused(values, message):
    with pytest.raises(ValueError, match=message):
        ops.find_date_order(values)

"""Builds OpenRefine operation and filter JSON from typed arguments.

Everything here is a pure function, so the JSON can be tested without a server.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Any, Literal

from pydantic import BaseModel, Field

Condition = Literal["equals", "contains", "matches_regex", "is_blank", "greater_than", "less_than"]
CleanAction = Literal[
    "trim",
    "collapse_whitespace",
    "uppercase",
    "lowercase",
    "titlecase",
    "to_number",
    "to_date",
    "to_text",
]

DateOrder = Literal["dmy", "mdy"]

CLEAN_EXPRESSIONS: dict[str, str] = {
    "trim": "value.trim()",
    "collapse_whitespace": "value.replace(/[\\p{Zs}\\s]+/,' ')",
    "uppercase": "value.toUppercase()",
    "lowercase": "value.toLowercase()",
    "titlecase": "value.toTitlecase()",
    "to_number": "value.toNumber()",
    "to_text": "value.toString()",
}


class Filter(BaseModel):
    """Selects rows by one column. Several filters are combined with AND."""

    column: str = Field(description="Exact column name")
    condition: Condition
    value: str | float | None = Field(
        default=None,
        description="What to compare with. Leave out for is_blank.",
    )
    negate: bool = Field(default=False, description="Select the rows that do NOT match")


class Replacement(BaseModel):
    """Several spellings that should become one value."""

    from_values: list[str] = Field(min_length=1, description="Exact current cell values")
    to_value: str = Field(description="The value to use instead")


# Digits with optional thousands groups and a decimal comma, such as 1 234,50 or 1.234,5.
_DECIMAL_COMMA = r"/\s*[+-]?(?:\d{1,3}(?:[\p{Zs}.]\d{3})+|\d+)(?:,\d+)?\s*/"
_DAY_MONTH_YEAR = re.compile(r"\s*(\d{1,2})[/.-](\d{1,2})[/.-]\d{4}(?!\d)", re.ASCII)


def decimal_comma_expression() -> str:
    """Anything else, such as 12.5, is left as text: removing its point would make it 125."""
    return (
        f"if(isNotNull(value.match({_DECIMAL_COMMA})), "
        "value.replace(/[\\p{Zs}\\s.]/, '').replace(',', '.').toNumber(), value)"
    )


def find_date_order(values: Iterable[str]) -> DateOrder | None:
    """Tell 31/12/2026 from 12/31/2026, and refuse to guess about 03/04/2026."""
    unclear = day_first = month_first = None
    for value in values:
        if match := _DAY_MONTH_YEAR.match(value):
            first, second = int(match[1]), int(match[2])
            if first > 12:
                day_first = day_first or value
            elif second > 12:
                month_first = month_first or value
            elif first != second:
                unclear = unclear or value
    if day_first and month_first:
        raise ValueError(
            f"The column mixes day first ('{day_first}') and month first ('{month_first}'). "
            "Choose date_order; dates that do not fit it are left as text and reported."
        )
    if unclear:
        clue = ""
        if day_first or month_first:
            order = "dmy" if day_first else "mdy"
            clue = f" '{day_first or month_first}' in the same column suggests {order}."
        raise ValueError(
            f"'{unclear}' can be read day first or month first. Choose date_order dmy or mdy.{clue}"
        )
    return "dmy" if day_first else "mdy" if month_first else None


def date_expression(order: DateOrder | None) -> str:
    """Convert only real dates.

    OpenRefine's own toDate reads each cell by itself, so one column can get both day first and
    month first, and it turns 30 February into 2 March. Here every date is written as yyyy-mm-dd
    first, and must come out of toDate as the same day.
    Times with an offset such as +02:00 are left alone, because toDate ignores the offset.
    """
    iso = r"value.trim().replace(/^(\d{4})[\/.](\d{1,2})[\/.](\d{1,2})(?!\d)/, '$1-$2-$3')"
    if order:
        target = "$3-$2-$1" if order == "dmy" else "$3-$1-$2"
        iso += rf".replace(/^(\d{{1,2}})[\/.-](\d{{1,2}})[\/.-](\d{{4}})(?!\d)/, '{target}')"
    iso += (
        r".replace(/^(\d{4})-(\d)(?!\d)/, '$1-0$2').replace(/^(\d{4}-\d\d)-(\d)(?!\d)/, '$1-0$2')"
    )
    numeric = r"/\d{4}-\d\d-\d\d(?:[T ](?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d+)?)?Z?)?/"
    month_name = r"/\s*(?:\d{1,2}\.? \p{L}{3,}\.?|\p{L}{3,}\.? \d{1,2}),? \d{4}\s*/"
    return (
        f"with({iso}, d, if(isNotNull(d.match({numeric})), "
        "if(d[0,10].toDate().toString('yyyy-MM-dd') == d[0,10], d.toDate(), value), "
        f"if(isNotNull(value.match({month_name})), "
        r"if(value.toDate().toString('d yyyy') == value.find(/\d+/).join(' ').replace(/^0/, ''), "
        "value.toDate(), value), value)))"
    )


def grel_string(text: str) -> str:
    """Quote text as a GREL string literal."""
    # GREL shares JSON's escapes for quotes, backslashes and control characters.
    return json.dumps(text, ensure_ascii=False)


def _expression_facet(column: str, expression: str, invert: bool) -> dict[str, Any]:
    return {
        "type": "list",
        "name": column,
        "columnName": column,
        "expression": expression,
        "omitBlank": False,
        "omitError": False,
        "selection": [{"v": {"v": True, "l": "true"}}],
        "selectBlank": False,
        "selectError": False,
        "invert": invert,
    }


def _facet(f: Filter) -> dict[str, Any]:
    if f.condition == "is_blank":
        return _expression_facet(f.column, "grel:isBlank(value)", f.negate)
    if f.value is None or f.value == "":
        raise ValueError(f"Filter '{f.condition}' on '{f.column}' needs a value")
    if f.condition in ("greater_than", "less_than"):
        try:
            number = float(f.value)
        except ValueError:
            raise ValueError(f"Filter '{f.condition}' needs a number, got '{f.value}'") from None
        sign = ">" if f.condition == "greater_than" else "<"
        # Text and blank cells never match, whether or not the filter is negated.
        test = f"value.toNumber() {sign} {number!r}"
        if f.negate:
            test = f"not({test})"
        expression = f"grel:if(isNumeric(value), {test}, false)"
        return _expression_facet(f.column, expression, False)
    text = f"{f.value:g}" if isinstance(f.value, float) else str(f.value)
    if f.condition == "equals":
        expression = f"grel:if(isBlank(value), false, value.toString() == {grel_string(text)})"
        return _expression_facet(f.column, expression, f.negate)
    return {
        "type": "text",
        "name": f.column,
        "columnName": f.column,
        "query": text,
        "mode": "regex" if f.condition == "matches_regex" else "text",
        "caseSensitive": False,
        "invert": f.negate,
    }


def engine(filters: list[Filter] | None = None) -> dict[str, Any]:
    return {"facets": [_facet(f) for f in filters or []], "mode": "row-based"}


# Languages other than GREL can run arbitrary code on the machine that runs OpenRefine.
_LANGUAGE = re.compile(r"^\s*([A-Za-z][\w-]*)\s*:")
_LOCAL_CORE_OPS = {
    "text-transform", "mass-edit", "multivalued-cell-join", "multivalued-cell-split",
    "fill-down", "blank-down", "transpose-columns-into-rows", "transpose-rows-into-columns",
    "key-value-columnize", "column-addition", "column-removal", "column-multi-removal",
    "column-rename", "column-move", "column-move-left", "column-move-right",
    "column-move-first", "column-move-last", "column-split", "column-reorder", "row-removal",
    "row-star", "row-flag", "row-reorder", "row-addition", "row-duplicate-removal",
    "row-keep-matched",
}  # fmt: skip


def check_expression(expression: str) -> None:
    match = _LANGUAGE.match(expression)
    if match and match.group(1).lower() != "grel":
        raise ValueError(
            f"Only GREL expressions are allowed, not '{match.group(1)}'. "
            "Other languages can run arbitrary code."
        )


def check_recipe(operations: list[dict[str, Any]]) -> None:
    """Allow only operations that stay inside the project, with GREL expressions only."""

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, child in node.items():
                if isinstance(child, str) and "expression" in key.lower():
                    check_expression(child)
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    for index, operation in enumerate(operations):
        op = operation.get("op") if isinstance(operation, dict) else None
        if not isinstance(op, str) or not op:
            raise ValueError(f"Step {index + 1} has no 'op' field")
        if op.removeprefix("core/") not in _LOCAL_CORE_OPS:
            raise ValueError(
                f"Step {index + 1} uses '{op}', which is unknown or reaches outside the project "
                "(network, reconciliation, Wikibase). Run it in OpenRefine instead."
            )
        walk(operation)


def text_transform(
    column: str, expression: str, filters: list[Filter] | None = None, on_error="keep-original"
) -> dict[str, Any]:
    check_expression(expression)
    return {
        "op": "core/text-transform",
        "engineConfig": engine(filters),
        "columnName": column,
        "expression": expression
        if expression.lower().startswith("grel:")
        else "grel:" + expression,
        "onError": on_error,
        "repeat": False,
        "repeatCount": 10,
    }


def replace_text(
    column: str, find: str, replace_with: str, regex: bool, filters: list[Filter] | None
) -> dict[str, Any]:
    if not find:
        raise ValueError("'find' must not be empty")
    if regex:
        pattern = "/" + re.sub(r"(?<!\\)((?:\\\\)*)/", r"\1\\/", find) + "/"
    else:
        pattern = grel_string(find)
    return text_transform(column, f"value.replace({pattern}, {grel_string(replace_with)})", filters)


def replace_values(
    column: str, replacements: list[Replacement], filters: list[Filter] | None
) -> dict[str, Any]:
    return {
        "op": "core/mass-edit",
        "engineConfig": engine(filters),
        "columnName": column,
        "expression": "value",
        "edits": [
            {"from": r.from_values, "fromBlank": False, "fromError": False, "to": r.to_value}
            for r in replacements
        ],
    }


def add_column(
    base: str, new: str, expression: str, position: int, filters: list[Filter] | None
) -> dict[str, Any]:
    check_expression(expression)
    return {
        "op": "core/column-addition",
        "engineConfig": engine(filters),
        "baseColumnName": base,
        "expression": expression
        if expression.lower().startswith("grel:")
        else "grel:" + expression,
        "onError": "set-to-blank",
        "newColumnName": new,
        "columnInsertIndex": position,
    }


def rename_column(old: str, new: str) -> dict[str, Any]:
    return {"op": "core/column-rename", "oldColumnName": old, "newColumnName": new}


def remove_column(column: str) -> dict[str, Any]:
    return {"op": "core/column-removal", "columnName": column}


def split_column(
    column: str, separator: str, regex: bool, max_columns: int, keep_original: bool
) -> dict[str, Any]:
    return {
        "op": "core/column-split",
        "engineConfig": engine(),
        "columnName": column,
        "guessCellType": False,
        "removeOriginalColumn": not keep_original,
        "mode": "separator",
        "separator": separator,
        "regex": regex,
        "maxColumns": max_columns,
    }


def _unused(name: str, columns: list[str]) -> str:
    while name in columns:
        name += "_"
    return name


def split_cells_into_rows(
    columns: list[str], column: str, separator: str, fill_others: bool
) -> list[dict[str, Any]]:
    """Split multi-value cells into rows.

    A temporary first column numbers the original rows. OpenRefine then sees each original row and
    its new rows as one record, so filling down cannot leak values between original rows.
    """
    key = _unused("refine-mcp row", columns)
    steps = [
        add_column(column, key, "row.index", 0, None),
        {
            "op": "core/multivalued-cell-split",
            "columnName": column,
            "keyColumnName": key,
            "mode": "separator",
            "separator": separator,
            "regex": False,
        },
    ]
    if fill_others:
        records = {"facets": [], "mode": "record-based"}
        steps += [{**fill_down(c), "engineConfig": records} for c in columns if c != column]
    return [*steps, remove_column(key)]


def fill_down(column: str) -> dict[str, Any]:
    return {"op": "core/fill-down", "engineConfig": engine(), "columnName": column}


def remove_rows(filters: list[Filter]) -> dict[str, Any]:
    if not filters:
        raise ValueError("remove_rows needs at least one filter; without one it removes every row")
    return {"op": "core/row-removal", "engineConfig": engine(filters)}


def remove_duplicates(compared: list[str], columns: list[str]) -> list[dict[str, Any]]:
    """Remove rows whose values in the compared columns were already seen further up.

    OpenRefine 3.10.1 has an operation for this, but it compares 32-bit hashes and so also removes
    rows that are different, such as Aa and BB. Here a temporary column gets a SHA-1 of the values.
    Sorting on it puts equal rows together in their old order, blanking down leaves the key only on
    the first of them, and a second temporary column brings the old order back.
    """
    key = _unused("refine-mcp key", columns)
    order = _unused("refine-mcp order", columns)
    values = (f"cells[{grel_string(c)}].value" for c in compared)
    # An error is unlike everything else. Its row number is a number, and all other parts are text.
    texts = ", ".join(
        f"if(isError({v}), row.index, if(isBlank({v}), '', {v}.toString()))" for v in values
    )
    digest = f"[{texts}].jsonize().sha1()"
    # A blank key means duplicate, so never leave one blank by mistake.
    unique = f"if(isError({digest}), 'row ' + row.index, {digest})"
    return [
        add_column(compared[0], key, unique, 0, None),
        add_column(key, order, "row.index", 0, None),
        _sort_rows({"column": key, "valueType": "string", "caseSensitive": True}),
        {"op": "core/blank-down", "engineConfig": engine(), "columnName": key},
        remove_rows([Filter(column=key, condition="is_blank")]),
        _sort_rows({"column": order, "valueType": "number"}),
        remove_column(key),
        remove_column(order),
    ]


def _sort_rows(criterion: dict[str, Any]) -> dict[str, Any]:
    return {
        "op": "core/row-reorder",
        "mode": "row-based",
        "sorting": {"criteria": [{**criterion, "reverse": False, "blankPos": 2, "errorPos": 1}]},
    }

"""Tool definitions, built once with sorted keys so they serialise to the same bytes every call."""

from __future__ import annotations

import json


def _tool(name: str, description: str, required: list[str], **props) -> dict:
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": props, "required": required, "additionalProperties": False}}}  # fmt: skip


def _str(d: str) -> dict:
    return {"type": "string", "description": d}


def _int(d: str) -> dict:
    return {"type": "integer", "description": d}


_RAW = [
    _tool("list_dir", "List a directory in the checkout.", ["path"], path=_str("Directory, relative to the repository root")),
    _tool("read_file", "Read a file with line numbers, up to 2000 lines per call.", ["path"], path=_str("File path"),
          start_line=_int("First line, from 1"), end_line=_int("Last line, inclusive")),
    _tool("search", "Search file contents with a ripgrep regular expression, up to 200 matches.", ["pattern"],
          pattern=_str("Regular expression"), path=_str("Directory or file to search"), glob=_str("File glob, for example *.py")),
    _tool("apply_patch", "Apply a unified diff to the checkout. All of it applies or none of it.", ["unified_diff"], unified_diff=_str("The diff")),
    _tool("run_tests", "Run visible tests in a sandbox without network.", ["selector"], selector=_str("Test path, optionally with ::Class::test or -k expression")),
    _tool("submit", "Finish and send the change to the gate.", ["summary"], summary=_str("What changed and why, in one or two sentences")),
]  # fmt: skip

TOOLS_JSON = json.dumps(_RAW, sort_keys=True, separators=(",", ":"))
TOOLS: list[dict] = json.loads(TOOLS_JSON)

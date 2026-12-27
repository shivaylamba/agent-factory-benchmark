"""Compact outline of a Python file: classes and functions with line numbers."""

from __future__ import annotations

import ast


def outline(text: str) -> str:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return ""
    lines: list[str] = []

    def visit(body, depth):
        for node in body:
            if isinstance(node, ast.ClassDef):
                bases = ", ".join(ast.unparse(b) for b in node.bases)[:60]
                lines.append(f"{' ' * depth}{node.lineno} class {node.name}" + (f"({bases})" if bases else ""))
                visit(node.body, depth + 1)
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                if any(getattr(d, "id", getattr(d, "attr", "")) == "overload" for d in node.decorator_list):
                    continue
                if node.name.startswith("__") and node.name.endswith("__") and node.name != "__init__":
                    continue
                args = ",".join(
                    a.arg
                    for a in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
                    if a.arg not in ("self", "cls")
                )
                lines.append(f"{' ' * depth}{node.lineno} def {node.name}({args[:60]})")
            elif isinstance(node, ast.If | ast.Try):
                visit(node.body, depth)

    visit(tree.body, 0)
    return "\n".join(lines)

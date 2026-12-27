"""Dispatches one checkout's tool calls and turns every failure into text for the model."""

from __future__ import annotations

import json
from pathlib import Path

from cnf.config import Config
from cnf.sandbox.docker_runner import DockerRunner
from cnf.tools import files, patch, search, tests
from cnf.tools.files import ToolError


class ToolBox:
    def __init__(self, root: Path, cfg: Config, runner: DockerRunner):
        self.root, self.cfg, self.runner = Path(root), cfg, runner

    def call(self, name: str, arguments: str) -> tuple[bool, str]:
        """Return (ok, text)."""
        limit = self.cfg.factory.tool_output_max_chars
        try:
            args = json.loads(arguments or "{}")
            if not isinstance(args, dict):
                raise ToolError("arguments must be a JSON object")
            text = self._dispatch(name, args, limit)
            ok = True
        except json.JSONDecodeError as exc:
            ok, text = False, f"error: arguments are not valid JSON ({exc}); the reply may have been cut off"
        except (ToolError, TypeError, ValueError, KeyError) as exc:
            ok, text = False, f"error: {exc}"
        except OSError as exc:
            ok, text = False, f"error: {exc.strerror or type(exc).__name__}"
        if len(text) > limit:
            half = limit // 2
            text = f"{text[:half]}\n... ({len(text) - limit} characters cut) ...\n{text[-half:]}"
        return ok, text

    def _dispatch(self, name: str, a: dict, limit: int) -> str:
        if name == "list_dir":
            return files.list_dir(self.root, a.get("path", "."))
        if name == "read_file":
            return files.read_file(self.root, a["path"], _opt_int(a.get("start_line")), _opt_int(a.get("end_line")), limit - 200)
        if name == "search":
            return search.search(self.root, a["pattern"], a.get("path"), a.get("glob"))
        if name == "apply_patch":
            return patch.apply_patch(self.root, a["unified_diff"], self.cfg.repo)
        if name == "run_tests":
            return tests.run_tests(self.root, a.get("selector", ""), self.cfg, self.runner)
        raise ToolError(f"unknown tool: {name}")


def _opt_int(value) -> int | None:
    return None if value in (None, "") else int(value)

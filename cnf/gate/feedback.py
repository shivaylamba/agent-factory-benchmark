"""Symptom-only feedback. Hidden test code, names and expected values never reach a Builder."""

from __future__ import annotations

import re


def _squash(text: str) -> str:
    return re.sub(r"[\s'\"\\+(){}\[\]]+", "", text)


class HiddenText:
    """Everything a hidden test patch adds, in forms that are easy to compare against."""

    def __init__(self, patch: str):
        added = [line[1:].strip() for line in patch.splitlines() if line.startswith("+") and not line.startswith("+++")]
        self.lines = {line for line in added if len(line) >= 12}
        self.squashed = _squash("".join(added))
        self.names = set(re.findall(r"(?:def|class) (\w+)", "\n".join(added)))
        self.files = set(re.findall(r"^\+\+\+ b/(\S+)", patch, re.M))

    def contains(self, value: str) -> bool:
        squashed = _squash(value)
        return len(squashed) >= 8 and squashed in self.squashed

    def scrub(self, text: str) -> str:
        for line in self.lines:
            text = text.replace(line, "[withheld]")
        for file in self.files:
            text = text.replace(file, "[hidden check]").replace(file.rsplit("/", 1)[-1], "[hidden check]")
        for name in self.names:
            if len(name) >= 6:
                text = re.sub(rf"\b{re.escape(name)}\b", "[hidden check]", text)
        return text


def symptom(message: str, hidden: HiddenText) -> str:
    """One failure as an observation. For 'A != B' comparisons only the observed side is kept."""
    message = re.sub(r"\x1b\[[0-9;]*m", "", message).strip()
    if not message:
        return "a check for this ticket could not run against this change"
    first = message.split("\n\n")[0][:3000]
    kind, _, rest = first.partition(":")
    if "AssertionError" in kind or first.startswith(("assert ", "AssertionError")):
        rest = rest.strip()
        if " != " in rest:
            observed = rest.split(" != ", 1)[0].strip()
            if observed and not hidden.contains(observed):
                return hidden.scrub(f"the code returned {observed[:700]}, which is not the expected result")
        return "the behaviour did not match what the ticket describes"
    return hidden.scrub(f"{first[:700]}")


def hidden_feedback(failures: list[dict], hidden: HiddenText, timed_out: bool = False) -> str:
    if timed_out:
        return "the checks for this ticket did not finish in time"
    symptoms = list(dict.fromkeys(symptom(f.get("message", ""), hidden) for f in failures))
    if not symptoms:
        return "the checks for this ticket could not run against this change"
    more = f"\n- and {len(symptoms) - 4} more" if len(symptoms) > 4 else ""
    return "\n".join(f"- {s}" for s in symptoms[:4]) + more


def existing_feedback(failures: list[dict], timed_out: bool, output: str = "") -> str:
    """Existing tests are visible to Builders, so names and tracebacks are fine here."""
    if timed_out:
        return "the existing test suite did not finish in time"
    if not failures:
        return "the existing test suite crashed\n" + output[-1500:]
    parts = [f"{f['id']}\n{f.get('detail', f.get('message', ''))[-900:]}" for f in failures[:4]]
    more = f"\n\nand {len(failures) - 4} more failing tests" if len(failures) > 4 else ""
    return "\n\n".join(parts) + more


def render(check: str, tried: str, expected: str, observed: str, attempt: int, max_strikes: int) -> str:
    return (
        f"The gate rejected this change.\nCheck: {check}\nWhat was tried: {tried}\nExpected: {expected}\n"
        f"Observed: {observed}\nFix the application code and submit again. Attempt {attempt} of {max_strikes}."
    )

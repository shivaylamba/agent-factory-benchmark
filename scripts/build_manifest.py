"""Turn reviewed ticket texts plus validated candidates into the manifest and hidden patches.

`bench/tickets/texts.json` holds the hand-written titles and bodies, keyed by a fix-commit prefix.
Run it only before `cnf tickets freeze`.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main(candidates: str) -> None:
    found = [json.loads(line) for line in Path(candidates).read_text().splitlines()]
    texts = json.loads((ROOT / "bench/tickets/texts.json").read_text())
    rows = []
    for n, (prefix, text) in enumerate(texts.items(), 1):
        cand = next(c for c in found if c["fix_commit"].startswith(prefix))
        if cand["status"] != "validated":
            raise SystemExit(f"{prefix} is not validated: {cand['reason']}")
        ticket_id = f"SA-{n:03d}"
        patch = ROOT / "bench" / "hidden" / ticket_id / "test.patch"
        patch.parent.mkdir(parents=True, exist_ok=True)
        patch.write_text(cand["test_patch"])
        size = cand["lines_changed"]
        rows.append(
            {
                "ticket_id": ticket_id,
                "source_url": f"https://github.com/sqlalchemy/sqlalchemy/commit/{cand['fix_commit']}",
                "title": text["title"],
                "body": text["body"],
                "base_commit": "16d00eca61cfc690b2709642f4a2656fb6424875",
                "fix_commit": cand["fix_commit"],
                "test_patch_path": str(patch.relative_to(ROOT)),
                "fail_to_pass": cand["fail_to_pass"],
                "pass_to_pass_count": cand["pass_to_pass_count"],
                "files_touched": cand["code_files"],
                "difficulty": "easy" if size <= 10 else "medium" if size <= 40 else "hard",
            }
        )
    out = ROOT / "bench/tickets/manifest.jsonl"
    out.write_text("".join(json.dumps(r) + "\n" for r in rows))
    print(f"{len(rows)} tickets written")


if __name__ == "__main__":
    main(sys.argv[1])

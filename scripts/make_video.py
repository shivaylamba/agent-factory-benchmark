#!/usr/bin/env python
"""Draw the video from the recorded runs in replay/: scripts/make_video.py OUT.mp4 [--stills DIR]

Needs Node with Playwright and Chromium, and ffmpeg. Every number on screen comes from the event logs; the words are in this file.
"""

import argparse
import json
import subprocess
import tempfile
from pathlib import Path

from cnf.config import ROOT, load_config
from cnf.ledger.jsonl import active_clock
from cnf.report.aggregate import load, stats
from cnf.report.charts import ARCH_COLOR

FPS, STEP, ROUND = 24, 0.25, 202
NAMES = {"A1": "One agent", "A2": "Naive factory", "A3": "Cache-native factory", "A4": "Cache-native, with lessons"}
WHAT = {
    "A1": "One agent works through the backlog. No Boss, no repository in the prompt.",
    "A2": "Boss and Builders. A changing line at the top of each prompt.",
    "A3": "The same text, ordered so that the start of the prompt never changes.",
    "A4": "As above, and Builders share short lessons from failed attempts.",
}


def lane(run) -> dict:
    seconds, minutes = active_clock(run.events), run.metrics["time_to_green_min"]
    calls = sorted((seconds(c["ts"]) / 60, c["cost_usd"]) for c in run.all_calls)
    spend, total, i = [], 0.0, 0
    for k in range(int(minutes / STEP) + 2):
        while i < len(calls) and calls[i][0] <= k * STEP:
            total, i = total + calls[i][1], i + 1
        spend.append(round(total, 3))
    spend[-1] = round(run.metrics_all["cost_usd"], 3)
    return {"minutes": minutes, "merges": [t for t, _ in run.merge_curve()], "spend": spend}


def data() -> dict:
    study, cfg = load(ROOT / "replay"), load_config()
    race = [
        {"name": NAMES[a], "what": WHAT[a], "color": ARCH_COLOR[a], **lane(next(r for r in study.arch(a) if r.results["seed"] == ROUND))}
        for a in NAMES
    ]  # fmt: skip

    def bar(name, color, runs, note):
        s, done = stats(runs), sum(r.metrics["verified"] for r in runs)
        total = sum(r.start["tickets_total"] - len(r.faulty) for r in runs)
        after = f"{done} of {total} fixed, {s['time_to_green_min']['mean']:.0f} min"
        return {"name": name, "color": color, "cpmc": s["cpmc_usd"]["mean"], "note": note, "after": after}

    main = [bar(NAMES[a], ARCH_COLOR[a], study.arch(a), "") for a in NAMES]
    text = json.loads((ROOT / "scripts" / "video_text.json").read_text())
    follow = []
    if study.followup:
        follow = [
            bar("One agent", ARCH_COLOR["A1"], study.arch("A1"), "one bug at a time"),
            bar("Four agents, no Boss", ARCH_COLOR["A6"], study.followup["A6"], "prompted like the single agent"),
            bar("Factory, small prompt", ARCH_COLOR["A3"], study.by_prefix[10_000], "10,000 tokens of repository"),
            bar("Factory, large prompt", ARCH_COLOR["A3"], study.arch("A3"), "100,000 tokens of repository"),
            bar("Boss reads 880,000 tokens", ARCH_COLOR["A5"], study.followup["A5"], "and reviews every change"),
        ]
    price = cfg.pricing.models[cfg.models.builder]
    return {"boss": "GLM-5.4", "builder": "DeepSeek V4.1 Flash", "race": race, "step": STEP, "main": main, "follow": follow,
            "price": {"input": price.input, "cached": price.cached}, **text}  # fmt: skip


def frames(page: Path, out: str, first: int, stride: int) -> subprocess.Popen:
    command = ["node", ROOT / "scripts" / "video_frames.js", page, out, str(FPS), str(first), str(stride)]
    return subprocess.Popen(command, stdout=subprocess.PIPE, text=True)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out")
    p.add_argument("--stills", help="only write one picture every few seconds to this folder")
    p.add_argument("--jobs", type=int, default=3)
    a = p.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp, "video.html")
        html = (ROOT / "scripts" / "video.html").read_text().replace("/*DATA*/null", json.dumps(data()).replace("</", "<\\/"))
        page.write_text(html)
        if a.stills:
            Path(a.stills).mkdir(parents=True, exist_ok=True)
        jobs = [frames(page, a.stills, 6 * FPS, 7 * FPS)] if a.stills else [frames(page, tmp, i, a.jobs) for i in range(a.jobs)]
        total = float([job.communicate()[0] for job in jobs][0])
        if any(job.returncode for job in jobs):
            raise SystemExit("drawing the frames failed")
        if a.stills:
            print(f"{total} s")
            return
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(FPS), "-i", f"{tmp}/%05d.jpg", "-c:v", "libx264", "-preset", "medium",
                        "-crf", "18", "-pix_fmt", "yuv420p", "-movflags", "+faststart", a.out], check=True)  # fmt: skip
        print(f"{a.out}: {total} s")


if __name__ == "__main__":
    main()

"""Runs inside the container. Each job gets its own tmpfs copy of the read-only repository."""

import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

SPEC = json.load(open("/spec/jobs.json"))


def run(job):
    root = f"/tmp/j/{job['name']}"
    os.makedirs(root)
    for path in SPEC["copy_paths"]:
        src = os.path.join("/repo", path)
        if os.path.isdir(src):
            shutil.copytree(src, os.path.join(root, path), symlinks=True)
        elif os.path.exists(src):
            shutil.copy(src, os.path.join(root, path))
    if job.get("overlay"):
        shutil.copytree(os.path.join("/overlays", job["overlay"]), root, dirs_exist_ok=True)
    cmd = [sys.executable, "-m", "pytest", "-p", "cnf_report", *SPEC["pytest_args"], *job["args"], *job["selectors"]]
    env = dict(os.environ, PYTHONPATH="/harness", CNF_REPORT=f"/out/{job['name']}.jsonl")
    start = time.time()
    try:
        done = subprocess.run(cmd, cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=SPEC["timeout_s"])
        code, output, timed_out = done.returncode, done.stdout, False
    except subprocess.TimeoutExpired as exc:
        code, output, timed_out = -1, exc.stdout or b"", True
    shutil.rmtree(root, ignore_errors=True)
    result = {
        "exit_code": code,
        "timed_out": timed_out,
        "duration_s": time.time() - start,
        "output": output.decode("utf-8", "replace")[-12000:],
    }
    with open(f"/out/{job['name']}.result.json", "w") as out:
        json.dump(result, out)


with ThreadPoolExecutor(SPEC["parallel"]) as pool:
    list(pool.map(run, SPEC["jobs"]))

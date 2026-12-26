"""Runs every automated test with one command.

    python run_all_tests.py                                practice TMS only, no network or AI quota used
    python run_all_tests.py --live http://127.0.0.1:8000   also tests your running app on the real TMS sandbox

Add --samples path/to/sample_conversations.jsonl to score the pilot pack too.
"""
import argparse
import os
import subprocess
import sys
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("--live", metavar="URL")
p.add_argument("--samples", metavar="FILE")
args = p.parse_args()
os.chdir(Path(__file__).parent)
base = {**os.environ, "PYTHONUTF8": "1"}
# The offline tests must not use your real keys, database or AI quota.
offline = {k: v for k, v in base.items() if not k.startswith(("TMS_", "LLM_")) and k not in ("DATABASE_URL", "OPS_TOKEN", "CONTACT_HOURS")}

steps = [("Unit and failure tests", ["pytest", "-q"], offline)]
for f in ["evals/paraphrases.jsonl", "evals/paraphrases2.jsonl"] + ([args.samples] if args.samples else []):
    steps.append((f"Sample chats: {Path(f).name}", ["evals.run_samples", f], offline))
steps.append(("Scenarios on the practice TMS", ["tests.scenarios"], offline))
if args.live:
    steps.append(("Scenarios on the real TMS", ["tests.scenarios", "--live", args.live], base))

results = []
for name, command, env in steps:
    print(f"\n===== {name} =====", flush=True)
    results.append((name, subprocess.run([sys.executable, "-m", *command], env=env).returncode == 0))
print("\n===== Summary =====")
for name, ok in results:
    print(f"{'PASS' if ok else 'FAIL'}  {name}")
sys.exit(0 if all(ok for _, ok in results) else 1)

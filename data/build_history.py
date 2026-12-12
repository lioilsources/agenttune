#!/usr/bin/env python3
"""SFT trajectories and tests-added DPO pairs from local Go/Flutter commit history.

    python3 data/build_history.py --dev-root <dir with repos> --tasks evals/tasks --out data/out

See agentdata/history.py for what makes a commit a trajectory. Repos of every
eval task (dev and holdout) and excluded projects are skipped whole; text goes
through the same scrubber as build.py. Only trajectories that break no eval
rule (agentdata/rules.py) and, when they change code, add an asserting test go
to SFT. A commit that changes code and tests gives a tests-added pair: chosen
is its edit turn, rejected the same turn without the test files.

Writes sft_hist.jsonl, sft_hist_eval.jsonl, dpo_hist.jsonl, dpo_hist_eval.jsonl
and prints counts only.
"""
import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from agentdata import build, history, rules, tools  # noqa: E402
from synth_go import task_repos  # noqa: E402


def repos(root):
    for d in sorted(Path(root).iterdir()):
        if (d / ".git").is_dir() and any(d.glob(g) for g in ("go.mod", "*/go.mod", "pubspec.yaml", "*/pubspec.yaml")):
            yield d


def scrub_all(s, msgs):
    clean, secret = build.scrub_messages(s, msgs)
    return None if secret else clean


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dev-root", required=True)
    ap.add_argument("--tasks", required=True)
    ap.add_argument("--out", default=str(HERE / "out"))
    ap.add_argument("--private", default=str(HERE / "config.private.json"))
    ap.add_argument("--system-prompt", default=str(HERE / "system_prompt.md"))
    ap.add_argument("--eval-pct", type=int, default=5)
    ap.add_argument("--commits-per-repo", type=int, default=400, help="newest commits scanned per repo")
    ap.add_argument("--max-per-repo", type=int, default=40)
    ap.add_argument("--max-total", type=int, default=600)
    ap.add_argument("--max-tokens", type=int, default=7500)
    a = ap.parse_args()

    private = json.loads(Path(a.private).read_text())
    s, _, _ = build.make_scrubber(private)
    system = {"role": "system", "content": Path(a.system_prompt).read_text().strip()}
    skip = task_repos(a.tasks)
    words = [w for w in private.get("exclude", []) if w]
    excluded = re.compile("|".join(map(re.escape, words)), re.I) if words else None
    held = re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(map(re.escape, sorted(skip))) + r")(?![A-Za-z0-9])",
                      re.I) if skip else None

    stats, seen = Counter(), set()
    rows = {k: [] for k in ("sft_train", "sft_eval", "dpo_train", "dpo_eval")}
    for repo in repos(a.dev_root):
        name = repo.name.lower()
        if name in skip or name.removesuffix("-l10n") in skip:
            stats["repo_eval_task"] += 1
            continue
        if excluded and excluded.search(repo.name):
            stats["repo_excluded"] += 1
            continue
        stats["repos"] += 1
        n_sft = n_dpo = 0
        for sha, parents, subject, files in history.commits(repo, a.commits_per_repo):
            stats["commits"] += 1
            if len(parents) != 1 or not files or len(files) > 10:
                stats["skip_shape"] += 1
                continue
            if len(subject) < 12 or history.SKIP_SUBJECT.match(subject):
                stats["skip_subject"] += 1
                continue
            if any(x == "-" for _, x, y in files) or sum(int(x) + int(y) for _, x, y in files) > 600:
                stats["skip_size"] += 1
                continue
            if any(y != "0" and x == "0" for _, x, y in files):  # pure deletion of a file's content
                stats["skip_deletion"] += 1
                continue
            res, why = history.trajectory(repo, sha, parents[0], subject)
            if res is None:
                stats[f"skip_{why}"] += 1
                continue
            msgs, code, tests = res
            text = json.dumps(msgs, ensure_ascii=False)
            if (held and held.search(text)) or (excluded and excluded.search(text)):
                stats["skip_names_eval_or_excluded"] += 1
                continue
            key = hashlib.sha1(text.encode()).hexdigest()
            if key in seen:
                stats["skip_duplicate"] += 1
                continue
            seen.add(key)
            clean = scrub_all(s, msgs)
            if clean is None:
                stats["skip_secret"] += 1
                continue
            split = build._split(f"{name}:{sha}", a.eval_pct)
            meta = {"source": "git-history", "project": name,
                    "session": hashlib.sha1(f"{name}:{sha}".encode()).hexdigest()[:12]}
            edits_i = max(i for i, m in enumerate(clean) if m["role"] == "assistant" and m.get("tool_calls"))
            tested = history.has_asserting_test(clean[edits_i])
            broken = rules.violations(clean)
            row = {"messages": [system] + clean, "tools": tools.TOOLS,
                   "meta": {**meta, "category": "agentic", "rule": None}}
            if broken:
                for r in sorted(broken):
                    stats[f"sft_skip_rule_{r}"] += 1
            elif code and not tested:
                stats["sft_skip_no_test"] += 1
            elif build.tokens(row) > a.max_tokens:
                stats["sft_skip_too_long"] += 1
            elif n_sft >= a.max_per_repo or len(rows["sft_train"]) + len(rows["sft_eval"]) >= a.max_total:
                stats["sft_capped"] += 1
            else:
                rows[f"sft_{split}"].append(row)
                n_sft += 1
            rej = history.without_tests(clean[edits_i]) if code and tested and not broken else None
            if rej is not None:
                pair = {"prompt": [system] + clean[:edits_i], "chosen": [clean[edits_i]], "rejected": [rej],
                        "tools": tools.TOOLS, "meta": {**meta, "category": "rule-mutation", "rule": "tests-added"}}
                if build.tokens(pair) > a.max_tokens:
                    stats["dpo_skip_too_long"] += 1
                elif n_dpo >= a.max_per_repo:
                    stats["dpo_capped"] += 1
                else:
                    rows[f"dpo_{split}"].append(pair)
                    n_dpo += 1
        stats["repos_with_rows"] += bool(n_sft or n_dpo)

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for key, fname in (("sft_train", "sft_hist.jsonl"), ("sft_eval", "sft_hist_eval.jsonl"),
                       ("dpo_train", "dpo_hist.jsonl"), ("dpo_eval", "dpo_hist_eval.jsonl")):
        with open(out / fname, "w") as fh:
            for r in rows[key]:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        stats[f"out_{fname}"] = len(rows[key])
    report = dict(sorted(stats.items()))
    (out / "report_hist.json").write_text(json.dumps(report, indent=1) + "\n")
    json.dump(report, sys.stdout, indent=1)
    print()


if __name__ == "__main__":
    main()

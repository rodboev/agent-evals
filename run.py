#!/usr/bin/env python3
"""Run the same tasks with each version of a skill, prompt, or model, then have one grader judge the results side by side.

  run.py run SUITE      do every task with every arm; finished runs are kept, void ones rerun
                        (try one first with --task and --arm)
  run.py grade SUITE    grade each task's finished work, names removed
  run.py report SUITE   print the comparison

Needs Linux, Python 3.11, git, bwrap, and a signed-in claude, codex, or agy.

A suite is a folder:

  suite.toml
  tasks/{task}/prompt.md    what the agent is asked, worded as real work
  tasks/{task}/files/       optional: starting files, added to the shared ones
  tasks/{task}/setup.sh     optional: finishes the starting project, such as by cloning a repository
  tasks/{task}/home/        optional: folders the run finds under your home in place of the real ones
  tasks/{task}/key.md       optional: what's known about a good result; only the grader sees it
  tasks/{task}/check.sh     optional: runs in the finished project; exit 0 passes
  tasks/{task}/stubs/gh     optional: stands in for a real program and gives recorded answers

suite.toml, with paths relative to it:

  question = "Does the greeting skill make greetings friendlier?"   # heads the report
  decision = "Report whether each greeting suits its reader."       # told to the grader, so don't name the change
  files = "base"        # optional: the starting project every task shares
  check = "check.sh"    # optional: one check for every task, given the task's folder
  hide = ["~/code"]     # optional: other folders a run must not read
  runs = 1              # runs of each task by each arm

  [arms.old]
  agent = "claude"      # claude, codex, or agy
  model = "claude-opus-5-6"
  effort = "medium"

  [arms.new]
  agent = "claude"
  model = "claude-opus-5-6"
  effort = "medium"
  skills = ["../skills/greeting"]   # installed in the project
  before = "note.md"                # optional: text put ahead of the task

jobs, timeout in seconds, results, and a [grader] with agent, model, and effort are optional.

Every arm gets the same project at the same path. The suite, results, other arms' skills, past sessions, and your own skills, instructions, hooks, and MCP servers are hidden, and web search is off. The network works, so a task whose answer is online needs a stub for the program that would fetch it.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOME = Path.home()
PRICES = tomllib.loads((HERE / "prices.toml").read_text())  # model: USD per million input, cached, and output tokens
GRADER = {"agent": "claude", "model": "claude-sonnet-5-6", "effort": "medium"}
PROJECT = "/tmp/project"  # where every arm sees its copy, so the path can't name the arm
SKILLS = {"claude": ".claude/skills", "codex": ".agents/skills", "agy": ".agents/skills"}
# Folders holding past sessions, and personal skills and instructions, which no run may read.
PRIVATE = [".claude/projects", ".claude/skills", ".claude/plugins", ".codex/sessions", ".codex/archived_sessions", ".codex/skills", ".codex/plugins", ".gemini/config/skills", ".gemini/config/plugins", ".gemini/config/rules", ".gemini/antigravity-cli/conversations", ".agentsview"]
BLANK = {".claude/CLAUDE.md": "", ".codex/AGENTS.md": "", ".codex/hooks.json": "{}", ".gemini/GEMINI.md": "", ".gemini/config/hooks.json": "{}", ".gemini/config/mcp_config.json": "{}"}

PROMPT = """Several agents each did the same task, alone and from the same starting files. Judge what each one produced.

{decision}

The task they were given is {dir}/task.md. The project as they started is {dir}/start. Each version is {dir}/versions/V#.diff (what it changed), V#.report.md (its last message), and, where a check exists, V#.check.txt (the check's output; a check can fail sound work that chose another design, so find out why before counting a failure). Versions: {names}
{key}
Read the work in full. To run code, copy the project under $TMPDIR and `git apply` a version's diff there. None of the versions is a reference. Judge from the work, never from its report or from how many versions agree. Count wrong claims and needless additions against a version as well as what it missed. A fault every version shares because the task ordered it counts against none, and a fault the project already had counts only against a version that makes it worse.

For each version list its faults as `serious` (a user would hit it, part of the ask is missing, or its owner would send it back) or `minor`, each with its evidence, such as file:line and what goes wrong. List what it does well. Score 1 to 10, where 10 needs no change and 5 needs rework, and say whether you'd accept it as is. Equal scores are fine.

End with one ```json block: {{"versions": {{"V1": {{"score": 7, "accept": true, "good": ["..."], "serious": ["..."], "minor": ["..."]}}}}}}"""


class Suite:
    def __init__(self, path: Path):
        self.dir = path.resolve()
        c = tomllib.loads((self.dir / "suite.toml").read_text())
        self.question, self.decision = c["question"], c["decision"]
        self.arms, self.runs = c["arms"], c.get("runs", 1)
        self.grader = GRADER | c.get("grader", {})
        at = lambda name: (self.dir / os.path.expanduser(name)).resolve()
        self.files = at(c["files"]) if "files" in c else None
        self.check = at(c["check"]) if "check" in c else None
        self.out = at(c.get("results", "results"))
        self.tasks = {p.parent.name: p.parent for p in sorted(at(c.get("tasks", "tasks")).glob("*/prompt.md"))}
        self.timeout, self.jobs = c.get("timeout", 3600), c.get("jobs", 8)
        for a in self.arms.values():
            a["skills"] = [at(s) for s in a.get("skills", [])]
        # Everything that would tell a run what's being tested.
        self.hide = [self.dir, self.out, at(c.get("tasks", "tasks")), HERE] + [at(h) for h in c.get("hide", [])]
        self.hide += [s for a in self.arms.values() for s in a["skills"]] + ([self.files] if self.files else [])

    def runs_of(self, task: str) -> dict[tuple[str, int], Path]:
        return {(arm, n): self.out / "runs" / task / f"{arm}-{n}" for n in range(1, self.runs + 1) for arm in self.arms}


def start(suite: Suite, task: str, dest: Path) -> None:
    """Make the project as every arm finds it."""
    if suite.files:
        shutil.copytree(suite.files, dest, symlinks=True, dirs_exist_ok=True)
    if (own := suite.tasks[task] / "files").exists():
        shutil.copytree(own, dest, symlinks=True, dirs_exist_ok=True)
    dest.mkdir(parents=True, exist_ok=True)
    if (setup := suite.tasks[task] / "setup.sh").exists():
        subprocess.run(["bash", setup], cwd=dest, check=True, capture_output=True, text=True)


def snapshot(store: Path, project: Path, *command: str) -> str:
    """Use git beside the project, so the project's own history, or lack of one, stays as it was."""
    ident = ["-c", "user.name=start", "-c", "user.email=start@localhost", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]
    return subprocess.run(["git", f"--git-dir={store}", f"--work-tree={project}", *ident, *command], cwd=project, check=True, capture_output=True, text=True, errors="replace").stdout


def command(arm: dict, prompt: str) -> list[str]:
    model, effort = arm["model"], arm["effort"]
    if arm["agent"] == "claude":
        return ["claude", "-p", prompt, "--model", model, "--effort", effort, "--setting-sources", "project", "--strict-mcp-config", "--permission-mode", "bypassPermissions", "--disallowedTools", "WebSearch,WebFetch", "--output-format", "stream-json", "--verbose"]
    if arm["agent"] == "codex":
        return ["codex", "exec", "--json", "--ephemeral", "--ignore-user-config", "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox", "--web-search", "disabled", "--disable", "apps", "--disable", "plugins", "--disable", "memories", "-m", model, "-c", f'model_reasoning_effort="{effort}"', prompt]
    if arm["agent"] == "agy":
        return ["agy", "--no-server", "--model", model, "--effort", effort, "--output-format", "json", "--dangerously-skip-permissions", "-p", prompt]
    raise SystemExit(f"unknown agent {arm['agent']}: use claude, codex, or agy")


def sandbox(suite: Suite, task: str, project: Path, scratch: Path) -> list[str]:
    """Show a run its project and tools, and hide the answers, the other arms, and personal setup."""
    box = ["bwrap", "--dev-bind", "/", "/", "--tmpfs", "/tmp", "--bind", str(project), PROJECT, "--chdir", PROJECT, "--setenv", "TMPDIR", "/tmp"]
    for path in [HOME / p for p in PRIVATE] + suite.hide:
        # Under /tmp it's already gone; the project itself is bound separately.
        if path.is_dir() and not path.is_relative_to("/tmp"):
            box += ["--tmpfs", str(path.resolve())]
    # A copy, since the run may write there. Each folder that holds files covers the real one.
    if (home := suite.tasks[task] / "home").exists():
        shutil.copytree(home, scratch / "home", symlinks=True)
        covers: list[Path] = []
        for folder, _, names in os.walk(scratch / "home"):
            here = Path(folder)
            if names and not any(here.is_relative_to(c) for c in covers):
                covers.append(here)
                real = HOME / here.relative_to(scratch / "home")
                if not real.is_dir():
                    raise RuntimeError(f"{real} must exist to be covered")
                box += ["--bind", str(here), str(real.resolve())]
    for name, text in BLANK.items():
        if (HOME / name).exists():
            blank = scratch / name.replace("/", "_")
            blank.write_text(text)
            box += ["--ro-bind", str(blank), str((HOME / name).resolve())]
    # Each stub covers every copy of the real program, since a login shell rebuilds PATH.
    for stub in sorted((suite.tasks[task] / "stubs").glob("*")):
        found = subprocess.run(["bash", "-lc", f"type -ap {stub.name}"], capture_output=True, text=True).stdout.split()
        for real in {os.path.realpath(f) for f in found}:
            box += ["--ro-bind", str(stub), real]
    return box


def read(arm: dict, output: str) -> dict:
    """Pull the last message, token use, and cost out of an agent's output."""
    events = []
    for line in output.splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            pass
    if arm["agent"] == "agy":
        events = [json.loads(output)]
        final = events[0]
        if final["status"] != "SUCCESS":
            raise RuntimeError(final["status"])
        u, report = final["usage"], final["response"]
        fresh, cached, out = u["input_tokens"], u["cache_read_tokens"], u["output_tokens"]
    elif arm["agent"] == "codex":
        done = [e for e in events if e.get("type") == "turn.completed"]
        said = [e["item"]["text"] for e in events if e.get("type") == "item.completed" and e["item"].get("type") == "agent_message"]
        if not done or not said:
            raise RuntimeError("the turn never completed")
        u, report = done[-1]["usage"], said[-1]
        cached, out = u.get("cached_input_tokens", 0), u["output_tokens"]
        fresh = u["input_tokens"] - cached
    else:
        final = [e for e in events if e.get("type") == "result"][-1]
        if final.get("is_error"):
            raise RuntimeError(final.get("result", "error"))
        texts = [b["text"] for e in events if e.get("type") == "assistant" for b in e["message"]["content"] if b.get("type") == "text"]
        return {"report": final["result"] or (texts or [""])[-1], "texts": texts, "cost": final["total_cost_usd"], "output_tokens": final["usage"]["output_tokens"]}
    price = PRICES.get(arm["model"])
    cost = (fresh * price[0] + cached * price[1] + out * price[2]) / 1e6 if price else None
    return {"report": report, "texts": [report], "cost": cost, "output_tokens": out}


def do(suite: Suite, task: str, arm_name: str, dest: Path) -> str:
    arm = suite.arms[arm_name]
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix="run-", ignore_cleanup_errors=True) as tmp:
        project, store, scratch = Path(tmp, "project"), Path(tmp, "store"), Path(tmp, "scratch")
        scratch.mkdir()
        began = time.time()
        try:
            start(suite, task, project)
            for skill in arm["skills"]:
                shutil.copytree(skill, project / SKILLS[arm["agent"]] / skill.name)
            subprocess.run(["git", "init", "-q", "--bare", store], check=True)
            snapshot(store, project, "add", "-A")
            snapshot(store, project, "commit", "-q", "--allow-empty", "-m", "start")
            prompt = (suite.tasks[task] / "prompt.md").read_text()
            if "before" in arm:
                prompt = (suite.dir / arm["before"]).read_text().rstrip() + "\n\n" + prompt
            env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "CODEX"))}
            began = time.time()
            p = subprocess.run(sandbox(suite, task, project, scratch) + command(arm, prompt), stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", env=env, timeout=suite.timeout)
            seconds = time.time() - began
            (dest / "transcript.jsonl").write_text(p.stdout)
            (dest / "stderr.txt").write_text(p.stderr)
            if p.returncode:
                raise RuntimeError(f"exit {p.returncode}: {(p.stderr or p.stdout)[-400:]}")
            result = read(arm, p.stdout)
        except Exception as e:
            (dest / "void.json").write_text(json.dumps({"why": f"{type(e).__name__}: {e}", "seconds": round(time.time() - began)}))
            return f"void: {e}"
        snapshot(store, project, "add", "-A")
        (dest / "work.diff").write_text(snapshot(store, project, "diff", "--cached", "--binary", "HEAD"))
        (dest / "report.md").write_text(result.pop("report"))
        result.pop("texts")
        # Only Claude and Codex list each tool call, so for others whether the skill was read is unknown.
        if arm["skills"] and arm["agent"] != "agy":
            result["read_skill"] = all(re.search(rf'{s.name}/SKILL\.md|"skill": ?"{s.name}"', p.stdout) is not None for s in arm["skills"])
        if check := suite.check or next((c for c in [suite.tasks[task] / "check.sh"] if c.exists()), None):
            c = subprocess.run(["bash", check, suite.tasks[task]], cwd=project, capture_output=True, text=True, errors="replace")
            (dest / "check.txt").write_text(c.stdout + c.stderr)
            result["check"] = c.returncode == 0
        (dest / "run.json").write_text(json.dumps(result | {"seconds": round(seconds)}, indent=1))
    cost = f"${result['cost']:.2f}" if result["cost"] is not None else "no price"
    return f"{seconds / 60:.1f} min, {cost}"


def grade(suite: Suite, task: str, n: int, again: bool) -> str:
    dest = suite.out / "grades" / f"{task}-{n}"
    runs = {arm: d for (arm, m), d in suite.runs_of(task).items() if m == n and (d / "run.json").exists()}
    if len(runs) < 2:
        return "needs two finished arms"
    if not again and (dest / "grade.json").exists() and set(json.loads((dest / "names.json").read_text()).values()) == set(runs):
        return "already graded"
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    order = list(runs)
    random.shuffle(order)
    names = {f"V{i}": arm for i, arm in enumerate(order, 1)}
    (dest / "names.json").write_text(json.dumps(names))
    giveaways = {w for a in suite.arms.values() for w in [a["model"], *(s.name for s in a["skills"])]}
    hidden = re.compile("|".join(map(re.escape, sorted(giveaways, key=len, reverse=True))) + r"|\b(claude|codex|gemini|gpt|opus|sonnet|haiku|fable|astra|terra|neon|helium)\b[\w.-]*", re.I)
    with tempfile.TemporaryDirectory(prefix="grade-", ignore_cleanup_errors=True) as tmp:
        (versions := Path(tmp, "versions")).mkdir()
        Path(tmp, "tmp").mkdir()
        start(suite, task, Path(tmp, "start"))
        shutil.copy(suite.tasks[task] / "prompt.md", Path(tmp, "task.md"))
        for v, arm in names.items():
            shutil.copy(runs[arm] / "work.diff", versions / f"{v}.diff")
            for kind in ("report.md", "check.txt"):
                if (runs[arm] / kind).exists():
                    (versions / f"{v}.{kind}").write_text(hidden.sub("NAME", (runs[arm] / kind).read_text()))
        key = ""
        if (k := suite.tasks[task] / "key.md").exists():
            key = f"\nWhat's known about a good result, as evidence and not a ceiling:\n{k.read_text().strip()}\n"
        prompt = PROMPT.format(decision=suite.decision, dir=tmp, names=", ".join(names), key=key)
        (dest / "prompt.md").write_text(prompt)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "CODEX"))} | {"TMPDIR": f"{tmp}/tmp"}
        for _ in range(2):
            try:
                p = subprocess.run(command(suite.grader, prompt), cwd=tmp, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", env=env, timeout=suite.timeout)
                (dest / "transcript.jsonl").write_text(p.stdout)
                got = read(suite.grader, p.stdout)
                # A grader woken by a background command can end on a message after its grade.
                text = next(t for t in [got["report"], *reversed(got["texts"])] if "```json" in t)
                marks, _ = json.JSONDecoder().raw_decode(text[text.rindex("```json") + 7:].lstrip())  # allows a stray closing brace
                if set(marks["versions"]) != set(names):
                    raise ValueError(f"graded {sorted(marks['versions'])}")
            except Exception as e:
                why = f"{type(e).__name__}: {str(e)[-300:]}"
                continue
            (dest / "grade.md").write_text(text)
            (dest / "grade.json").write_text(json.dumps({"arms": {names[v]: m for v, m in marks["versions"].items()}, "cost": got["cost"]}, indent=1))
            return " ".join(f"{names[v]} {m['score']}" for v, m in marks["versions"].items())
    return f"no grade: {why}"


def report(suite: Suite) -> str:
    done, marks, void = defaultdict(list), defaultdict(dict), 0
    for task in suite.tasks:
        for (arm, n), d in suite.runs_of(task).items():
            void += (d / "void.json").exists()
            if (d / "run.json").exists():
                done[arm].append((task, json.loads((d / "run.json").read_text())))
            g = suite.out / "grades" / f"{task}-{n}" / "grade.json"
            if g.exists() and arm in (x := json.loads(g.read_text())["arms"]):
                marks[arm][task, n] = x[arm]
    mean = lambda xs, f: f.format(sum(xs) / len(xs)) if (xs := [x for x in xs if x is not None]) else "-"
    count = lambda xs: f"{sum(xs)}/{len(xs)}" if xs else "-"
    lines = [f"**{suite.question}**", "", "| Arm | Score | Accepted | Check passed | Serious | Minor | Avg cost | Avg time | Read the skill |", "|---|---|---|---|---|---|---|---|---|"]
    for arm in suite.arms:
        rs, ms = [r for _, r in done[arm]], list(marks[arm].values())
        lines.append(f"| {arm} | {mean([m['score'] for m in ms], '{:.1f}')} | {count([bool(m['accept']) for m in ms])} | {count([r['check'] for r in rs if 'check' in r])} | {sum(len(m['serious']) for m in ms)} | {sum(len(m['minor']) for m in ms)} | {mean([r['cost'] for r in rs], '${:.2f}')} | {mean([r['seconds'] / 60 for r in rs], '{:.1f} min')} | {count([r['read_skill'] for r in rs if 'read_skill' in r])} |")
    lines += ["", f"{len(suite.tasks)} tasks, {sum(map(len, done.values()))} finished runs, {void} void.", "", "| Task | " + " | ".join(suite.arms) + " |", "|---" * (len(suite.arms) + 1) + "|"]
    for task in suite.tasks:
        cells = []
        for arm in suite.arms:
            score = ", ".join(str(marks[arm][k]["score"]) for k in sorted(marks[arm]) if k[0] == task) or "-"
            checks = [r["check"] for t, r in done[arm] if t == task and "check" in r]
            cells.append(score + (f" (check {count(checks)})" if checks else ""))
        lines.append(f"| {task} | " + " | ".join(cells) + " |")
    lines += ["", "Serious problems, to open before believing a score:", ""]
    lines += [f"- {task}, {arm}, run {n}: {s}" for arm in suite.arms for (task, n), m in sorted(marks[arm].items()) for s in m["serious"]]
    return "\n".join(lines) + "\n"


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("action", choices=["run", "grade", "report"])
    p.add_argument("suite", type=Path)
    p.add_argument("--task", action="append", help="only this task; repeatable")
    p.add_argument("--arm", action="append", help="only this arm, for run; repeatable")
    p.add_argument("--again", action="store_true", help="grade again what already has a grade")
    a = p.parse_args()
    suite = Suite(a.suite)
    if not suite.tasks:
        p.error("the suite has no tasks")
    if unknown := set(a.task or []) - set(suite.tasks) | set(a.arm or []) - set(suite.arms):
        p.error(f"the suite has no {', '.join(sorted(unknown))}")
    os.umask(0o077)  # transcripts can hold private text
    say = lambda what, result: print(f"{what}: {result}", flush=True)
    tasks = a.task or list(suite.tasks)
    if a.action == "run":
        if not shutil.which("bwrap"):
            p.error("run needs bwrap, which hides the answers and your own setup from each run")
        todo = [(t, arm, d) for t in tasks for (arm, _), d in suite.runs_of(t).items() if arm in (a.arm or suite.arms) and not (d / "run.json").exists()]
        print(f"{len(todo)} runs, {suite.jobs} at once. Results: {suite.out}", flush=True)
        with ThreadPoolExecutor(suite.jobs) as pool:
            list(pool.map(lambda j: say(f"{j[0]} {j[2].name}", do(suite, *j)), todo))
    elif a.action == "grade":
        with ThreadPoolExecutor(suite.jobs) as pool:
            list(pool.map(lambda j: say(f"{j[0]}-{j[1]}", grade(suite, *j, a.again)), [(t, n) for t in tasks for n in range(1, suite.runs + 1)]))
    if a.action != "run":
        text = report(suite)
        (suite.out / "report.md").write_text(text)
        print(text)


if __name__ == "__main__":
    sys.exit(main())

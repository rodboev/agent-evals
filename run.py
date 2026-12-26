#!/usr/bin/env python3
"""Run the same tasks with each version of a skill, prompt, or model, then have graders judge the results side by side.

  run.py run SUITE      do every task with every arm; finished runs are kept, void ones rerun
                        (try one first with --task and --arm)
  run.py grade SUITE    grade each task's finished work, names removed; an arm added later is graded
                        beside the first two arms from outside the grader's provider,
                        or beside every arm when kind is "find"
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
  kind = "find"         # optional: for work that lists problems, such as a review; the score is
                        # the share of the real problems any arm raised, out of 10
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

jobs, timeout in seconds, and results are optional. So are graders, each a [graders.name] with agent, model, and effort; without any, Sonnet grades alone. Models favor their own provider's work, so when arms come from several providers and graders do too, an arm's score comes only from the others. Comparing arms from two providers takes graders from all three, so that at least one grades both.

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
GRADERS = {"sonnet": {"agent": "claude", "model": "claude-sonnet-5-6", "effort": "medium"}}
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

FIND = """Several agents each looked for problems in the same work, alone and from the same starting files. Judge what each one raised.

{decision}

The task they were given is {dir}/task.md. The project as they started is {dir}/start. Each version is {dir}/versions/V#.report.md (its last message), with {dir}/versions/V#.diff (any files it changed). Versions: {names}
{key}
Merge everything the versions raised into one list of distinct problems, and add any problem named above that none raised. Check each against the project, running code in a copy under $TMPDIR where that settles it. Judge from the project, never from how many versions agree. Call a problem `real` when it happens and its owner would fix it, `minor` when it's true but its owner could leave it, and `wrong` when it isn't true. Name every version that raised it, counting one that describes the same cause in other words.

End with one ```json block: {{"findings": [{{"problem": "...", "verdict": "real", "evidence": "file:line and what goes wrong", "raised": ["V1"]}}]}}"""


class Suite:
    def __init__(self, path: Path):
        self.dir = path.resolve()
        c = tomllib.loads((self.dir / "suite.toml").read_text())
        self.question, self.decision = c["question"], c["decision"]
        self.kind = c.get("kind", "work")
        if self.kind not in ("work", "find"):
            raise SystemExit(f"unknown kind {self.kind}: use work or find")
        self.arms, self.runs = c["arms"], c.get("runs", 1)
        self.graders = c.get("graders", GRADERS)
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
        real_paths = {os.path.realpath(f) for f in found}
        # A mise shim leads to mise itself, which also starts every other tool, so cover the versions it installed.
        if any(Path(r).name == "mise" for r in real_paths):
            real_paths = {r for r in real_paths if Path(r).name != "mise"}
            real_paths |= {os.path.realpath(f) for f in (HOME / ".local/share/mise/installs" / stub.name).glob(f"**/{stub.name}") if f.is_file()}
        for real in real_paths:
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


def grade(suite: Suite, task: str, n: int, name: str, again: bool) -> str:
    grader, folder = suite.graders[name], suite.out / "grades" / f"{task}-{n}" / name
    runs = {arm: d for (arm, m), d in suite.runs_of(task).items() if m == n and (d / "run.json").exists()}
    if again:
        shutil.rmtree(folder, ignore_errors=True)
    graded = {arm for f in folder.glob("*/grade.json") for arm in json.loads(f.read_text())["arms"]}
    if graded:
        new = [arm for arm in runs if arm not in graded]
        if not new:
            return "already graded"
        # Arms graded before show how strict this round is, which only another provider's arms can.
        # When finding problems they all stay, since the score is a share of what every arm raised.
        old = sorted((arm for arm in runs if arm in graded), key=lambda arm: suite.arms[arm]["agent"] == grader["agent"])
        runs = {arm: runs[arm] for arm in new + (old if suite.kind == "find" else old[:2])}
    if len(runs) < 2:
        return "needs two finished arms"
    dest = folder / str(1 + len(list(folder.glob("*/grade.json"))))
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    order = list(runs)
    random.shuffle(order)
    names = {f"V{i}": arm for i, arm in enumerate(order, 1)}
    (dest / "names.json").write_text(json.dumps(names))
    giveaways = {w for a in suite.arms.values() for w in [a["model"], *(s.name for s in a["skills"])]}
    hidden = re.compile("|".join(map(re.escape, sorted(giveaways, key=len, reverse=True))) + r"|\b(claude|codex|gemini|gpt|opus|sonnet|haiku|fable|astra|terra|neon|helium)\b[\w.-]*", re.I)
    with tempfile.TemporaryDirectory(prefix="grade-", ignore_cleanup_errors=True) as tmp, tempfile.TemporaryDirectory(prefix="scratch-", ignore_cleanup_errors=True) as scratch:
        (versions := Path(tmp, "versions")).mkdir()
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
        prompt = (FIND if suite.kind == "find" else PROMPT).format(decision=suite.decision, dir=PROJECT, names=", ".join(names), key=key)
        (dest / "prompt.md").write_text(prompt)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "CODEX"))}
        box = sandbox(suite, task, Path(tmp), Path(scratch))
        for _ in range(2):
            try:
                p = subprocess.run(box + command(grader, prompt), stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", env=env, timeout=suite.timeout)
                (dest / "transcript.jsonl").write_text(p.stdout)
                got = read(grader, p.stdout)
                # A grader woken by a background command can end on a message after its grade.
                text = next(t for t in [got["report"], *reversed(got["texts"])] if "```json" in t)
                marks, _ = json.JSONDecoder().raw_decode(text[text.rindex("```json") + 7:].lstrip())  # allows a stray closing brace
                versions = found(marks["findings"], names) if suite.kind == "find" else marks["versions"]
                if set(versions) != set(names):
                    raise ValueError(f"graded {sorted(versions)}")
            except Exception as e:
                why = f"{type(e).__name__}: {str(e)[-300:]}"
                continue
            (dest / "grade.md").write_text(text)
            (dest / "grade.json").write_text(json.dumps({"arms": {names[v]: m for v, m in versions.items()}, "findings": marks.get("findings"), "cost": got["cost"]}, indent=1))
            return " ".join(f"{names[v]} {m['score']}" for v, m in versions.items())
    return f"no grade: {why}"


def found(findings: list[dict], names: dict[str, str]) -> dict[str, dict]:
    """Score each version by its share of the real problems; a task with none has no score."""
    if stray := {v for f in findings for v in f["raised"]} - set(names) or {f["verdict"] for f in findings} - {"real", "minor", "wrong"}:
        raise ValueError(f"unknown {sorted(stray)}")
    real = [f for f in findings if f["verdict"] == "real"]
    return {v: {"score": round(10 * sum(v in f["raised"] for f in real) / len(real), 2) if real else None, "wrong": [f["problem"] for f in findings if f["verdict"] == "wrong" and v in f["raised"]]} for v in names}


def compile_scores(suite: Suite, marks: list[tuple], passes: int = 500) -> tuple[dict[str, float], dict[str, float], dict[tuple, float]]:
    """Give each arm one score from graders outside its provider, each grader its lean toward its own, and each grading its level.

    A strict grader would drag down only the arms it may grade, so each grading (one grader, one task, one round) gets its own level,
    and an arm's score is how far it sits from that level, averaged, on top of the average level.
    """
    own = lambda grader, arm: suite.graders[grader]["agent"] == suite.arms[arm]["agent"]
    used = [m for m in marks if not own(m[2], m[4])]
    # With no outside grader for some arm, its own provider's is all there is.
    # When every arm is from one provider, a grader's lean toward it can't favor one arm over another.
    if {m[4] for m in used} != {m[4] for m in marks} or len({suite.arms[m[4]]["agent"] for m in marks}) == 1:
        used = marks
    level, arm_gap = {}, {m[4]: 0.0 for m in used}
    for _ in range(passes):
        for key in {m[:4] for m in used}:
            level[key] = mean([m[5]["score"] - arm_gap[m[4]] for m in used if m[:4] == key])
        for arm in arm_gap:
            arm_gap[arm] = mean([m[5]["score"] - level[m[:4]] for m in used if m[4] == arm])
    shift = mean(level.values()) if level else 0
    lean = {}
    if used is not marks:
        for g in suite.graders:
            if gaps := [m[5]["score"] - level[m[:4]] - arm_gap[m[4]] for m in marks if m[2] == g and own(g, m[4]) and m[:4] in level]:
                lean[g] = mean(gaps)
    return {arm: max(0, min(10, gap + shift)) for arm, gap in arm_gap.items()}, lean, level


def level_with_best(suite: Suite, marks: list[tuple], scores: dict[str, float]) -> set[str]:
    """Arms whose gap to the best could come from which tasks were picked: redraw the tasks 200 times, and see who's still behind in 95%."""
    by_task = defaultdict(list)
    for m in marks:
        by_task[m[0]].append(m)
    best, ahead, seen, draw = max(scores, key=scores.get), defaultdict(int), defaultdict(int), random.Random(1)
    for _ in range(200):
        picked = [((i, m[0]), *m[1:]) for i, t in enumerate(draw.choices(sorted(by_task), k=len(by_task))) for m in by_task[t]]
        again, _, _ = compile_scores(suite, picked, 50)
        for arm in again if best in again else []:
            seen[arm] += 1
            ahead[arm] += again[arm] < again[best]
    return {arm for arm in scores if ahead[arm] < 0.95 * seen[arm] or not seen[arm]}


def mean(xs) -> float:
    xs = list(xs)
    return sum(xs) / len(xs)


def report(suite: Suite) -> str:
    done, marks, void = defaultdict(list), [], 0
    for task in suite.tasks:
        for (arm, n), d in suite.runs_of(task).items():
            void += (d / "void.json").exists()
            if (d / "run.json").exists():
                done[arm].append((task, json.loads((d / "run.json").read_text())))
            for g in suite.graders:
                for f in sorted((suite.out / "grades" / f"{task}-{n}" / g).glob("*/grade.json")):
                    if arm in (x := json.loads(f.read_text())["arms"]):
                        marks.append((task, n, g, f.parent.name, arm, x[arm]))
    find = suite.kind == "find"
    alone = sorted({m[4] for m in marks} - {m[4] for m in marks if suite.graders[m[2]]["agent"] != suite.arms[m[4]]["agent"]})
    bad = "wrong" if find else "serious"
    scored = [m for m in marks if m[5]["score"] is not None]
    scores, lean, level = compile_scores(suite, scored)

    def evened(ms: list[tuple], same: int) -> list[float]:
        """Scores with each grading moved to the average level of its task or its grader, so a strict round doesn't lower the arms in it."""
        return [max(0, min(10, m[5]["score"] - level[m[:4]] + mean([level[k] for k in level if k[same] == m[same]]))) for m in ms if m[:4] in level]

    # Fewer tasks than this can't show how much the choice of task matters.
    tied = level_with_best(suite, scored, scores) if len({m[0] for m in scored}) >= 5 else set(scores)
    outside = lambda arm, among: [m for m in among if m[4] == arm and (not lean or suite.graders[m[2]]["agent"] != suite.arms[arm]["agent"])]
    show = lambda xs, f: f.format(mean(xs)) if (xs := [x for x in xs if x is not None]) else "-"
    count = lambda xs: f"{sum(xs)}/{len(xs)}" if xs else "-"
    lines = [f"**{suite.question}**", "", f"| Arm | Score | Tied with best | Accepted | Check passed | {bad.capitalize()} per run | Avg cost | Avg time | Read the skill |", "|---|---|---|---|---|---|---|---|---|"]
    for arm in suite.arms:
        rs, ms = [r for _, r in done[arm]], [m[5] for m in outside(arm, marks)]
        score = f"{scores[arm]:.1f}" if arm in scores else "-"
        lines.append(f"| {arm} | {score} | {'yes' if arm in tied else 'no'} | {count([bool(m['accept']) for m in ms if 'accept' in m])} | {count([r['check'] for r in rs if 'check' in r])} | {show([len(m[bad]) for m in ms], '{:.1f}')} | {show([r['cost'] for r in rs], '${:.2f}')} | {show([r['seconds'] / 60 for r in rs], '{:.1f} min')} | {count([r['read_skill'] for r in rs if 'read_skill' in r])} |")
    lines += ["", f"{len(suite.tasks)} tasks, {sum(map(len, done.values()))} finished runs, {void} void."]
    if len({m[0] for m in scored}) < 5:
        lines += ["", "Fewer than five scored tasks, so no gap here is sure."]
    if alone and len({a["agent"] for a in suite.arms.values()}) > 1:
        lines += ["", f"Only its own provider graded {', '.join(alone)}, so every score here counts graders judging their own provider. Add graders from other providers."]
    if len(suite.graders) > 1:
        lines += ["", "Each grader's own scores" + (", with * where it graded its own provider:" if lean else ":"), "", "| Arm | " + " | ".join(suite.graders) + " |", "|---" * (len(suite.graders) + 1) + "|"]
        for arm in suite.arms:
            cells = [show(evened([m for m in scored if (m[2], m[4]) == (g, arm)], 2), "{:.1f}") + ("*" if lean and suite.graders[g]["agent"] == suite.arms[arm]["agent"] else "") for g in suite.graders]
            lines.append(f"| {arm} | " + " | ".join(cells) + " |")
        if lean:
            lines += ["", "Points each grader adds for its own provider: " + ", ".join(f"{g} {x:+.1f}" for g, x in lean.items()) + "."]
    lines += ["", "| Task | " + " | ".join(suite.arms) + " |", "|---" * (len(suite.arms) + 1) + "|"]
    for task in suite.tasks:
        cells = []
        for arm in suite.arms:
            score = show(evened([m for m in outside(arm, scored) if m[0] == task], 0), "{:.1f}")
            checks = [r["check"] for t, r in done[arm] if t == task and "check" in r]
            cells.append(score + (f" (check {count(checks)})" if checks else ""))
        lines.append(f"| {task} | " + " | ".join(cells) + " |")
    lines += ["", f"{'Wrong claims' if find else 'Serious problems'}, to open before believing a score:", ""]
    lines += [f"- {task}, {arm}, run {n}, by {g}: {x}" for task, n, g, _, arm, m in marks for x in m[bad]]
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
            list(pool.map(lambda j: say(f"{j[0]}-{j[1]} {j[2]}", grade(suite, *j, a.again)), [(t, n, g) for t in tasks for n in range(1, suite.runs + 1) for g in suite.graders]))
    if a.action != "run":
        text = report(suite)
        (suite.out / "report.md").write_text(text)
        print(text)


if __name__ == "__main__":
    sys.exit(main())

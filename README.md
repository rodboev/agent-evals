# skill-evals

Finds out whether a skill, prompt, or model does its job, by running it on real past work beside what it would replace. One grader then judges the results side by side without knowing which is which, so a change can be better, worse, or partly better instead of only pass or fail.

- `SKILL.md` is the guide an agent follows: how to pick tasks, run them, check the grades, and decide what to do next.
- `run.py` does the runs, the grading, and the comparison table.

Tasks and results stay with the skill they test, so nothing from a private repository belongs here.

## Run a suite

You need Linux, Python 3.11 or newer, git, `bwrap`, and a signed-in `claude`, `codex`, or `agy`.

```bash
python3 run.py run path/to/suite --task one-task --arm one-arm   # try one run first
python3 run.py run path/to/suite                                 # the rest; finished runs are kept
python3 run.py grade path/to/suite                               # grade, then print the table
python3 run.py report path/to/suite                              # print the table again
```

## Write a suite

A suite is a folder:

```
suite.toml
tasks/{task}/prompt.md    what the agent is asked, worded as real work
tasks/{task}/files/       optional: starting files, added to the shared ones
tasks/{task}/setup.sh     optional: finishes the starting project, such as by cloning a repository
tasks/{task}/key.md       optional: what's known about a good result; only the grader sees it
tasks/{task}/check.sh     optional: run in the finished project; exit 0 passes
tasks/{task}/stubs/gh     optional: stands in for a real program and gives recorded answers
```

`suite.toml` compares the arms. Paths are relative to the suite:

```toml
question = "Does the greeting skill make greetings friendlier?"
decision = "Report whether each greeting suits the person it's for."  # told to the grader, which never sees the question
files = "base"          # optional: the starting project every task shares
check = "check.sh"      # optional: one check for every task, given the task's folder
hide = ["~/code"]       # optional: other folders a run must not read
runs = 1                # runs of each task by each arm

[arms.old]
agent = "claude"        # claude, codex, or agy
model = "claude-opus-5-6"
effort = "medium"

[arms.new]
agent = "claude"
model = "claude-opus-5-6"
effort = "medium"
skills = ["../skills/greeting"]   # installed in the project
before = "note.md"                # optional: text put ahead of the task
```

`jobs`, `timeout` in seconds, `results`, and a `[grader]` table with `agent`, `model`, and `effort` are optional too.

## What each run can see

Every arm gets the same project at the same path, and differs only in what its table sets. The suite, the results, the other arms' skills, past sessions, and your own skills, instructions, hooks, and MCP servers are hidden, and web search is off. The network still works, so a task whose answer is online needs a stub for the program that would fetch it.

A run that fails to finish is void. It's never scored, and the next `run` repeats it.

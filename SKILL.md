---
name: evals
description: Use when testing whether a skill, a prompt, an instruction, a model, or an effort level does its job, when comparing two versions of one, or when deciding what to do with such a test's result.
---

# Evals

Test a change on real past work, beside what it replaces, and let someone who doesn't know which is which judge the results.

An **arm** is one version under test: a wording, a model, or an effort. A **task** is one piece of real work every arm does.

## Ask

- Write one question whose answer changes what you'd do, and what you'd do for each answer.
- When a failure raised the question, trace it first: who acted, what they were given, and whether the rule was skipped, ran and failed, or can't do the job. Test the sentence that agent reads, through that agent. When the question is whether a step happens at all, run the whole process that should start it.
- Find what was already tried for the same problem, what each attempt fixed and broke, and why it was dropped. A change that brings one back needs a task showing its old failure doesn't return.
- List each behavior the change should alter and each it could break.
- Skip the test when saved results or a plain reading already answer it.
- Tell the user the arms, runs, expected time, and cost as the first run starts.

## Find tasks

Have an agent other than the change's author search past sessions, merged fixes, and issues, reading what the acting agent actually received.

- Take the fewest tasks that show every behavior you listed, at least one of them a behavior the change could break.
- Show the user one line per task before any run: what really happened, and why it separates the arms.
- When comparing models or efforts, don't pick tasks by how one of them did, since that favors the others. A test of a fix needs tasks where the old wording failed.
- Start each task at the last moment before the decision under test, with everything the agent had in view then, and stop it once the decision is made.
- Drop a task you can't recreate faithfully, and record why.
- When no past work fits, build a task shaped like real use, and say it's made up.

## Say what's right

Before any arm runs, write what a good result does on each task, as an outcome rather than a route.

- Take it from evidence no arm produced: the maintainer's fix, the issue's ask, or what users then hit. A merged fix shows only that it passed review, so a better answer beats it.
- Mark each task as clear-cut, with a key that settles it, or judged, with the evidence the grader weighs.
- Mark which expectations a person asked for and which an agent added. Losing an added one counts only when a user would miss it.
- Don't count nobody having complained as evidence.

## Run

`run.py`, beside this file, does the runs, grading, and table; `run.py --help` describes a suite.

- Give every arm the same task, starting files, tools, and limits, and change one thing between arms.
- Start the agent as real work starts it, with its hooks, role, and opening message.
- Hide the key, the other arms, and everything newer than the task, web access to it included. Replace each outside service with the answers it gave then.
- Start one run first. Check that it has what the real run had, then start the rest at once.
- Run each task once per arm. Repeat only a result too close to decide, or one that varies between runs.
- Record each run's output, transcript, time, tokens, and list price.

A run that couldn't start, lacked something the real one had, saw the answer, or noticed the test is void: fix the cause and rerun it. Never score it.

## Confirm the test works

When the change fixes a failure, the old arm must show it. The real run counts as the old arm when nothing but the change differs. When a rerun of the old arm passes, the task shows nothing: find what differs from the real run, or drop the task. A failure that happens only sometimes needs enough runs to see its rate.

## Grade

- Tell the grader what the decision turns on, without naming the change, and have it report on that.
- Regrade saved work when only the grading was wrong; rerun the arms only when their work was.
- Give each grader every arm's work on a task, side by side, in random order and with names removed. Models favor their own provider's work, so when arms come from different providers, score each only with graders from the others, corrected for how strict each grader is. When every arm comes from one provider, use graders from two and count both. Show every grader's scores beside that number.
- Graders differ in what they punish: one marks down what's missing, another what's extra. Ask for the two separately, and when graders pick different winners, settle it from the evidence or call it undecided.
- Have it read the work in full, run what it needs to, and report for each arm what it does well, what's wrong, how serious each problem is, a score, and whether it would accept the work. Every problem cites its evidence.
- Count wrong claims and needless additions against an arm, as well as what it missed. A fault the project already had counts only against an arm that makes it worse.
- Let a check decide alone only on a clear-cut task. On a judged one, give its result to the grader as evidence, produced the same way for every arm.
- When the work is a list of problems, such as a review, score each arm by its share of the real problems any arm raised, and count its wrong claims beside that.
- Compare scores only within one grading. Across gradings, compare each arm's gap to an arm both graded. To add an arm later, grade it beside arms already graded instead of grading everything again.

## Check the grades

Before believing a result, open the work behind every serious problem and every score that decides it. When a grade is wrong, fix what misled the grader and grade every arm of that task again. Report any grade you changed by hand, and the result without the change.

## Decide

Read the transcripts of the runs that decide the result, and name what drove them.

- **Keep** the change when it fixes what it should and breaks nothing listed.
- **Re-examine** the task, setup, and grading when a result has no cause you can name, or every arm does the same.
- **Keep part** when it helps without fully working: keep what helped, and propose what to try next.
- **Revise** when it still fails and the transcripts show why. Restate the principle rather than adding a clause for the failing task, then rerun the tasks it can affect. When the reason an earlier version was dropped turns out wrong, compare that version again too.
- **Ask for new ideas** from a fresh agent, given the failures and none of your theories, when revisions stop helping or the wording keeps growing.
- **Revert** when the evidence shows the idea is wrong or its cost exceeds its gain. One failed wording shows neither.
- **Repeat once** when it's too close to call: the gap could come from which tasks were picked or who graded. If it still is, take the simpler or cheaper arm.

After shipping, check real runs for the same behavior. Change one thing at a time and record when, so those runs can show what it did. What happens there outranks the test.

## Report

- Lead with the decision, then one table: each arm's score, how many results you'd accept, serious problems, average cost, and average time. Keep every arm tried so far in that table, and show the text of every wording tried.
- Say how many tasks and runs it rests on, what was void, and what it can't show.
- Save the question, tasks, keys, grades, and result beside the skill they test, so the next change can rerun them. Delete copies of repositories and build output.
- Retire a task once the skill no longer creates its situation.

# agent-evals

You changed a skill, or switched models. The agent's next run looked better. Was it the change, or luck?

agent-evals answers that with your own past work. It finds the moments the change is meant to fix, replays each one with the old version and the new, and hands both results to a grader that doesn't know which is which. You get one table: how good each version's work was, whether you'd accept it, what went wrong, and what it cost in dollars and minutes.

Most eval tools ask whether a run passed, but a skill can pass every test and still make things worse. In our first trial, a database skill passed all five of its tests, one more than the agent managed without it. The side-by-side grading showed what the tests missed: the skill was also adding speed benchmarks to ordinary features nobody had asked to speed up.

A score is only useful if you know what to do with it. The guide tells your agent when to keep a change, keep part of it, reword it, question the test itself, or drop the idea, and when to stop rewording and ask someone fresh. It comes from dozens of real rounds of testing skills, including the ones that fooled us.

It works for a skill, a prompt, a single sentence, or a choice of model, with Claude, Codex, and Gemini. To start, point your agent at [SKILL.md](SKILL.md) and tell it which change you doubt.

We used it to pick the model for each job in our own coding workflow, from planning to review: [see the scores](https://rodboev.github.io/agent-evals/).

Every trial we run, including the ones that don't go our way, is written up in [Discussions](https://github.com/rodboev/agent-evals/discussions).

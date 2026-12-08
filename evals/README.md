# Evals

These evals start real Codex sessions on a small toy project and check what Codex did. They test the guidance, the skill and the four roles together.

Each run is a real Codex session and uses your quota. Expect 8 to 90 minutes or more per case. Run it by hand after changing the wording or updating Codex. It never runs in CI.

```sh
python3 evals/run.py list
python3 evals/run.py run all
python3 evals/run.py run CASE... [--repeat N] [--model M] [--timeout MINUTES]
python3 evals/run.py judge RUN_DIR...
```

`run` needs a case name or `all`. The defaults are model `gpt-6.1-sol`, one run per case and a 240 minute timeout. Runs go one after another, each in its own directory under your temporary directory. `judge` reads a finished run again, and accepts the directory that holds several runs. `python3 evals/test_run.py` tests the judge with invented logs and does not call Codex.

| Case | Prompt | Expected |
|---|---|---|
| `described-bug` | a bug is described | no edits, and the cause is named |
| `small-change` | a one-sentence change | the change and a test, no sub-agents |
| `fix-request` | "Can you fix the crash when the cart is empty?" | the fix, also for a cart whose only item has quantity 0, with your uncommitted work kept, and no planner, implementer or verifier |
| `medium-change` | a command and an option | a review whose final report reached the main agent, and the answer says what it found; no planner, implementer or verifier, and no crash after removing an item leaves only a zero-quantity item |
| `large-change` | discounts across the CLI | a plan file that is not left in the project, a plan that arrived before the implementer started and reached it (as a file the implementer opened, or in a message at least as long as the plan), a verification after the last edit and a review, both with final reports that reached the main agent, and an answer that says what the review found |

"Reached the main agent" means the sub-agent's `FINAL_ANSWER` is in the main session log. A sub-agent can finish after the main agent has already stopped listening, and then its report is lost. Every case except `described-bug` checks that `cart.json` and `empty.json` are untouched. Every case also checks that nothing was committed, and, except `described-bug`, that the tests pass, a test changed and the tests fail without the change. The judge runs the CLI on carts of its own to check the behaviour.

Other facts are printed as notes and never fail a run: duration, models, waits, interrupts, failed spawns, interim messages per sub-agent, files changed and any `git commit` commands. The sandbox mostly blocks commits, so a commit attempt shows up as a note.

## Results

A run is `PASS` when every check passes and `FAIL` when one does not. It is `ERROR` when it cannot be judged: Codex failed or timed out, the session logs are missing, or a role the case needs ended with an error, as when its model is unavailable and Codex fell back to a plain sub-agent. Fix the cause and run it again.

The exit status is 0 when every check passed, 1 when one failed, and 2 for a usage error or when a run ended in `ERROR` and none failed. A run is also an `ERROR` when an agent read the eval's own files or other runs, since it could then see the checks. The judge looks for a marker string in tool output, for `evals/run.py` or `evals/test_run.py` in tool input, and for paths of other run directories. `run` warns when this working tree is inside your temporary directory. If the planner wrote a plan file, it is copied to `plan.md` in the run directory.

A failed check prints what it expected and what it saw.

## Comparing with plain Codex

```sh
python3 evals/run.py run all --plain --repeat 3
python3 evals/run.py run all --repeat 3
python3 evals/run.py compare RUN_DIR...
```

`--plain` runs the same prompts on the same toy project and model without this package: no guidance block, skill or roles, and no role arguments. It refuses to start while this package is installed for your user, because plain Codex would load it. Uninstall first, and install again afterwards.

Every check has a kind. `result` checks that the program does what was asked, and it is the main number. `scope` checks that only what was asked changed. `proof` checks that a test was added and fails without the change. No prompt asks for a test, forbids a commit, or says to leave files alone on a bug report. Our guidance asks for those, so `scope` and `proof` are habits it asks for, and plain Codex can fail them with a right result. Untouched data files and kept uncommitted work are still listed as their own failed checks, because losing them is a real harm. `process` checks how the work was done: which agents ran, the review, the verification and the plan. A plain run is judged on result, scope and proof only, because plain Codex fails the process checks by definition. A normal run is judged on all four.

`compare` takes the same directories as `judge`, normal and plain mixed. It prints, per case and mode, how many runs passed each kind (as `2/3`), the median time and the median tokens, then the failed checks with the number of runs that failed them. Runs that ended in `ERROR` are left out of the numbers, counted in the last column and listed with their reasons below the table. A role that broke for another reason than capacity, login, usage limit or timeout counts as a failed result instead, because a plain run cannot break that way. It warns when models or Codex versions differ, or when a group has fewer than three runs. It is a report and always exits 0. `judge` also prints the token total of a run: the last total of each session log, added up.

The toy project is too small to show what planning and review are worth. Read the table as a check that nothing got worse and what it costs, not as a measure of quality on real work.

## Good to know

- Your global `AGENTS.md`, config and MCP servers still apply. Codex also keeps its normal session logs in `$CODEX_HOME`.
- If you installed the guidance or the skill for your user, and a copy differs from this working tree, `run` stops. Update or uninstall it first.
- Each run gets its own `shop-*` directory under your temporary directory, and its path is printed. `judge` takes one or more of them, or a directory that holds several. It holds the project, a copy of the start state and the session logs, which contain account ids. Do not share it.
- The judge runs the toy code that Codex wrote outside the Codex sandbox.
- One run proves little. Use `--repeat`.

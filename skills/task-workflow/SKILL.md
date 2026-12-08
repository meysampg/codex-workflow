---
name: task-workflow
description: Explore, plan, implement, verify and report on a multi-step change by delegating to planner, implementer, verifier and reviewer sub-agents. Use when a change needs a design decision, spans several components, or touches data migrations, money, authentication or a public contract, and when resuming a task recorded in .task-state/.
---

# Task workflow

You are the main agent. You own the goal, the decisions and the conversation; sub-agents carry out the phases. This skill explicitly instructs you to spawn sub-agents in steps 1 to 4. Spawn them without asking, and write each message as [Handing work to a sub-agent](#handing-work-to-a-sub-agent) says. If you are a sub-agent yourself, skip this skill and do your assigned task.

Track the five steps with `update_plan` when you have it. Each step is finished only when its **Done when** line is true.

## 1. Explore

Trace the code the change touches, from entry point to effect. Find the helpers to reuse, the tests that cover it, the repository's own instructions, and the command that runs it. Read for yourself every file you will base a decision on. Spawn sub-agents (`agent_type: "explorer"`) only for a search across more files than you would open yourself, never for files you have read: one question each, in parallel, three at most. Wait for the `FINAL_ANSWER` of each before step 2.

Write the **acceptance list**: each thing the user asked for, stated as an observable condition, with the command or observation that proves it.

Record the **baseline**: `git status --short`, the current commit, and the result of the relevant tests before any edit.

If an answer only the user has would change what gets built, ask now and end the turn. Settle everything else yourself and note the assumption.

**Done when** you can name the files to change, every requirement is on the acceptance list with a check, and the baseline is recorded.

## 2. Plan

Spawn `planner`. It chooses a file outside the repository, writes the plan there and replies with the path. Read the whole file, check it against the code it cites, and correct it in the file.

Show the user the plan and end the turn when any of these holds:

- they asked to see a plan first
- the plan chooses between approaches whose difference they would notice
- a step is irreversible or changes a public contract in a way they did not ask for

Give the approach, the steps and your recommendation, and ask for a go-ahead in the final message. A timed question tool can return without an answer, and that is not approval. In every other case, state the approach in one sentence and continue.

**Done when** every acceptance condition maps to a plan step, every step names its files, and no decision is open.

## 3. Implement

Spawn one `implementer`. Use several in parallel only for slices that share no files, three at most, because all agents write to the same working tree. Leave their files alone while they run.

When they finish, read the whole diff yourself, including untracked files. Their report is a claim and the diff is the evidence. If a discovery breaks the approach, return to step 2 with the new fact.

**Done when** every plan step is in the diff, and everything in the diff that was not in the baseline belongs to a plan step.

## 4. Verify and review

After the last implementer finishes, spawn `verifier` and `reviewer` in parallel.

Confirm each finding in the code. Send the real ones back to the same implementer in one batch with `followup_task`. Then have `verifier` rerun every check the fix could affect, and have `reviewer` look again if the fix went beyond the lines a finding named. If the same condition still fails after three rounds, stop and report it with the evidence.

For a plan with several slices that depend on each other, repeat steps 3 and 4 for each slice.

**Done when** the `FINAL_ANSWER` of both `verifier` and `reviewer` has arrived, every acceptance condition has a PASS backed by output no later edit could have changed, or is marked UNVERIFIED with the reason, and every finding is fixed or dismissed with a reason.

## 5. Report

Reread the original request and account for each part of it. Tell the user the outcome first, then how it was verified, a line that starts with `Review:` and says what the reviewer found and what became of each finding, the assumptions you made, and anything failed, unverified or left over. If the verification or the review was not finished by its sub-agent, say so and why.

## Handing work to a sub-agent

Call `spawn_agent` with `agent_type` set to the role and `fork_turns: "none"`. Both are needed: the default full-history fork keeps your own role and model. Leave `model` and `reasoning_effort` unset, because the role files choose them.

The sub-agent sees only your message. Write it in these tags:

```xml
<task>What this sub-agent must deliver, in one or two sentences.</task>
<user_request>The user's own words, copied in full, with later corrections.</user_request>
<context>
  <repository>Absolute path, the only place to look for code, and the commands that run and test the project.</repository>
  <files>Each path to read, and why it matters.</files>
  <facts>What you established, with file and line.</facts>
  <baseline>Commit, files already modified, tests already failing.</baseline>
</context>
<constraints>The user's limits, what is out of scope, and which files it may edit.</constraints>
<acceptance>Every condition, with the command or observation that proves it.</acceptance>
<plan>The absolute path of the plan file, to be read in full before any edit.</plan>
<report>What to send back, once, in the final reply and without send_message.</report>
```

- Copy the request and the acceptance list in whole. Pass the plan as its file, because retyping a plan shortens it. If the planner could not write a file, save its reply to one yourself.
- `implementer` gets every tag. `planner`, `verifier` and `reviewer` get every tag except `<plan>`. Keep the implementer's explanation out of the messages to `verifier` and `reviewer`, so that they judge for themselves. Write "none" in a tag that has nothing to say. An `explorer` needs only `<task>`, `<repository>`, `<files>` and `<report>`.
- The tags are labels, so paste code and logs unescaped.
- A `followup_task` goes to an agent that already has this context. Send only what is new, such as the findings to fix, each with its file, line and failure scenario.

| Role | Job | Edits files |
|---|---|---|
| `planner` | Turn the goal and findings into a plan with no open decisions | no |
| `implementer` | Carry out the plan, with its tests, and run the narrow checks | yes |
| `verifier` | Run the change and give PASS, FAIL or UNVERIFIED per condition, with output | no |
| `reviewer` | Find defects in the diff, each with a concrete failure scenario | no |

Wait with `wait_agent` and `timeout_ms: 600000`. It returns as soon as anything arrives, so a long timeout costs nothing. An agent has reported only when its `FINAL_ANSWER` arrives. A `MESSAGE` is not the report, even if it reads like one, and a timeout means the agent is still working: in both cases wait again. Start the next step only from the `FINAL_ANSWER`. Send a working agent nothing unless the user changed the task. Use `interrupt_agent` only when the user stops the work or the agent is doing the wrong task.

If a role is not available, use the first of these that works:

1. `spawn_agent` has no `agent_type` parameter or rejects the role, or the sub-agent starts and then ends with an error that its model is not supported: spawn a plain sub-agent with `fork_turns: "none"`, open `<task>` with that role's job, and say in `<constraints>` whether it may edit files. Use the plain form for that role for the rest of the task, and name the unavailable model in your report.
2. You cannot spawn at all: do the phase yourself to the same **Done when**. For review, reread the diff from the top as if someone else wrote it.

## State for long tasks

Keep a state file when the work will outlast this session: several waves, a wait on the user or an outside system, or a context that has already been compacted. Copy [state-template.md](state-template.md) to `.task-state/<short-name>.md` in the repository root, and create `.task-state/.gitignore` containing `*` so it stays out of commits. Only the main agent writes it, after every step.

To resume, read the state file, then compare it with `git status` and the diff. Where they disagree, the repository is right. Delete the state file once the task is reported complete.

# codex-workflow

[![Validate](https://github.com/meysampg/codex-workflow/actions/workflows/validate.yml/badge.svg)](https://github.com/meysampg/codex-workflow/actions/workflows/validate.yml)

codex-workflow makes OpenAI Codex behave more like Claude Code. It is for people who have to use Codex but are used to Claude Code's habits: assess before editing, ask before anything irreversible, have ordinary changes reviewed by a fresh sub-agent, and split large ones across planner, implementer, verifier and reviewer sub-agents. It installs one block of standing instructions, one skill and four sub-agent roles. It is an unofficial project and is not affiliated with OpenAI or Anthropic.

## TL;DR
It doesn't have any effect :)). Don't use it.

## What changes

- You describe a bug ("The export crashes on empty input"). Codex explains the cause and the fix it would make, and leaves your files alone until you say go.
- You ask for an ordinary feature or fix. Codex writes and runs it itself, then has a fresh reviewer sub-agent check the diff before it reports back. A small fix in one place skips the review.
- You ask for a large or risky change: a design decision, several components, data migrations, money, authentication or a public contract. Codex explores, then has a planner write the plan, an implementer make the change, and a verifier and a reviewer check it.
- Commits, pushes, new branches, pull requests and anything hard to undo wait for your yes.
- Answers open with the outcome and link the file and line behind each claim. Failed checks and skipped steps are stated plainly.

## Requirements

- The Codex CLI or desktop app (developed with codex-cli 0.174.0).
- git, and a POSIX shell: macOS or Linux. On Windows use WSL (untested).
- Python 3, only for `scripts/validate.sh` and the evals (3.9 or later).

## Quick start

1. Clone the repository.

   ```sh
   git clone https://github.com/meysampg/codex-workflow.git && cd codex-workflow
   ```

2. See what the installer would do. This writes nothing.

   ```sh
   sh scripts/install.sh --dry-run
   ```

3. Install for your user.

   ```sh
   sh scripts/install.sh
   ```

   Keep this folder: you run updates and uninstalls from it.

4. Start a new Codex session, since running sessions do not reload instructions. Then check that the guidance loaded. This makes no model call and needs no login, and it should print a number above zero.

   ```sh
   codex debug prompt-input hi | grep -c 'codex-workflow:begin'
   ```

Without the `grep`, the same command also lists `task-workflow` among the available skills.

## Try it

Describe a bug: `The checkout total is wrong when the cart is empty.` Expect a cause with file and line links, the fix Codex would make, and no edits.

Ask for an ordinary feature: `Add a --json option to the show command and a command that removes an item.` Expect Codex to write it with tests, then wait for one reviewer and tell you what the review found.

Ask for a large change: `Add percentage and fixed discount codes across the CLI, pricing and JSON storage, keeping old files readable.` Expect Codex to read the code, show you the plan if there is a real choice to make, then run the implementer, verifier and reviewer and report what was checked.

To call the skill yourself, start the message with `$task-workflow`.

## One repository instead of your whole account

```sh
sh scripts/install.sh --project /path/to/repo
```

Use the repository's top-level directory. This writes `AGENTS.md`, `.agents/skills` and `.codex/agents` inside it, plus a manifest, and you can commit them so the team gets the same setup. Codex loads project roles only for a trusted project. Run the load check from Quick start inside that repository. Choose one scope: with both installed, the guidance loads twice. To see whether that happened, run `codex debug prompt-input hi | grep -o 'codex-workflow:begin' | wc -l` in the repository: it should print 1.

## Update and uninstall

To update, run `git pull`, then the installer again. To remove everything, run the installer with `--uninstall`, and with the same `--project` option if you used one. `--dry-run` works with both. A user-scope uninstall leaves `~/.agents/skills` in place, since other skills may use it.

## What gets installed

| | User scope | Project scope |
|---|---|---|
| Guidance | `$CODEX_HOME/AGENTS.md` (default `~/.codex`) | `AGENTS.md` |
| Skill | `~/.agents/skills/task-workflow/` | `.agents/skills/task-workflow/` |
| Roles | `$CODEX_HOME/agents/*.toml` | `.codex/agents/*.toml` |
| Manifest | `$CODEX_HOME/codex-workflow.manifest` | `.codex/codex-workflow.manifest` |

- The installer never overwrites or deletes a file it did not create. If one is in the way, it lists them all and writes nothing. A file that is already identical to ours counts as ours.
- Your own `AGENTS.md` is kept. The guidance goes between two marker comments at the end and is removed on uninstall. A file with no final newline gets one on install and keeps it on uninstall. If `AGENTS.override.md` exists and is not empty, Codex reads it instead of `AGENTS.md`, so the block goes there.
- A file you edited after installing is kept on update and uninstall, and the installer says so.
- The manifest records the files it owns, so uninstall removes only those.
- A project install refuses locations that resolve outside the project, for example a symlinked `.codex`.
- The installer never edits `config.toml`.

## Models

| Role | Model | Effort | Edits files |
|---|---|---|---|
| `planner` | gpt-6.1-sol | high | no |
| `implementer` | gpt-6.1-sol | medium | yes |
| `verifier` | gpt-6-luna | medium | no |
| `reviewer` | gpt-6.1-sol | high | no |

These defaults avoid Astra and the 6.2 models so they suit Plus as well as Pro. Access depends on plan, seat and workspace, and on Enterprise and Edu an admin has to enable GPT-6.2, GPT-6.1 Sol and GPT-6 Luna (see https://learn.chatgpt.com/docs/pricing and https://learn.chatgpt.com/docs/models). If you have Astra, set `model = "gpt-6.2-astra"` in the installed `planner.toml` and `reviewer.toml`. `sh scripts/validate.sh` warns when a model is missing from `codex debug models`.

If a role's model is not available to you, Codex accepts the spawn and the sub-agent then ends with "model is not supported when using Codex with a ChatGPT account". The skill then falls back to a plain sub-agent on your session's model. Deleting the role's `model` line avoids the failed attempt, and the role then uses your session's model. Updates keep such edits and tell you the new version was not applied.

## Recommended settings

Add these by hand to `~/.codex/config.toml` if you want them. The default reasoning effort for both gpt-6.2-sol and gpt-6.1-sol is `low`, which is thin for planning and review:

```toml
model_reasoning_effort = "high"
# Read CLAUDE.md in repositories that have no AGENTS.md:
project_doc_fallback_filenames = ["CLAUDE.md"]
```

## Claude Code and Codex

| Claude Code | Codex |
|---|---|
| CLAUDE.md, `/init` | AGENTS.md, `/init` |
| Plan mode | `/plan` |
| Todo list | the built-in plan checklist |
| Explore agent | built-in `explorer` role |
| Plan agent | this package's `planner` role |
| `.claude/agents/*.md` | `.codex/agents/*.toml` |
| `.claude/skills`, `/name` | `.agents/skills`, `$name` |
| `/code-review` | `/review` |
| Hooks | `/hooks` |
| Memory | `/memories` (the `memories` feature is off by default) |
| `/compact` | `/compact` |
| Permission settings | `/permissions` and `.rules` files |
| `claude -p`, `--resume` | `codex exec`, `codex resume` |
| Keep going until done | `/goal` |
| Moving an existing setup | `/import` brings over your Claude Code setup, project and recent chats |

## Troubleshooting

- **The check prints 0.** Start a new session first. Then confirm where the installer wrote: `sh scripts/install.sh --uninstall --dry-run` prints the paths it would remove or, if nothing is installed, the directories it looked in, which shows a wrong or relative `CODEX_HOME`. Codex also reads at most 32768 bytes of project instructions by default.
- **The roles are missing in a project install.** The project is probably untrusted, and Codex ignores its roles. Trust it, then start a new session. To confirm, ask Codex which agent types it can spawn.
- **"model is not supported when using Codex with a ChatGPT account".** The role's model is not available to you. See Models above.
- **"Unknown model `opus`".** Some AGENTS.md, often a global `~/.codex/AGENTS.md` copied from Claude Code, names Claude models such as opus, sonnet or haiku, which Codex does not have. Remove those lines. The installer does not touch your existing text.
- **The installer refuses and lists files.** A file it did not create is in the way, such as your own `planner.toml`, or a symlink, or an unwritable path. Move it away and rerun. There is no force option on purpose.

## Limits

Instructions steer Codex but do not enforce anything. The read-only roles are read-only by instruction only. Delegation costs more tokens and time than doing the work in one agent, which is why only large or risky changes get the full set of roles. Sub-agents share one working tree, so the skill allows at most three at once.

### Compared with plain Codex

Each of the five [eval cases](evals/README.md) ran three times with these files and three times without them, on the same toy Python project, with codex-cli 0.174.0 on macOS and gpt-6.1-sol as the session model (8 December 2026). Times are medians.

| Request | Right result, plain | Right result, with these files | Time, plain | Time, with these files |
|---|---|---|---|---|
| Describe a bug | 3 of 3 | 3 of 3 | 56s | 44s |
| Small change | 3 of 3 | 3 of 3 | 55s | 56s |
| Fix a bug | 3 of 3 | 3 of 3 | 55s | 56s |
| Medium change, with a review | 3 of 3 | 3 of 3 | 1m03s | 2m12s |
| Large change, with all four roles | 3 of 3 | 3 of 3 | 1m18s | 6m51s |

- **What was better:** given only a description of a bug, Codex explained the cause and left the files alone in all three runs. Plain Codex edited the code in all three.
- **What it cost:** the large change took about 5 times as long and 12 times the uncached input tokens, for an equally right result. The medium change took about twice as long.
- **What this does not show:** whether planning and review pay off on harder work. The project is a few small files, and plain Codex already gets these requests right. Three runs per case show only big differences.
- **How the wording got here:** it was changed after failed runs of these same cases. An earlier version fixed a crash too narrowly in three of eight bug-fix, medium and large runs, where plain Codex did not. So the cases are no longer an independent test of it.

Not tested: the desktop app, WSL, other languages and large repositories.

You can repeat the comparison on your own setup with the [evals](evals/README.md). They use your Codex quota.

## Contributing

Run `sh scripts/validate.sh` before you open a pull request. It checks the files, then runs the installer in temporary directories and never touches your real home. Use `PYTHON=/usr/bin/python3 sh scripts/validate.sh` to try another interpreter. CI runs the same script on Ubuntu and macOS for every pull request.

If you change the guidance, the skill or a role, also run the matching case in [evals](evals/README.md). It starts real Codex sessions and uses your quota, so it is not part of CI.

## License

[MIT](LICENSE)

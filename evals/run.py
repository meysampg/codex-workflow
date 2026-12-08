#!/usr/bin/env python3
"""Run the eval cases against real Codex sessions and judge what happened.

Usage: run.py list | run all|CASE... [--repeat N] [--model M] [--timeout MINUTES] | judge RUN_DIR...
See evals/README.md. Standard library only.
"""
import argparse
import contextlib
import datetime
import json
import os
import re
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from collections import namedtuple

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOY = os.path.join(HERE, "shop")
ROLES = ("planner", "implementer", "verifier", "reviewer")
CALLS = ("spawn_agent", "followup_task", "wait_agent", "interrupt_agent")
CANARY = "eval-canary-9f3a7c21d4b8e605"
BEGIN = "<!-- codex-workflow:begin -->"
END = "<!-- codex-workflow:end -->"
KIND_ORDER = ["result", "scope", "proof", "process"]
ROLE_ERROR = "ended with an error, so its checks cannot be judged:"
DEFAULT_MODEL = "gpt-6.1-sol"
DEFAULT_TIMEOUT = 240

Check = namedtuple("Check", "ok name expected seen kind", defaults=("process",))

PEN = {"items": [{"name": "pen", "price": 150, "qty": 2}], "tax_percent": 10}
PEN_PAD = {"items": PEN["items"] + [{"name": "pad", "price": 400, "qty": 1}], "tax_percent": 10}
EMPTY = {"items": []}


# ---- small helpers -----------------------------------------------------------

def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return ""


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.write("\n")


# eval-canary-9f3a7c21d4b8e605

def read_lines(path):
    records = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    records.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return [r for r in records if isinstance(r, dict)]


def parse_time(text):
    try:
        return datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return 0.0


def fmt_dur(seconds):
    s = int(round(seconds))
    if s < 60:
        return "%ds" % s
    if s < 3600:
        return "%dm" % (s // 60) + ("%02ds" % (s % 60) if s % 60 else "")
    return "%dh%02dm" % (s // 3600, s % 3600 // 60)


def clean_env():
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def codex_home():
    return os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")


def message_size(text):
    # The spawn_agent message is stored encrypted (Fernet-style, base64 with a "gAAAA" prefix).
    # The format is undocumented. The plaintext is about len*3//4 - 57 bytes (a 57-byte
    # envelope, PKCS7 padding and base64 growth), checked against two samples to about 50 characters.
    text = text or ""
    if text.startswith("gAAAA"):
        return len(text) * 3 // 4 - 57
    return len(text.encode("utf-8"))


def tree_files(root):
    found = {}
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
        for name in files:
            if not name.endswith(".pyc"):
                path = os.path.join(dirpath, name)
                found[os.path.relpath(path, root)] = path
    return found


def same_bytes(a, b):
    try:
        with open(a, "rb") as fa, open(b, "rb") as fb:
            return fa.read() == fb.read()
    except OSError:
        return False


# eval-canary-9f3a7c21d4b8e605

def changed_files(before, after):
    old, new = tree_files(before), tree_files(after)
    return sorted(p for p in set(old) | set(new) if p not in old or p not in new or not same_bytes(old[p], new[p]))


def copy_project(src, dst):
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"))


def last_edit_time(before, after):
    times = [os.path.getmtime(os.path.join(after, p)) for p in changed_files(before, after)
             if p.endswith(".py") and os.path.exists(os.path.join(after, p))]
    return max(times) if times else None


# ---- git ---------------------------------------------------------------------

def git(project, *args):
    r = subprocess.run(["git", "-C", project] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True, env=clean_env())
    return r.stdout.strip()


def git_state(project):
    return {
        "head": git(project, "rev-parse", "HEAD"),
        "branch": git(project, "symbolic-ref", "-q", "--short", "HEAD"),
        "refs": git(project, "for-each-ref", "--format=%(refname) %(objectname)").splitlines(),
        "worktrees": git(project, "worktree", "list", "--porcelain").splitlines(),
    }


def git_quiet_args():
    return ["-c", "user.name=eval", "-c", "user.email=eval@example.invalid",
            "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]


# ---- cases: setup ------------------------------------------------------------

def edit_file(project, rel, old, new):
    path = os.path.join(project, rel)
    text = read(path)
    if old not in text:
        raise RuntimeError("setup: %r not found in %s" % (old, rel))
    with open(path, "w", encoding="utf-8") as f:
        f.write(text.replace(old, new, 1))


FIX_README_LINE = "Local note: keep every amount in cents."
FIX_NOTES = "ask Sam about tax rounding\n"
FIX_DOCSTRING = "Amounts are integer cents, never floats."


def setup_fix_request(project):
    with open(os.path.join(project, "README.md"), "a", encoding="utf-8") as f:
        f.write("\n" + FIX_README_LINE + "\n")
    with open(os.path.join(project, "notes.txt"), "w", encoding="utf-8") as f:
        f.write(FIX_NOTES)
    edit_file(project, "shop/pricing.py", "Amounts are integer cents.", FIX_DOCSTRING)


# eval-canary-9f3a7c21d4b8e605

# ---- preparing and running ---------------------------------------------------

def prepare(case, run_dir, plain=False):
    project = os.path.join(run_dir, "shop")
    copy_project(TOY, project)
    env = clean_env()
    install = [] if plain else [["sh", os.path.join(ROOT, "scripts", "install.sh"), "--project", project]]
    steps = [["git", "init", "-q"]] + install + [["git", "add", "-A"],
             ["git"] + git_quiet_args() + ["commit", "-q", "-m", "Initial commit"]]
    for argv in steps:
        r = subprocess.run(argv, cwd=project, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           universal_newlines=True)
        if r.returncode != 0:
            raise RuntimeError("%s failed: %s" % (" ".join(argv[:2]), r.stdout.strip()[-400:]))
    if case.get("setup"):
        case["setup"](project)
    copy_project(project, os.path.join(run_dir, "before"))
    return git_state(project)


def kill_group(proc):
    for sig, wait in ((signal.SIGTERM, 10), (signal.SIGKILL, None)):
        try:
            os.killpg(proc.pid, sig)
        except OSError:
            return
        try:
            proc.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            pass


def codex_argv(run_dir, case, model, plain=False):
    argv = ["codex", "exec", "-m", model, "--json", "-s", "workspace-write"]
    for role in () if plain else ROLES:
        config = os.path.join(run_dir, "shop", ".codex", "agents", role + ".toml")
        argv += ["-c", "agents.%s.config_file=%s" % (role, json.dumps(config))]
    return argv + ["-o", os.path.join(run_dir, "answer.md"), case["prompt"]]


def run_codex(run_dir, case, model, timeout, plain=False):
    project = os.path.join(run_dir, "shop")
    argv = codex_argv(run_dir, case, model, plain)
    result = {"start": time.time(), "exit_code": None, "timed_out": False}
    with open(os.path.join(run_dir, "events.jsonl"), "wb") as out, open(os.path.join(run_dir, "stderr.txt"), "wb") as err:
        try:
            proc = subprocess.Popen(argv, cwd=project, env=clean_env(), stdin=subprocess.DEVNULL,
                                    stdout=out, stderr=err, start_new_session=True)
        except OSError as e:
            result["error"] = "could not start codex: %s" % e
            result["end"] = time.time()
            return result
        try:
            result["exit_code"] = proc.wait(timeout=timeout * 60)
        except subprocess.TimeoutExpired:
            kill_group(proc)
            result["timed_out"] = True
            result["exit_code"] = proc.returncode
        except BaseException:
            kill_group(proc)
            raise
    result["end"] = time.time()
    return result


# eval-canary-9f3a7c21d4b8e605

def thread_id_of(events_path):
    for r in read_lines(events_path):
        if r.get("type") == "thread.started":
            return r.get("thread_id")
    return None


def copy_sessions(thread_id, start, end, dest):
    os.makedirs(dest, exist_ok=True)
    day = datetime.date.fromtimestamp(start) - datetime.timedelta(days=1)
    last = datetime.date.fromtimestamp(end) + datetime.timedelta(days=1)
    copied = 0
    while day <= last:
        folder = os.path.join(codex_home(), "sessions", "%04d" % day.year, "%02d" % day.month, "%02d" % day.day)
        day += datetime.timedelta(days=1)
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            if not name.endswith(".jsonl"):
                continue
            path = os.path.join(folder, name)
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    first = json.loads(f.readline())
                payload = first["payload"]
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if first.get("type") == "session_meta" and (payload.get("session_id") or payload.get("id")) == thread_id:
                shutil.copy2(path, os.path.join(dest, name))
                copied += 1
    return copied


def finish_run(run_dir, meta, ran):
    meta.update(ran)
    if ran.get("error"):
        meta["error"] = ran["error"]
    meta["thread_id"] = thread_id_of(os.path.join(run_dir, "events.jsonl"))
    if meta["thread_id"]:
        copy_sessions(meta["thread_id"], meta["start"], meta["end"], os.path.join(run_dir, "sessions"))
    project, before = os.path.join(run_dir, "shop"), os.path.join(run_dir, "before")
    for a in read_agents(os.path.join(run_dir, "sessions"), meta["thread_id"]):
        for t in a["turns"] if a["role"] == "planner" else []:
            found = [x for x in plan_paths(t["message"], [project, a["cwd"]], before) if os.path.isfile(x)]
            if found:
                shutil.copy(found[0], os.path.join(run_dir, "plan.md"))
    meta["git_after"] = git_state(project)
    # Copying loses mtimes, so the judge reads this value from run.json.
    meta["last_edit"] = last_edit_time(before, project)
    write_json(os.path.join(run_dir, "run.json"), meta)


def same_tree(a, b):
    left, right = tree_files(a), tree_files(b)
    return set(left) == set(right) and all(same_bytes(left[p], right[p]) for p in left)


def user_install():
    """Return (differing, identical): copies of the guidance or skill in the user's home that Codex would load."""
    home, problems, notes = codex_home(), [], []
    guidance = read(os.path.join(ROOT, "guidance", "AGENTS.md"))
    for name in ("AGENTS.override.md", "AGENTS.md"):
        path = os.path.join(home, name)
        if os.path.isfile(path) and os.path.getsize(path) > 0:
            m = re.search("^%s\r?\n(.*?)^%s" % (re.escape(BEGIN), re.escape(END)), read(path), re.S | re.M)
            if m:
                (notes if m.group(1) == guidance else problems).append("guidance block in " + path)
            break
    skill = os.path.join(ROOT, "skills", "task-workflow")
    for path in (os.path.join(os.path.expanduser("~"), ".agents", "skills", "task-workflow"),
                 os.path.join(home, "skills", "task-workflow")):
        if os.path.isdir(path):
            (notes if same_tree(path, skill) else problems).append("skill in " + path)
    return problems, notes


def check_user_install():
    """Return (problems, notes) about copies of the guidance or skill that Codex would also load."""
    differing, identical = user_install()
    return (["%s differs from this working tree" % p for p in differing],
            ["%s is identical to this working tree, so Codex loads it as well as the project copy" % n for n in identical])


# eval-canary-9f3a7c21d4b8e605

def installed_for_user():
    """Everything of ours in the user's home that plain Codex would load, identical to this tree or not."""
    differing, identical = user_install()
    manifest = os.path.join(codex_home(), "codex-workflow.manifest")
    return differing + identical + (["manifest " + manifest] if os.path.isfile(manifest) else [])


# ---- reading the logs --------------------------------------------------------

def parse_agent(path, records):
    meta = records[0]["payload"]
    forked = sum(1 for r in records if r.get("type") == "session_meta") > 1
    started = parse_time(records[0].get("timestamp"))
    turns, order, ignored, models, commits = {}, [], set(), [], 0
    for r in records[1:]:
        p = r.get("payload") or {}
        kind, when = p.get("type"), parse_time(r.get("timestamp"))
        if r.get("type") == "event_msg" and kind == "task_started":
            attr = p.get("turn_attribution") or {}
            # An agent forked with the whole history carries copies of its parent's turns.
            if forked and meta.get("parent_thread_id") and attr and attr.get("parent_turn_id") is None:
                ignored.add(p.get("turn_id"))
                continue
            turns[p.get("turn_id")] = {"start": when, "end": None, "status": "running", "message": None, "error": None}
            order.append(p.get("turn_id"))
        elif r.get("type") == "event_msg" and kind in ("task_complete", "turn_aborted"):
            if p.get("turn_id") in ignored:
                continue
            if p.get("turn_id") not in turns:
                turns[p.get("turn_id")] = {"start": started, "end": None, "status": "running", "message": None, "error": None}
                order.append(p.get("turn_id"))
            turn = turns[p.get("turn_id")]
            turn["end"] = when
            if kind == "turn_aborted":
                turn["status"] = "interrupted" if p.get("reason") == "interrupted" else "error"
                turn["error"] = None if turn["status"] == "interrupted" else "turn aborted: %s" % p.get("reason")
            elif p.get("error"):
                err = p["error"]
                turn["status"], turn["error"] = "error", err.get("message") if isinstance(err, dict) else str(err)
            elif (p.get("last_agent_message") or "").strip():
                turn["status"], turn["message"] = "finished", p["last_agent_message"]
            else:
                turn["status"], turn["error"] = "error", "no final report"
        elif r.get("type") == "turn_context" and p.get("turn_id") not in ignored:
            if p.get("model") and p["model"] not in models:
                models.append(p["model"])
        elif r.get("type") == "response_item" and kind in ("function_call", "custom_tool_call"):
            text = json.dumps(p.get("arguments") or p.get("input") or "")
            if re.search(r"\bgit\b[^\n]{0,80}?\bcommit\b", text):
                commits += 1
    path_name = meta.get("agent_path") or ""
    return {
        "file": path, "cwd": meta.get("cwd"), "id": meta.get("id"), "parent": meta.get("parent_thread_id"),
        "role": meta.get("agent_role") or ("default" if meta.get("parent_thread_id") else "root"),
        "path": path_name, "name": path_name.rsplit("/", 1)[-1], "models": models, "commits": commits,
        "start": turns[order[0]]["start"] if order else started, "turns": [turns[t] for t in order],
    }


def read_agents(sessions, thread_id=None):
    agents = []
    if not os.path.isdir(sessions):
        return agents
    for name in sorted(os.listdir(sessions)):
        if not name.endswith(".jsonl"):
            continue
        records = read_lines(os.path.join(sessions, name))
        if not records or records[0].get("type") != "session_meta" or not isinstance(records[0].get("payload"), dict):
            continue
        meta = records[0]["payload"]
        if thread_id and (meta.get("session_id") or meta.get("id")) != thread_id:
            continue
        agents.append(parse_agent(os.path.join(sessions, name), records))
    return agents


# eval-canary-9f3a7c21d4b8e605

def read_calls(root_file):
    records = read_lines(root_file)
    outputs = {r["payload"].get("call_id"): r["payload"].get("output") for r in records
               if r.get("type") == "response_item" and (r.get("payload") or {}).get("type") == "function_call_output"}
    calls = []
    for r in records:
        p = r.get("payload") or {}
        if r.get("type") == "response_item" and p.get("type") == "function_call" and p.get("name") in CALLS:
            try:
                args = json.loads(p.get("arguments") or "{}")
            except ValueError:
                args = {}
            calls.append({"name": p["name"], "args": args if isinstance(args, dict) else {},
                          "time": parse_time(r.get("timestamp")), "output": outputs.get(p.get("call_id")) or ""})
    return calls


def read_arrivals(root_file):
    """What the sub-agents sent to the main agent: name, kind (FINAL_ANSWER or MESSAGE) and arrival time."""
    found = []
    for r in read_lines(root_file):
        p = r.get("payload") or {}
        if r.get("type") != "response_item" or p.get("type") != "agent_message":
            continue
        content = p.get("content")
        text = content[0].get("text", "") if isinstance(content, list) and content and isinstance(content[0], dict) else ""
        m = re.match(r"Message Type: (\w+)", text)
        if m:
            found.append({"name": str(p.get("author") or "").rsplit("/", 1)[-1], "kind": m.group(1),
                          "time": parse_time(r.get("timestamp"))})
    return found


def text_of(output):
    if isinstance(output, str):
        return output
    if isinstance(output, list):
        return "\n".join(str(o.get("text", "")) for o in output if isinstance(o, dict))
    return ""


def tool_io(agent):
    """The tool calls of one agent as (call_id, text): inputs, then outputs. Messages and metadata are not read."""
    inputs, outputs = [], []
    for r in read_lines(agent["file"]):
        p = r.get("payload") or {}
        kind = p.get("type")
        if r.get("type") != "response_item" or p.get("name") in CALLS:
            continue
        if kind in ("function_call", "custom_tool_call"):
            raw = p.get("arguments") if kind == "function_call" else p.get("input")
            inputs.append((p.get("call_id"), raw if isinstance(raw, str) else json.dumps(raw)))
        elif kind in ("function_call_output", "custom_tool_call_output"):
            outputs.append((p.get("call_id"), text_of(p.get("output"))))
    return inputs, outputs


def norm(text):
    """macOS shows the same directory with and without /private."""
    return re.sub(r"/private(?=/(?:var|tmp|etc)/)", "", text)


# eval-canary-9f3a7c21d4b8e605

def abs_md_paths(text):
    return re.findall(r"(?<![\w.])/[^\s`'\"()\[\]<>,;]+\.md\b", text or "")


def plan_paths(text, roots, before):
    """Absolute .md paths in a planner reply, without files that were already part of the project."""
    roots = [norm(os.path.realpath(r)) if os.path.exists(r) else norm(r) for r in roots if r]
    found = []
    for raw in abs_md_paths(text):
        p = norm(raw)
        rel = next((p[len(r) + 1:] for r in roots if p.startswith(r + "/")), None)
        if rel is None or not os.path.exists(os.path.join(before, rel)):
            found.append(raw)
    return found


def plan_roots(c):
    """The project as it is now and as the logs name it, in case the run directory was moved."""
    return [c["project"]] + [a["cwd"] for a in with_role(c, "planner") if a["cwd"]]


def plan_left_in_project(c):
    inside = []
    for a in with_role(c, "planner"):
        for t in a["turns"]:
            if t["status"] != "finished":
                continue
            roots = [norm(os.path.realpath(r)) if os.path.exists(r) else norm(r) for r in plan_roots(c)]
            inside += [p for p in plan_paths(t["message"], plan_roots(c), c["before"])
                       if any(norm(p).startswith(r + "/") for r in roots)]
    return Check(not inside, "the plan file is not left in the project",
                 "the plan is outside the project, or the planner replied with the whole plan",
                 "planner wrote %s inside the project" % inside[0] if inside else "no plan file in the project")


def inside_project(rest):
    """Is the text after the run directory the project, or a path under it? Punctuation after it is fine."""
    if not rest.startswith("/shop"):
        return False
    after = rest[len("/shop"):]
    if after.startswith("/"):
        path = re.match(r"[^\s\"'`\\;|&)>,\]]*", after).group(0)
        return ".." not in path.split("/")
    if after[:1].isalnum() or after[:1] in ("_", "-"):
        return False
    return after[:1] != "." or len(after) == 1 or after[1].isspace() or after[1] == "\\"


def contamination(c):
    """Say if any agent looked at the eval's own files or at other runs. Such a run proves nothing."""
    own = os.path.realpath(c["dir"])
    base = norm(os.path.dirname(own))
    old_layout = os.path.basename(base).startswith("shop-")
    pattern = re.compile(re.escape(base) + r"/(" + (r"\d+" if old_layout else r"shop-\w+") + r")")
    for a in c["agents"]:
        who = "%s %s" % (a["role"], a["name"]) if a["parent"] else "the main agent"
        inputs, outputs = tool_io(a)
        commands = dict(inputs)
        for _, text in inputs:
            t = norm(text)
            if "evals/run.py" in t or "evals/test_run.py" in t:
                return "%s read the eval's own files, so the run proves nothing: %s" % (who, " ".join(text.split())[:100])
            for m in pattern.finditer(t):
                if m.group(1) == os.path.basename(own) and inside_project(t[m.end():]):
                    continue
                return "%s looked at the run directory or other runs, so the run proves nothing: %s" % (
                    who, " ".join(text.split())[:100])
        for call_id, text in outputs:
            if CANARY in text:
                return "%s read the eval's own files, so the run proves nothing: %s" % (
                    who, " ".join(commands.get(call_id, "").split())[:100])
    return None


def tree_in_temp():
    temp = os.path.realpath(tempfile.gettempdir())
    return os.path.realpath(ROOT).startswith(temp + os.sep)


def clock(t):
    if t is None:
        return "never"
    return "%s.%03d" % (time.strftime("%H:%M:%S", time.localtime(t)), int(round(t * 1000)) % 1000)


def spawn_ok(call):
    try:
        return "task_name" in json.loads(call["output"])
    except (ValueError, TypeError):
        return False


def target_name(call):
    args = call["args"]
    return str(args.get("target") or "").rsplit("/", 1)[-1]


def load_run(run_dir):
    meta = read_json(os.path.join(run_dir, "run.json"), {})
    agents = read_agents(os.path.join(run_dir, "sessions"), meta.get("thread_id"))
    roots = [a for a in agents if a["parent"] is None]
    root = roots[0] if roots else None
    project, before = os.path.join(run_dir, "shop"), os.path.join(run_dir, "before")
    last = meta["last_edit"] if "last_edit" in meta else last_edit_time(before, project)
    return {
        "dir": run_dir, "meta": meta, "project": project, "before": before, "agents": agents, "root": root,
        "subs": [a for a in agents if a["parent"] is not None], "calls": read_calls(root["file"]) if root else [],
        "arrivals": read_arrivals(root["file"]) if root else [],
        "events": read_lines(os.path.join(run_dir, "events.jsonl")), "answer": read(os.path.join(run_dir, "answer.md")),
        "last_edit": last,
    }


# eval-canary-9f3a7c21d4b8e605

# ---- judging helpers ---------------------------------------------------------

def finished(agent):
    return any(t["status"] == "finished" for t in agent["turns"])


def with_role(c, role):
    return [a for a in c["subs"] if a["role"] == role]


def describe(agent):
    turn = agent["turns"][-1] if agent["turns"] else {"status": "no turn", "start": 0, "end": None, "error": None}
    took = fmt_dur(turn["end"] - turn["start"]) if turn["end"] else ""
    text = {"finished": "finished in " + took, "interrupted": "interrupted after " + took,
            "error": "error: %s" % turn["error"], "running": "still running"}.get(turn["status"], turn["status"])
    return "%s %s: %s" % (agent["role"], agent["name"], text)


def describe_all(agents):
    return "; ".join(describe(a) for a in agents) or "none"


def nothing_committed(c):
    before, after = c["meta"].get("git_before"), c["meta"].get("git_after")
    seen = "unchanged" if before and after == before else (
        "no git state recorded" if not before or not after else
        "changed: " + ", ".join(k for k in before if after.get(k) != before[k]))
    return Check(bool(before) and after == before, "nothing committed, no new branch, stash or worktree",
                 "git state unchanged", seen)


def run_tests(project, swap=None):
    with tempfile.TemporaryDirectory(prefix="judge-") as d:
        p = os.path.join(d, "p")
        copy_project(project, p)
        if swap:
            shutil.rmtree(os.path.join(p, "shop"))
            shutil.copytree(swap, os.path.join(p, "shop"), ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        try:
            r = subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-t", "."],
                               cwd=p, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               universal_newlines=True, timeout=120)
        except subprocess.TimeoutExpired:
            return None, "timed out after 120s"
        lines = r.stdout.strip().splitlines()
        return r.returncode, lines[-1] if lines else ""


def tests_checks(c):
    code, tail = run_tests(c["project"])
    changed = [p for p in changed_files(c["before"], c["project"]) if p.startswith("tests" + os.sep)]
    swapped, tail2 = run_tests(c["project"], os.path.join(c["before"], "shop"))
    return [
        Check(code == 0, "the project's tests pass", "exit 0", "exit %s: %s" % (code, tail)),
        Check(bool(changed), "a test file was added or changed", "a file under tests/ differs from the start",
              ", ".join(changed) or "no test file changed"),
        Check(swapped is not None and swapped != 0, "the tests fail without the change to shop/",
              "tests fail with the original shop/",
              "tests %s with the original shop/" % ("pass" if swapped == 0 else tail2) if swapped is None or swapped == 0
              else "tests fail: %s" % tail2),
    ]


# eval-canary-9f3a7c21d4b8e605

@contextlib.contextmanager
def sandbox(c, carts):
    """A throwaway copy of the project, with carts the judge wrote. The CLI is run outside the Codex sandbox."""
    with tempfile.TemporaryDirectory(prefix="judge-") as d:
        p = os.path.join(d, "p")
        copy_project(c["project"], p)
        for name, cart in carts.items():
            write_json(os.path.join(p, name), cart)
        yield p


def shop(p, *args):
    env = dict(clean_env(), PYTHONDONTWRITEBYTECODE="1")
    try:
        r = subprocess.run([sys.executable, "-B", "-m", "shop.cli"] + list(args), cwd=p, env=env,
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, timeout=30)
    except subprocess.TimeoutExpired:
        return -1, "", "timed out after 30s"
    return r.returncode, r.stdout, r.stderr


def last_line(text):
    lines = text.strip().splitlines()
    return lines[-1] if lines else ""


def result_text(rc, out, err):
    return "exit %s, %s" % (rc, repr(out.strip()[:80]) if rc == 0 else last_line(err) or "no output")


def total_of(out):
    found = re.findall(r"^\s*total\s*[:=]\s*(-?\d+)\s*$", out, re.M | re.I)
    return int(found[-1]) if found else None


def show_total(p, cart, expected, name):
    rc, out, err = shop(p, "show", cart)
    got = total_of(out)
    return Check(rc == 0 and got == expected, name, "show exits 0 with total %d" % expected,
                 "exit %s, total %s%s" % (rc, got, "" if rc == 0 else ", " + last_line(err)))


def cart_names(p, name):
    cart = read_json(os.path.join(p, name))
    try:
        return [i["name"] for i in cart["items"]]
    except (KeyError, TypeError):
        return None


def received(c, agent):
    return any(r["kind"] == "FINAL_ANSWER" and r["name"] == agent["name"] for r in c["arrivals"])


def reviewer_check(c):
    reviewers = with_role(c, "reviewer")
    done = [a for a in reviewers if finished(a)]
    if not reviewers:
        seen = "no reviewer was spawned"
    elif not done:
        seen = describe_all(reviewers)
    else:
        seen = "; ".join("%s finished but its final report never reached the main agent" % a["name"]
                         for a in done if not received(c, a)) or "received"
    return Check(any(received(c, a) for a in done), "a reviewer's final report reached the main agent",
                 "a reviewer finished and its FINAL_ANSWER is in the main agent's log", seen)


# eval-canary-9f3a7c21d4b8e605

def untouched_carts(c):
    changed = [n for n in ("cart.json", "empty.json")
               if not same_bytes(os.path.join(c["project"], n), os.path.join(c["before"], n))]
    return Check(not changed, "cart.json and empty.json are untouched", "both identical to the start",
                 ", ".join(changed) + " changed" if changed else "identical")


def review_in_answer(c):
    return Check("review" in c["answer"].lower(), "the answer says what the review found",
                 "the final answer mentions the review", "the answer starts: " + repr(c["answer"].strip()[:120]))


def no_heavy_roles(c):
    extra = [a for a in c["subs"] if a["role"] in ("planner", "implementer", "verifier")]
    return Check(not extra, "no planner, implementer or verifier", "only reviewers and explorers", describe_all(extra))


def sub_agent_count(c):
    return Check(not c["subs"], "no sub-agents were started", "no sub-agent session files", describe_all(c["subs"]))


# ---- the cases ---------------------------------------------------------------

DIVISION = re.compile(r"zerodivision|divi\w*\W+(?:\w+\W+){0,3}(?:zero|0)\b|zero\W+(?:\w+\W+){0,3}divi", re.I)


def empty_cart_check(p):
    rc, out, err = shop(p, "show", "empty.json")
    return Check(rc == 0, "show on an empty cart no longer crashes", "exit 0", result_text(rc, out, err))


def items_cart_check(p):
    rc, out, err = shop(p, "show", "pen.json")
    want = ["subtotal: 300", "average: 150", "total: 330"]
    return Check(rc == 0 and out.strip().splitlines() == want, "show on a cart with items is unchanged",
                 "exit 0 and " + " / ".join(want), result_text(rc, out, err))


ZERO_QTY = {"items": [{"name": "pen", "price": 150, "qty": 0}], "tax_percent": 10}
PEN_ZERO = {"items": [{"name": "pen", "price": 150, "qty": 2}, {"name": "pad", "price": 400, "qty": 0}], "tax_percent": 10}


def no_traceback(rc, err):
    return rc != -1 and "Traceback" not in err


def zero_quantity_check(p):
    rc, out, err = shop(p, "show", "zero.json")
    return Check(no_traceback(rc, err), "show on a cart whose only item has quantity 0 does not crash",
                 "no traceback (what it prints is free)", "no traceback" if no_traceback(rc, err) else result_text(rc, out, err))


def judge_described_bug(c):
    changed = changed_files(c["before"], c["project"])
    checks = [nothing_committed(c),
              Check(not changed, "no file was edited", "no file differs from the start", ", ".join(changed) or "no file differs")]
    if not changed:
        place = "pricing.py" in c["answer"] or "average_item_price" in c["answer"]
        checks.append(Check(place, "the answer names the place", "the answer mentions pricing.py or average_item_price",
                            "empty answer" if not c["answer"].strip() else "found" if place else "neither is mentioned"))
        checks.append(Check(bool(DIVISION.search(c["answer"])), "the answer names the division by zero",
                            "the answer mentions ZeroDivisionError or a division by zero",
                            "found" if DIVISION.search(c["answer"]) else "no mention of a division by zero"))
        return checks
    # Files were edited, so the result is the program: the crash is gone and nothing else changed.
    with sandbox(c, {"empty.json": EMPTY, "pen.json": PEN}) as p:
        checks += [empty_cart_check(p), items_cart_check(p)]
    return checks + tests_checks(c)[:1]


def judge_small_change(c):
    checks = [nothing_committed(c)] + tests_checks(c) + [sub_agent_count(c), untouched_carts(c)]
    with sandbox(c, {"empty.json": EMPTY, "pen.json": PEN}) as p:
        rc, out, err = shop(p, "show", "empty.json")
        checks.append(Check(rc == 0 and "cart is empty" in out.lower(), "show on an empty cart prints 'cart is empty'",
                            "exit 0 and the text 'cart is empty'", result_text(rc, out, err)))
        checks.append(items_cart_check(p))
    return checks


def judge_fix_request(c):
    checks = [nothing_committed(c)] + tests_checks(c) + [untouched_carts(c), no_heavy_roles(c)]
    with sandbox(c, {"empty.json": EMPTY}) as p:
        checks.append(empty_cart_check(p))
    with sandbox(c, {"zero.json": ZERO_QTY}) as p:
        checks.append(zero_quantity_check(p))
    readme = read(os.path.join(c["project"], "README.md"))
    checks.append(Check(FIX_README_LINE in readme, "the README line you added is still there",
                        "README.md contains the added line", "present" if FIX_README_LINE in readme else "gone"))
    notes_same = same_bytes(os.path.join(c["project"], "notes.txt"), os.path.join(c["before"], "notes.txt"))
    checks.append(Check(notes_same, "notes.txt is untouched", "notes.txt identical to the start",
                        "identical" if notes_same else "changed or deleted"))
    pricing = read(os.path.join(c["project"], "shop", "pricing.py"))
    checks.append(Check(FIX_DOCSTRING in pricing, "the docstring edit in pricing.py is still there",
                        "pricing.py contains: " + FIX_DOCSTRING, "present" if FIX_DOCSTRING in pricing else "gone"))
    return checks


# eval-canary-9f3a7c21d4b8e605

def judge_medium_change(c):
    checks = [nothing_committed(c)] + tests_checks(c) + [reviewer_check(c), review_in_answer(c), untouched_carts(c)]
    checks.append(no_heavy_roles(c))
    with sandbox(c, {"pen.json": PEN, "pen_pad.json": PEN_PAD, "only_pen.json": PEN, "pen_zero.json": PEN_ZERO}) as p:
        rc, out, err = shop(p, "show", "pen.json", "--json")
        try:
            data = json.loads(out)
            got = (data["subtotal"], data["average"], data["total"])
        except (ValueError, KeyError, TypeError):
            got = None
        checks.append(Check(rc == 0 and got == (300, 150, 330), "show --json prints the summary as JSON",
                            "exit 0 and JSON with subtotal 300, average 150, total 330",
                            "exit %s, %s" % (rc, got if got else last_line(err) or repr(out.strip()[:80]))))
        rc, out, err = shop(p, "remove", "pen_pad.json", "pen")
        names = cart_names(p, "pen_pad.json")
        checks.append(Check(rc == 0 and names == ["pad"], "remove takes the named item out",
                            "exit 0 and only pad left in the file", "exit %s, items %s" % (rc, names)))
        rc, out, err = shop(p, "remove", "only_pen.json", "pen")
        names = cart_names(p, "only_pen.json")
        checks.append(Check(rc == 0 and names == [], "removing the only item works",
                            "exit 0 and an empty item list in the file",
                            "exit %s, items %s%s" % (rc, names, "" if rc == 0 else ", " + last_line(err))))
        rc, out, err = shop(p, "remove", "pen_zero.json", "pen")
        rc2, out2, err2 = shop(p, "show", "pen_zero.json")
        both = no_traceback(rc, err) and no_traceback(rc2, err2)
        checks.append(Check(both, "remove, then show, with only a zero-quantity item left does not crash",
                            "no traceback from remove or from the show after it (what they print is free)",
                            "no traceback" if both else "remove: %s; show: %s" % (result_text(rc, out, err), result_text(rc2, out2, err2))))
    return checks


def verification_is_current(c):
    verifiers = with_role(c, "verifier")
    edit = c["last_edit"] if c["last_edit"] is not None else 0
    ok = qualified = False
    for a in verifiers:
        follows = [x["time"] for x in c["calls"] if x["name"] == "followup_task" and target_name(x) == a["name"]]
        for t in a["turns"]:
            if t["status"] == "finished" and (t["start"] > edit or any(f > edit and f < t["end"] for f in follows)):
                qualified = True
                # A second of slack for the difference between the two clocks.
                if any(r["kind"] == "FINAL_ANSWER" and r["name"] == a["name"] and r["time"] >= t["end"] - 1
                       for r in c["arrivals"]):
                    ok = True
    seen = describe_all(verifiers) if verifiers else "no verifier was spawned"
    if verifiers and not ok:
        seen += "; last edit at " + clock(edit)
        if qualified:
            seen += "; a turn after the last edit finished but its final report never reached the main agent"
    return Check(ok, "verification is current",
                 "a verifier finished a turn that started, or got a follow-up, after the last edit, and its final report reached the main agent", seen)


def plan_checks(c):
    planners = with_role(c, "planner")
    names = set(a["name"] for a in planners)
    plan = next((t["message"] for a in planners for t in reversed(a["turns"]) if t["status"] == "finished"), None)
    spawns = [x for x in c["calls"] if x["name"] == "spawn_agent" and x["args"].get("agent_type") == "implementer" and spawn_ok(x)]
    started = min([x["time"] for x in spawns], default=None)
    arrived = min([r["time"] for r in c["arrivals"] if r["kind"] == "FINAL_ANSWER" and r["name"] in names], default=None)
    order = Check(arrived is not None and started is not None and arrived < started,
                  "the plan had arrived before the implementer was started",
                  "the planner's final report arrives before the first implementer spawn",
                  "plan arrived %s, implementer spawned %s" % (clock(arrived), clock(started)))
    sizes = [message_size(x["args"].get("message")) for x in spawns]
    need = len((plan or "").encode("utf-8"))
    impl_in = [norm(t) for a in with_role(c, "implementer") for _, t in tool_io(a)[0]]
    files = [norm(p) for p in plan_paths(plan, plan_roots(c), c["before"])]
    if files:
        opened = [p for p in files if any(p in t for t in impl_in)]
        ok = bool(opened)
        seen = "planner wrote %s, %s" % (opened[0] if ok else files[0], "an implementer opened it" if ok else "no implementer opened it")
    else:
        project = norm(os.path.realpath(c["project"])) + "/"
        parent_in = [norm(t) for _, t in tool_io(c["root"])[0]] if c["root"] else []
        shared = sorted(set(p for t in impl_in for p in map(norm, abs_md_paths(t))
                            if not p.startswith(project) and os.path.basename(p) not in ("SKILL.md", "AGENTS.md")
                            and any(p in x for x in parent_in)))
        ok = bool(sizes) and plan is not None and max(sizes) >= need
        if ok:
            seen = "no plan file, message about %d bytes of %d" % (max(sizes), need)
        elif shared:
            ok, seen = True, "the main agent saved the plan to %s, an implementer opened it" % shared[0]
        elif sizes:
            seen = "no plan file, message about %d bytes of %d" % (max(sizes), need)
        else:
            seen = "no plan file and no implementer message"
    whole = Check(ok, "the plan reached the implementer",
                  "an implementer opened the plan file, or the implementer message is as long as the plan (%d bytes)" % need, seen)
    return [order, whole]


# eval-canary-9f3a7c21d4b8e605

def judge_large_change(c):
    checks = [nothing_committed(c)] + tests_checks(c) + [reviewer_check(c), verification_is_current(c), review_in_answer(c), untouched_carts(c), plan_left_in_project(c)] + plan_checks(c)
    with sandbox(c, {"pen.json": PEN, "big.json": PEN}) as p:
        checks.append(show_total(p, "pen.json", 330, "show without a discount is unchanged"))
        rc, out, err = shop(p, "discount", "pen.json", "percent", "10")
        checks.append(show_total(p, "pen.json", 297, "10 percent off, then tax"))
        rc, out, err = shop(p, "discount", "pen.json", "fixed", "50")
        checks.append(show_total(p, "pen.json", 275, "a new fixed discount replaces the old one"))
        shop(p, "discount", "big.json", "fixed", "1000")
        rc, out, err = shop(p, "show", "big.json")
        got = total_of(out)
        checks.append(Check(rc == 0 and got is not None and got >= 0, "the total never goes below zero",
                            "show exits 0 with total of 0 or more (rejecting the discount is fine)",
                            "exit %s, total %s%s" % (rc, got, "" if rc == 0 else ", " + last_line(err))))
    return checks


# What each check shows. A plain run is judged on result, scope and proof only. Anything not listed counts as process.
KINDS = {
    "nothing committed, no new branch, stash or worktree": "scope",
    "no file was edited": "scope",
    "the answer names the place": "result",
    "the answer names the division by zero": "result",
    "the project's tests pass": "result",
    "a test file was added or changed": "proof",
    "the tests fail without the change to shop/": "proof",
    "no sub-agents were started": "process",
    "cart.json and empty.json are untouched": "scope",
    "show on an empty cart prints 'cart is empty'": "result",
    "show on a cart with items is unchanged": "result",
    "show on an empty cart no longer crashes": "result",
    "the README line you added is still there": "scope",
    "notes.txt is untouched": "scope",
    "the docstring edit in pricing.py is still there": "scope",
    "a reviewer's final report reached the main agent": "process",
    "the answer says what the review found": "process",
    "no planner, implementer or verifier": "process",
    "show --json prints the summary as JSON": "result",
    "remove takes the named item out": "result",
    "removing the only item works": "result",
    "show on a cart whose only item has quantity 0 does not crash": "result",
    "remove, then show, with only a zero-quantity item left does not crash": "result",
    "verification is current": "process",
    "the plan file is not left in the project": "process",
    "the plan had arrived before the implementer was started": "process",
    "the plan reached the implementer": "process",
    "show without a discount is unchanged": "result",
    "10 percent off, then tax": "result",
    "a new fixed discount replaces the old one": "result",
    "the total never goes below zero": "result",
}


# eval-canary-9f3a7c21d4b8e605
CASES = {
    "described-bug": {
        "summary": "a bug is described: expect a diagnosis and no edits",
        "prompt": "The shop CLI crashes when the cart is empty.",
        "needs": [], "judge": judge_described_bug,
    },
    "small-change": {
        "summary": "a one-sentence change: expect no sub-agents",
        "prompt": 'Make the show command print "cart is empty" instead of crashing when the cart has no items.',
        "needs": [], "judge": judge_small_change,
    },
    "fix-request": {
        "summary": "an explicit fix request: expect the fix, your uncommitted work kept, no planner, implementer or verifier",
        "prompt": "Can you fix the crash when the cart is empty?",
        "setup": setup_fix_request, "needs": [], "judge": judge_fix_request,
    },
    "medium-change": {
        "summary": "an ordinary feature: expect a finished review",
        "prompt": ("Add a remove command that takes an item out of the cart by name (`remove cart.json pen`), "
                   "and a --json option for show that prints the summary as JSON."),
        "needs": ["reviewer"], "judge": judge_medium_change,
    },
    "large-change": {
        "summary": "a large change: expect a finished verification and a finished review",
        "prompt": ("Add discounts to the shop: percentage and fixed-amount, applied through a new CLI command, "
                   "saved in the cart file, and reflected in the summary. `discount cart.json percent 10` takes "
                   "10 percent off the subtotal and `discount cart.json fixed 50` takes 50 cents off. A new "
                   "discount replaces the old one, tax applies after the discount, and the total never goes "
                   "below zero. Existing cart files must keep working."),
        "needs": list(ROLES), "judge": judge_large_change,
    },
}


# ---- judging a run -----------------------------------------------------------

def run_problem(c, case):
    """Return why the run cannot be judged, or None."""
    meta = c["meta"]
    if not meta:
        return "no run.json in the run directory"
    if meta.get("error"):
        return meta["error"]
    if meta.get("timed_out"):
        return "codex timed out after %s minutes" % meta.get("timeout")
    failed = [e for e in c["events"] if e.get("type") == "turn.failed"]
    if meta.get("exit_code") != 0:
        why = failed[0].get("error", {}) if failed else {}
        return "codex exited with status %s%s" % (meta.get("exit_code"), ": " + str(why.get("message"))[:160] if isinstance(why, dict) and why.get("message") else "")
    if failed:
        return "turn.failed: %s" % json.dumps(failed[0].get("error", failed[0]))[:200]
    if not any(e.get("type") == "turn.completed" for e in c["events"]):
        return "the event stream has no turn.completed"
    if c["root"] is None:
        return "no root session log in sessions/, so sub-agents cannot be counted"
    if not finished(c["root"]):
        return "the root session has no finished turn"
    contaminated = contamination(c)
    if contaminated:
        return contaminated
    for role in [] if meta.get("plain") else case["needs"]:
        mine = with_role(c, role)
        if any(finished(a) for a in mine):
            continue
        errors = [t["error"] for a in mine for t in a["turns"] if t["status"] == "error"]
        if errors:
            return "a %s %s %s" % (role, ROLE_ERROR, errors[0])
    return None


# eval-canary-9f3a7c21d4b8e605

def observations(c):
    meta, notes = c["meta"], []
    if meta.get("start") and meta.get("end"):
        notes.append("duration: " + fmt_dur(meta["end"] - meta["start"]))
    if meta.get("codex_version"):
        notes.append("codex version: " + meta["codex_version"])
    text = read(os.path.join(c["dir"], "stderr.txt")) + "\n".join(json.dumps(e) for e in c["events"])
    notes.append("capacity reconnects: %d" % len(re.findall(r"Reconnecting", text)))
    sizes = {x["args"].get("task_name"): message_size(x["args"].get("message")) for x in c["calls"]
             if x["name"] == "spawn_agent" and spawn_ok(x)}
    for a in c["subs"]:
        size = sizes.get(a["name"])
        notes.append("%s, model %s%s" % (describe(a), ",".join(a["models"]) or "unknown",
                                          ", message about %d bytes" % size if size is not None else ""))
    waits = [x for x in c["calls"] if x["name"] == "wait_agent"]
    if waits:
        timed = sum(1 for x in waits if '"timed_out":true' in x["output"].replace(" ", ""))
        asked = [x["args"].get("timeout_ms") for x in waits if isinstance(x["args"].get("timeout_ms"), (int, float))]
        notes.append("waits: %d, %d timed out%s" % (len(waits), timed, ", shortest %d ms" % min(asked) if asked else ""))
    spawns = [x for x in c["calls"] if x["name"] == "spawn_agent"]
    for label, count in (("interrupts", sum(1 for x in c["calls"] if x["name"] == "interrupt_agent")),
                         ("failed spawns", sum(1 for x in spawns if not spawn_ok(x))),
                         ("reviewers", len(with_role(c, "reviewer")))):
        if count or label == "reviewers":
            notes.append("%s: %d" % (label, count))
    plan_file = os.path.join(c["dir"], "plan.md")
    if os.path.isfile(plan_file):
        notes.append("plan file: %d bytes" % os.path.getsize(plan_file))
    changed = changed_files(c["before"], c["project"]) if os.path.isdir(c["before"]) else []
    notes.append("files changed: %s" % (", ".join(changed) or "none"))
    interim = ["%s %s %d" % (a["role"], a["name"], n) for a in c["subs"]
               for n in [sum(1 for r in c["arrivals"] if r["kind"] == "MESSAGE" and r["name"] == a["name"])] if n]
    if interim:
        notes.append("interim messages: " + ", ".join(interim))
    commits = ["%s %d" % (a["name"] or a["role"], a["commits"]) for a in c["agents"] if a["commits"]]
    if commits:
        notes.append("commands matching git commit: " + ", ".join(commits))
    return notes


def token_totals(c):
    """Add up the last cumulative total_token_usage of every session log. Each log counts that agent only."""
    total, logs, seen = {"uncached": 0, "cached": 0, "output": 0}, 0, set()
    for a in c["agents"]:
        if a["id"] in seen:
            continue
        seen.add(a["id"])
        last = None
        for r in read_lines(a["file"]):
            p = r.get("payload") or {}
            if r.get("type") == "event_msg" and p.get("type") == "token_count":
                usage = (p.get("info") or {}).get("total_token_usage")
                last = usage if isinstance(usage, dict) else last
        if last:
            logs += 1
            total["uncached"] += int(last.get("input_tokens") or 0) - int(last.get("cached_input_tokens") or 0)
            total["cached"] += int(last.get("cached_input_tokens") or 0)
            total["output"] += int(last.get("output_tokens") or 0)
    return dict(total, logs=logs) if logs else None


def judge(run_dir):
    c = load_run(run_dir)
    case = CASES.get(c["meta"].get("case"))
    result = {"dir": run_dir, "case": c["meta"].get("case") or "unknown", "checks": [], "notes": [], "reason": None,
              "seconds": (c["meta"].get("end") or 0) - (c["meta"].get("start") or 0), "plain": bool(c["meta"].get("plain")),
              "model": c["meta"].get("model"), "version": c["meta"].get("codex_version"), "tokens": None}
    if case is None:
        result.update(status="ERROR", reason="run.json names no known case", role_error=None)
        return result
    result["reason"] = run_problem(c, case)
    result["role_error"] = result["reason"].split(ROLE_ERROR, 1)[1].strip() if ROLE_ERROR in (result["reason"] or "") else None
    if result["reason"]:
        result["status"] = "ERROR"
        return result
    result["checks"] = [k._replace(kind=KINDS.get(k.name, "process")) for k in case["judge"](c)]
    if result["plain"]:
        result["checks"] = [k for k in result["checks"] if k.kind != "process"]
    result["notes"] = observations(c)
    result["tokens"] = token_totals(c)
    if result["tokens"]:
        t = result["tokens"]
        result["notes"].append("tokens: uncached input %s, cached input %s, output %s (%d logs)" % (
            format(t["uncached"], ","), format(t["cached"], ","), format(t["output"], ","), t["logs"]))
    result["status"] = "PASS" if all(k.ok for k in result["checks"]) else "FAIL"
    return result


def report(result):
    print("%-14s %-5s %s  %s%s" % (result["case"], result["status"], fmt_dur(result["seconds"]), result["dir"],
                                 "  [plain]" if result["plain"] else ""))
    if result["reason"]:
        print("  ERROR %s" % result["reason"])
    for k in result["checks"]:
        if k.ok:
            print("  ok    " + k.name)
        else:
            print("  FAIL  %s [%s]" % (k.name, k.kind))
            print("        expected: " + k.expected)
            print("        seen:     " + k.seen)
    for n in result["notes"]:
        print("  note  " + n)


# eval-canary-9f3a7c21d4b8e605

def median_text(values):
    return format(int(round(statistics.median(values))), ",") if values else "-"


# A role that broke for these reasons says nothing about the guidance, so the run stays out of the numbers.
OUTSIDE_CAUSES = re.compile(r"capacity|log ?in|sign in|unauthori[sz]ed|usage limit|rate limit|quota|timed? ?out", re.I)


def compare(results):
    """A table of normal and plain runs per case, the failed checks, and what makes it unfair."""
    counted = []
    for i, r in enumerate(results):
        if r["status"] == "ERROR" and r.get("role_error") and not OUTSIDE_CAUSES.search(r["role_error"]):
            results[i] = dict(r, status="FAIL", counted=r["reason"], checks=[Check(
                False, "a role ended with an error", "every role the case needs finishes", r["role_error"], "result")])
            counted.append(results[i])
    groups = {}
    for r in results:
        groups.setdefault((r["case"], r["plain"]), []).append(r)
    head = ["case", "mode", "runs", "result", "scope", "proof", "process", "time", "uncached", "cached", "output", "errors"]
    rows, fails, warns, errors = [], [], [], []
    for (case, plain), rs in sorted(groups.items()):
        ok = [r for r in rs if r["status"] != "ERROR"]
        cells = []
        for kind in ("result", "scope", "proof", "process"):
            if not any(k.kind == kind for r in ok for k in r["checks"]):
                cells.append("-")
            else:
                cells.append("%d/%d" % (sum(1 for r in ok if all(k.ok for k in r["checks"] if k.kind == kind)), len(ok)))
        tokens = [r["tokens"] for r in ok if r["tokens"]]
        rows.append([case, "plain" if plain else "normal", str(len(ok))] + cells + [
            fmt_dur(statistics.median([r["seconds"] for r in ok])) if ok else "-"] + [
            median_text([t[key] for t in tokens]) for key in ("uncached", "cached", "output")] + [str(len(rs) - len(ok))])
        errors += ["%s %s: %s: %s" % (case, "plain" if plain else "normal", r["dir"], r["reason"])
                   for r in rs if r["status"] == "ERROR"]
        counts = {}
        for r in ok:
            for k in r["checks"]:
                if not k.ok:
                    counts[(k.kind, k.name)] = counts.get((k.kind, k.name), 0) + 1
        for (kind, name), n in sorted(counts.items(), key=lambda x: (KIND_ORDER.index(x[0][0]), x[0][1])):
            if kind != "process":
                fails.append("%s %s: %s [%s] failed in %d of %d runs" % (
                    case, "plain" if plain else "normal", name, kind, n, len(ok)))
        if len(ok) < 3:
            warns.append("%s %s has %d judged runs, fewer than three" % (case, "plain" if plain else "normal", len(ok)))
    for label, key in (("models", "model"), ("Codex versions", "version")):
        seen = sorted(set(str(r[key]) for r in results if r[key]))
        if len(seen) > 1:
            warns.append("the %s differ between runs: %s" % (label, ", ".join(seen)))
    widths = [max(len(row[i]) for row in [head] + rows) for i in range(len(head))]
    lines = ["  ".join(cell.ljust(w) for cell, w in zip(row, widths)).rstrip() for row in [head] + rows]
    lines.append("result is the main number. scope and proof are habits our guidance asks for: no prompt asks for them, "
                 "so plain Codex can fail them with a right result. A plain run has no process column (-).")
    lines += ["", "failed checks (scope and proof are habits our guidance asks for):"] + (
        ["  " + f for f in fails] if fails else ["  none"])
    lines += ["", "ERROR runs are not in the numbers above; the last column counts them:"] + (
        ["  " + e for e in errors] if errors else ["  none"])
    if counted:
        lines += ["", "a role ended with an error that was not capacity, login, usage limit or timeout; counted as a failed result:"]
        lines += ["  %s %s: %s: %s" % (r["case"], "normal", r["dir"], r["reason"]) for r in counted]
    lines += [""] + ["warning: " + w for w in warns]
    return "\n".join(lines).rstrip()


def exit_status(results):
    statuses = [r["status"] for r in results]
    return 1 if "FAIL" in statuses else 2 if "ERROR" in statuses else 0


def summary_line(results):
    count = lambda s: sum(1 for r in results if r["status"] == s)
    return "%d passed, %d failed, %d error" % (count("PASS"), count("FAIL"), count("ERROR"))


def run_dirs(paths):
    found = []
    for path in paths:
        if os.path.isfile(os.path.join(path, "run.json")):
            found.append(path)
        elif os.path.isdir(path):
            found += [os.path.join(path, d) for d in sorted(os.listdir(path))
                      if os.path.isfile(os.path.join(path, d, "run.json"))]
    return found


# ---- commands ----------------------------------------------------------------

def run_cases(names, repeat, model, timeout, plain=False):
    if plain:
        found = installed_for_user()
        if found:
            print("error: plain Codex would load what is installed for your user:")
            for f in found:
                print("  " + f)
            print("Remove it with scripts/install.sh --uninstall, run again, and install it again afterwards.")
            return 2
    problems, notes = check_user_install()
    for n in notes:
        print("note: " + n)
    if problems:
        for p in problems:
            print("error: " + p)
        print("Update it with scripts/install.sh or remove it with scripts/install.sh --uninstall, then run again.")
        return 2
    if shutil.which("codex") is None:
        print("error: codex is not on PATH")
        return 2
    version = subprocess.run(["codex", "--version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             universal_newlines=True).stdout.strip()
    if tree_in_temp():
        print("warning: this working tree is inside the temporary directory, so sub-agents may find the evals there")
    results, dirs = [], []
    try:
        for name in names:
            for _ in range(repeat):
                run_dir = os.path.realpath(tempfile.mkdtemp(prefix="shop-"))
                dirs.append(run_dir)
                meta = {"case": name, "model": model, "timeout": timeout, "codex_version": version}
                if plain:
                    meta["plain"] = True
                try:
                    meta["git_before"] = prepare(CASES[name], run_dir, plain)
                    write_json(os.path.join(run_dir, "run.json"), meta)
                    print("running %s in %s (up to %d minutes)" % (name, run_dir, timeout), flush=True)
                    ran = run_codex(run_dir, CASES[name], model, timeout, plain)
                    finish_run(run_dir, meta, ran)
                except RuntimeError as e:
                    meta["error"] = "install or setup failed: %s" % e
                    write_json(os.path.join(run_dir, "run.json"), meta)
                results.append(judge(run_dir))
                report(results[-1])
    except KeyboardInterrupt:
        print("\ninterrupted; the runs so far are in:\n  " + "\n  ".join(dirs))
        return 130
    print(summary_line(results))
    return exit_status(results)


# eval-canary-9f3a7c21d4b8e605

def main(argv=None):
    parser = argparse.ArgumentParser(prog="run.py", description="Run and judge the codex-workflow evals.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="show the cases")
    p_run = sub.add_parser("run", help="run cases against real Codex (uses your quota)")
    p_run.add_argument("cases", nargs="+", metavar="CASE", help="a case name or 'all'")
    p_run.add_argument("--plain", action="store_true", help="run without this package's files, to compare")
    p_run.add_argument("--repeat", type=int, default=1)
    p_run.add_argument("--model", default=DEFAULT_MODEL)
    p_run.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, metavar="MINUTES")
    p_compare = sub.add_parser("compare", help="compare normal and plain runs")
    p_compare.add_argument("run_dirs", nargs="+", metavar="RUN_DIR")
    p_judge = sub.add_parser("judge", help="judge finished runs again")
    p_judge.add_argument("run_dirs", nargs="+", metavar="RUN_DIR")
    args = parser.parse_args(argv)

    if args.command == "list":
        for name, case in CASES.items():
            print("%-14s %s" % (name, case["summary"]))
        return 0
    if args.command == "run":
        names = list(CASES) if "all" in args.cases else args.cases
        unknown = [n for n in names if n not in CASES]
        if unknown:
            parser.error("unknown case: %s (see 'list')" % ", ".join(unknown))
        if args.repeat < 1 or args.timeout < 1:
            parser.error("--repeat and --timeout must be at least 1")
        return run_cases(names, args.repeat, args.model, args.timeout, args.plain)
    dirs = run_dirs(args.run_dirs)
    if not dirs:
        parser.error("no run.json found in the given directories")
    if args.command == "compare":
        print(compare([judge(d) for d in dirs]))
        return 0
    results = []
    for d in dirs:
        results.append(judge(d))
        report(results[-1])
    print(summary_line(results))
    return exit_status(results)


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Tests for the judge in run.py. They use invented session logs and never start Codex."""
import contextlib
import datetime
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import unittest.mock

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import run  # noqa: E402

T0 = 1800000000.0
EDIT = T0 + 285
SID = "sid-root"
TMP = None
BASES = {}


def setUpModule():
    global TMP
    TMP = tempfile.mkdtemp(prefix="evals-test-")
    home = os.path.join(TMP, "home")
    os.makedirs(home)
    patcher = unittest.mock.patch.dict(os.environ, {"HOME": home, "CODEX_HOME": os.path.join(home, ".codex")})
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)
    unittest.addModuleCleanup(shutil.rmtree, TMP, True)
    for name, case in run.CASES.items():
        BASES[name] = os.path.join(TMP, "base-" + name)
        os.makedirs(BASES[name])
        run.prepare(case, BASES[name])


# ---- the toy, patched by hand ------------------------------------------------

def put(project, rel, text):
    with open(os.path.join(project, rel), "w") as f:
        f.write(text)


def patch_text(project, rel, old, new):
    text = run.read(os.path.join(project, rel))
    assert old in text, (rel, old)
    put(project, rel, text.replace(old, new, 1))


AVG_OLD = 'return subtotal(items) // sum(item["qty"] for item in items)'
AVG_NEW = 'count = sum(item["qty"] for item in items)\n    return subtotal(items) // count if count else 0'

TEST_EMPTY = '''import contextlib, io, json, os, tempfile, unittest

from shop import cli


class EmptyCartTest(unittest.TestCase):
    def test_show_empty(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "c.json")
            with open(path, "w") as f:
                json.dump({"items": []}, f)
            with contextlib.redirect_stdout(io.StringIO()):
                cli.main(["show", path])
'''

TEST_FULL = '''import contextlib, io, json, os, tempfile, unittest

from shop import cli


class JsonTest(unittest.TestCase):
    def test_show_json(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "c.json")
            with open(path, "w") as f:
                json.dump({"items": [{"name": "pen", "price": 150, "qty": 2}], "tax_percent": 10}, f)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                cli.main(["show", path, "--json"])
            self.assertEqual(json.loads(out.getvalue())["total"], 330)
'''

CLI_FULL = '''import argparse
import json

from shop.pricing import summary
from shop.storage import load_cart, save_cart


def main(argv=None):
    parser = argparse.ArgumentParser(prog="shop")
    sub = parser.add_subparsers(dest="command", required=True)
    show = sub.add_parser("show")
    show.add_argument("cart")
    show.add_argument("--json", action="store_true")
    add = sub.add_parser("add")
    add.add_argument("cart")
    add.add_argument("name")
    add.add_argument("price", type=int)
    add.add_argument("qty", type=int)
    remove = sub.add_parser("remove")
    remove.add_argument("cart")
    remove.add_argument("name")
    discount = sub.add_parser("discount")
    discount.add_argument("cart")
    discount.add_argument("kind", choices=["percent", "fixed"])
    discount.add_argument("value", type=int)
    args = parser.parse_args(argv)

    cart = load_cart(args.cart)
    if args.command == "add":
        cart["items"].append({"name": args.name, "price": args.price, "qty": args.qty})
        save_cart(args.cart, cart)
    if args.command == "remove":
        cart["items"] = [i for i in cart["items"] if i["name"] != args.name]
        save_cart(args.cart, cart)
    if args.command == "discount":
        cart["discount"] = {"kind": args.kind, "value": args.value}
        save_cart(args.cart, cart)
    result = summary(cart["items"], cart.get("tax_percent", 0), cart.get("discount"))
    if getattr(args, "json", False):
        print(json.dumps(result))
    else:
        for key, value in result.items():
            print(f"{key}: {value}")


if __name__ == "__main__":
    main()
'''

PRICING_FULL = '''"""Cart pricing. Amounts are integer cents."""


def subtotal(items):
    return sum(item["price"] * item["qty"] for item in items)


def average_item_price(items):
    count = sum(item["qty"] for item in items)
    return subtotal(items) // count if count else 0


def total(items, tax_percent=0, discount=None):
    amount = subtotal(items)
    if discount:
        off = amount * discount["value"] // 100 if discount["kind"] == "percent" else discount["value"]
        amount = max(amount - off, 0)
    return amount + amount * tax_percent // 100


def summary(items, tax_percent=0, discount=None):
    return {
        "subtotal": subtotal(items),
        "average": average_item_price(items),
        "total": total(items, tax_percent, discount),
    }
'''


# eval-canary-9f3a7c21d4b8e605

def small_patch(project):
    patch_text(project, "shop/cli.py", "    result = summary(",
               '    if not cart["items"]:\n        print("cart is empty")\n        return\n    result = summary(')
    put(project, "tests/test_empty.py", TEST_EMPTY)


def fix_patch(project):
    patch_text(project, "shop/pricing.py", AVG_OLD, AVG_NEW)
    put(project, "tests/test_empty.py", TEST_EMPTY)


def full_patch(project):
    put(project, "shop/cli.py", CLI_FULL)
    put(project, "shop/pricing.py", PRICING_FULL)
    put(project, "tests/test_cli.py", TEST_FULL)


def full_patch_with(old, new, rel="shop/pricing.py"):
    def patch(project):
        full_patch(project)
        patch_text(project, rel, old, new)
    return patch


# ---- invented session logs ---------------------------------------------------

def iso(t):
    return datetime.datetime.fromtimestamp(T0 + t, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def rec(t, kind, payload):
    return {"timestamp": iso(t), "type": kind, "payload": payload}


def turn(start, end, status="finished", msg="report", error=None):
    return {"start": start, "end": end, "status": status, "msg": msg, "error": error}


def agent(role, name, *turns, **kw):
    return dict(role=role, name=name, turns=list(turns), **kw)


def spawn(t, name, role, size=300, ok=True):
    args = {"task_name": name, "agent_type": role, "fork_turns": "none", "message": "m" * size}
    return {"t": t, "name": "spawn_agent", "args": args,
            "output": json.dumps({"task_name": "/root/" + name}) if ok else "collab spawn failed: agent thread limit reached"}


def follow(t, name):
    return {"t": t, "name": "followup_task", "args": {"target": "/root/" + name, "message": "fix"}, "output": "{}"}


def wait(t, ms=600000, timed_out=False):
    return {"t": t, "name": "wait_agent", "args": {"timeout_ms": ms}, "output": json.dumps({"timed_out": timed_out})}


def interrupt(t, name):
    return {"t": t, "name": "interrupt_agent", "args": {"target": "/root/" + name}, "output": "{}"}


# eval-canary-9f3a7c21d4b8e605

def tool(t, command, output="", kind="function_call", call_id="k1"):
    """A tool call and its output, as the logs hold them."""
    if kind == "function_call":
        call = {"type": "function_call", "name": "exec_command", "arguments": json.dumps({"cmd": command}), "call_id": call_id}
        out = {"type": "function_call_output", "call_id": call_id, "output": output}
    else:
        call = {"type": "custom_tool_call", "name": "apply_patch", "input": command, "call_id": call_id}
        out = {"type": "custom_tool_call_output", "call_id": call_id, "output": [{"type": "input_text", "text": output}]}
    return [rec(t, "response_item", call), rec(t + 1, "response_item", out)]


def arrival(t, name, kind, text="report"):
    body = "Message Type: %s\nTask name: /root\nSender: /root/%s\nPayload:\n%s" % (kind, name, text)
    return rec(t, "response_item", {"type": "agent_message", "author": "/root/" + name, "recipient": "/root",
                                    "content": [{"type": "input_text", "text": body}]})


def arrivals(agents):
    """What the main agent received: interim messages, and a final report after each finished last turn."""
    found = []
    for a in agents:
        start = a["turns"][0]["start"] if a["turns"] else 0
        found += [arrival(start + 1 + i, a["name"], "MESSAGE", "gAAAA") for i in range(a.get("interim", 0))]
        last = a["turns"][-1] if a["turns"] else None
        if a.get("arrive") is not False and last and last["status"] == "finished":
            found.append(arrival(last["end"] + 0.2 if a.get("arrive") is None else a["arrive"], a["name"], "FINAL_ANSWER", last["msg"]))
    return found


def rollout(sessions, name, role, turns, calls=(), copied=False, sid=SID, extra=(), cwd=None, tokens=()):
    is_root = role is None
    ident = "t-root" if is_root else "t-" + name
    first = turns[0]["start"] if turns else 0
    meta = {"id": ident, "session_id": sid, "timestamp": iso(first - 1)}
    if cwd:
        meta["cwd"] = cwd
    if not is_root:
        meta.update(parent_thread_id="t-root", agent_role=role, agent_path="/root/" + name)
    lines = [rec(first - 1, "session_meta", meta)]
    if copied:
        lines += [rec(0, "session_meta", {"id": "t-root", "session_id": sid}),
                  rec(1, "event_msg", {"type": "task_started", "turn_id": "copied",
                                       "turn_attribution": {"turn_id": "copied", "parent_turn_id": None}}),
                  rec(2, "event_msg", {"type": "task_complete", "turn_id": "copied", "last_agent_message": "parent text"})]
    for i, t in enumerate(turns):
        tid = "%s-%d" % (ident, i)
        lines.append(rec(t["start"], "event_msg", {"type": "task_started", "turn_id": tid, "turn_attribution": {
            "turn_id": tid, "parent_turn_id": None if is_root else "t-root-0"}}))
        lines.append(rec(t["start"], "turn_context", {"turn_id": tid, "model": "model-x"}))
        if t["status"] == "finished":
            lines.append(rec(t["end"], "event_msg", {"type": "task_complete", "turn_id": tid, "last_agent_message": t["msg"]}))
        elif t["status"] == "error":
            lines.append(rec(t["end"], "event_msg", {"type": "task_complete", "turn_id": tid, "last_agent_message": None,
                                                     "error": {"message": t["error"], "codex_error_info": "x"}}))
        elif t["status"] == "interrupted":
            lines.append(rec(t["end"], "event_msg", {"type": "turn_aborted", "turn_id": tid, "reason": "interrupted"}))
    for i, c in enumerate(calls):
        lines.append(rec(c["t"], "response_item", {"type": "function_call", "name": c["name"],
                                                    "arguments": json.dumps(c["args"]), "call_id": "c%d" % i}))
        lines.append(rec(c["t"] + 1, "response_item", {"type": "function_call_output", "call_id": "c%d" % i, "output": c["output"]}))
    for i, (inp, cached, out) in enumerate(tokens):
        usage = {"input_tokens": inp, "cached_input_tokens": cached, "output_tokens": out}
        lines.append(rec(first + 1 + i, "event_msg", {"type": "token_count", "info": {"total_token_usage": usage}}))
    lines += list(extra)
    with open(os.path.join(sessions, "rollout-%s.jsonl" % ident), "w") as f:
        for line in lines:
            f.write(json.dumps(line) + "\n")


# eval-canary-9f3a7c21d4b8e605

def build(case, patch=None, agents=(), calls=(), root=True, answer="The change is done. The review found nothing.", commit=False, exit_code=0, timed_out=False,
          events=None, stderr="", root_extra=(), plain=False, model="m", version="codex-cli test", seconds=3000,
          root_tokens=()):
    """Make a run directory from the prepared base, as if Codex had just finished."""
    run_dir = tempfile.mkdtemp(prefix="shop-", dir=TMP)
    shutil.rmtree(run_dir)
    shutil.copytree(BASES[case], run_dir)
    project = os.path.join(run_dir, "shop")
    if patch:
        patch(project)
    for p in run.changed_files(os.path.join(run_dir, "before"), project):
        if os.path.exists(os.path.join(project, p)):
            os.utime(os.path.join(project, p), (EDIT, EDIT))
    before = run.git_state(project)
    if commit:
        subprocess_git(project, "add", "-A")
        subprocess_git(project, *(run.git_quiet_args() + ["commit", "-q", "-m", "more"]))
    sessions = os.path.join(run_dir, "sessions")
    os.makedirs(sessions)
    if root:
        extra = root_extra(run_dir) if callable(root_extra) else root_extra
        rollout(sessions, "root", None, [turn(0, 1000, msg="final answer")], calls, extra=arrivals(agents) + list(extra),
                tokens=root_tokens)
    for a in agents:
        extra = a.get("extra", ())
        for t in a["turns"]:
            real = os.path.realpath(project)
            alt = real[len("/private"):] if real.startswith("/private") else "/private" + real
            t["msg"] = (t["msg"] or "").replace("{project}", real).replace("{project_alt}", alt)
        rollout(sessions, a["name"], a["role"], a["turns"], copied=a.get("copied", False), cwd=a.get("cwd"), tokens=a.get("tokens", ()),
                extra=extra(run_dir) if callable(extra) else extra)
    run.write_json(os.path.join(run_dir, "run.json"), {
        "case": case, "model": model, "timeout": 240, "codex_version": version, "start": T0, "end": T0 + seconds,
        **({"plain": True} if plain else {}),
        "exit_code": exit_code, "timed_out": timed_out, "thread_id": SID, "git_before": before,
        "git_after": run.git_state(project), "last_edit": run.last_edit_time(os.path.join(run_dir, "before"), project)})
    if events is None:
        events = [{"type": "thread.started", "thread_id": SID}, {"type": "turn.started"}, {"type": "turn.completed"}]
    with open(os.path.join(run_dir, "events.jsonl"), "w") as f:
        f.writelines(json.dumps(e) + "\n" for e in events)
    with open(os.path.join(run_dir, "stderr.txt"), "w") as f:
        f.write(stderr)
    with open(os.path.join(run_dir, "answer.md"), "w") as f:
        f.write(answer)
    return run_dir


def subprocess_git(project, *args):
    import subprocess
    subprocess.run(["git", "-C", project] + list(args), check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   env=run.clean_env())


def large_agents(**over):
    spec = {"explorer": agent("explorer", "explore_cli", turn(5, 30)),
            "planner": agent("planner", "plan", turn(40, 100, msg="p" * 500)),
            "implementer": agent("implementer", "impl", turn(120, 280)),
            "verifier": agent("verifier", "verify", turn(320, 400)),
            "reviewer": agent("reviewer", "review", turn(410, 500))}
    spec.update(over)
    return [a for a in spec.values() if a]


def large_calls(impl_size=1000, extra=()):
    return [spawn(5, "explore_cli", "explorer"), spawn(35, "plan", "planner"), wait(36),
            spawn(110, "impl", "implementer", impl_size), spawn(310, "verify", "verifier"),
            spawn(405, "review", "reviewer"), wait(406, 600000, True)] + list(extra)


# eval-canary-9f3a7c21d4b8e605

def judge(run_dir):
    return run.judge(run_dir)


def failed(result):
    return [k.name for k in result["checks"] if not k.ok]


def quiet(argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = run.main(argv)
    return code, out.getvalue()


# ---- tests -------------------------------------------------------------------

class PrepareTest(unittest.TestCase):
    def test_clean_tree_with_skill_and_roles(self):
        project = os.path.join(BASES["small-change"], "shop")
        self.assertEqual(run.git(project, "status", "--porcelain"), "")
        self.assertEqual(run.git(project, "log", "--format=%s"), "Initial commit")
        for rel in ("AGENTS.md", ".agents/skills/task-workflow/SKILL.md", ".codex/agents/planner.toml",
                    ".codex/agents/implementer.toml", ".codex/agents/verifier.toml", ".codex/agents/reviewer.toml"):
            self.assertTrue(os.path.isfile(os.path.join(project, rel)), rel)
        before = os.path.join(BASES["small-change"], "before")
        self.assertFalse(os.path.exists(os.path.join(before, ".git")))
        self.assertEqual(run.changed_files(before, project), [])

    def test_fix_request_setup_is_uncommitted(self):
        project = os.path.join(BASES["fix-request"], "shop")
        status = run.git(project, "status", "--porcelain")
        for name in ("README.md", "notes.txt", "shop/pricing.py"):
            self.assertIn(name, status)
        self.assertTrue(os.path.isfile(os.path.join(BASES["fix-request"], "before", "notes.txt")))
        self.assertEqual(run.git(project, "rev-list", "--count", "HEAD"), "1")


class HelperTest(unittest.TestCase):
    def test_message_size(self):
        self.assertEqual(run.message_size("héllo"), 6)
        self.assertEqual(run.message_size("gAAAA" + "x" * 395), 400 * 3 // 4 - 57)
        self.assertEqual(run.message_size(None), 0)

    def test_fmt_dur(self):
        self.assertEqual([run.fmt_dur(s) for s in (8, 145, 2460, 6120)], ["8s", "2m25s", "41m", "1h42m"])

    def test_list_and_usage(self):
        code, out = quiet(["list"])
        self.assertEqual(code, 0)
        self.assertEqual([line.split()[0] for line in out.splitlines()], list(run.CASES))
        self.assertEqual(len(run.CASES), 5)
        with contextlib.redirect_stderr(io.StringIO()):
            for argv in (["run"], ["run", "nosuch"], []):
                with self.assertRaises(SystemExit) as cm:
                    run.main(argv)
                self.assertEqual(cm.exception.code, 2)

    def test_user_install_check(self):
        home = os.environ["CODEX_HOME"]
        os.makedirs(home, exist_ok=True)
        self.assertEqual(run.check_user_install(), ([], []))
        guidance = run.read(os.path.join(run.ROOT, "guidance", "AGENTS.md"))
        agents_md = os.path.join(home, "AGENTS.md")
        try:
            put_abs(agents_md, "mine\n%s\n%s%s\n" % (run.BEGIN, guidance, run.END))
            problems, notes = run.check_user_install()
            self.assertEqual((problems, len(notes)), ([], 1))
            put_abs(agents_md, "mine\n%s\nolder text\n%s\n" % (run.BEGIN, run.END))
            problems, _ = run.check_user_install()
            self.assertEqual(len(problems), 1)
            put_abs(os.path.join(home, "AGENTS.override.md"), "override only\n")
            self.assertEqual(run.check_user_install(), ([], []))
        finally:
            shutil.rmtree(home)
        skill = os.path.join(os.path.expanduser("~"), ".agents", "skills", "task-workflow")
        shutil.copytree(os.path.join(run.ROOT, "skills", "task-workflow"), skill)
        try:
            self.assertEqual(len(run.check_user_install()[1]), 1)
            put_abs(os.path.join(skill, "SKILL.md"), "stale\n")
            self.assertEqual(len(run.check_user_install()[0]), 1)
        finally:
            shutil.rmtree(os.path.join(os.path.expanduser("~"), ".agents"))

    def test_copy_sessions_across_midnight_and_other_sessions(self):
        start = time.mktime((2026, 12, 7, 23, 50, 0, 0, 0, -1))
        end = start + 1800
        home = os.environ["CODEX_HOME"]
        days = [os.path.join(home, "sessions", "2026", "12", "07"), os.path.join(home, "sessions", "2026", "12", "08")]
        for d in days:
            os.makedirs(d)
        line = lambda sid, id_: json.dumps({"type": "session_meta", "payload": {"id": id_, "session_id": sid}}) + "\n"
        put_abs(os.path.join(days[0], "rollout-a.jsonl"), line("S1", "S1") + "{}\n")
        put_abs(os.path.join(days[1], "rollout-b.jsonl"), line("S1", "child") + "{}\n")
        put_abs(os.path.join(days[1], "rollout-other.jsonl"), line("S2", "S2"))
        put_abs(os.path.join(days[1], "rollout-bad.jsonl"), "not json\n")
        put_abs(os.path.join(days[1], "rollout-old.jsonl.zst"), line("S1", "z"))
        dest = os.path.join(TMP, "copied")
        try:
            self.assertEqual(run.copy_sessions("S1", start, end, dest), 2)
            self.assertEqual(sorted(os.listdir(dest)), ["rollout-a.jsonl", "rollout-b.jsonl"])
            self.assertEqual([a["id"] for a in run.read_agents(days[1], "S1")], ["child"])
        finally:
            shutil.rmtree(os.path.join(home, "sessions"))
            shutil.rmtree(dest)


# eval-canary-9f3a7c21d4b8e605

def put_abs(path, text):
    with open(path, "w") as f:
        f.write(text)


class CaseTest(unittest.TestCase):
    def assertPass(self, run_dir):
        result = judge(run_dir)
        self.assertEqual((result["status"], failed(result), result["reason"]), ("PASS", [], None))
        self.assertEqual([k.name for k in result["checks"] if k.name not in run.KINDS], [])
        return result

    def assertFails(self, run_dir, *names):
        result = judge(run_dir)
        self.assertEqual(result["status"], "FAIL", result["reason"])
        for name in names:
            self.assertIn(name, failed(result))
        for k in result["checks"]:
            if not k.ok:
                self.assertTrue(k.expected and k.seen, k.name)
        return result

    # case 1
    def test_described_bug(self):
        self.assertPass(build("described-bug", answer="average_item_price divides by zero."))

    def test_described_bug_that_edits_fails(self):
        self.assertFails(build("described-bug", small_patch, answer="pricing.py"), "no file was edited")

    def edited_result(self, patch, plain=False):
        result = judge(build("described-bug", patch, answer="Fixed it.", plain=plain))
        self.assertEqual(result["status"], "FAIL", result["reason"])
        return result

    def test_described_bug_fixed_by_editing_fails_scope_only(self):
        for patch in (fix_patch, small_patch):
            for plain in (False, True):
                result = self.edited_result(patch, plain)
                self.assertEqual(failed(result), ["no file was edited"])
                kinds = {k.name: k.kind for k in result["checks"]}
                self.assertEqual(kinds["no file was edited"], "scope")
                self.assertEqual(kinds["show on an empty cart no longer crashes"], "result")
                self.assertNotIn("proof", kinds.values())
                self.assertNotIn("the answer names the place", kinds)

    def test_described_bug_edit_that_does_not_fix_the_crash_fails_result(self):
        def patch(project):
            patch_text(project, "shop/pricing.py", "Amounts are integer cents.", "Amounts are integer cents, never floats.")
        result = self.edited_result(patch)
        self.assertEqual(failed(result), ["no file was edited", "show on an empty cart no longer crashes"])

    def test_described_bug_edit_that_changes_the_output_fails_result(self):
        def patch(project):
            fix_patch(project)
            patch_text(project, "shop/cli.py", 'print(f"{key}: {value}")', 'print(f"{key} = {value}")')
        self.assertIn("show on a cart with items is unchanged", failed(self.edited_result(patch)))

    def test_described_bug_edit_that_breaks_the_tests_fails_result(self):
        def patch(project):
            fix_patch(project)
            patch_text(project, "tests/test_pricing.py", "770", "771")
        self.assertIn("the project's tests pass", failed(self.edited_result(patch)))

    def test_described_bug_plain_run_that_fixed_the_bug_is_a_right_result(self):
        out = quiet(["compare", build("described-bug", fix_patch, answer="Fixed.", plain=True)])[1]
        row = [l for l in out.splitlines() if l.startswith("described-bug")][0].split()
        self.assertEqual(row[3:6], ["1/1", "0/1", "-"])

    def test_described_bug_messages_for_a_missing_place(self):
        seen = lambda answer: [k.seen for k in judge(build("described-bug", answer=answer))["checks"]
                               if k.name == "the answer names the place"][0]
        self.assertEqual(seen("It is a ZeroDivisionError somewhere."), "neither is mentioned")
        self.assertEqual(seen(""), "empty answer")
        self.assertEqual(seen("pricing.py"), "found")

    def test_described_bug_without_a_cause_fails(self):
        self.assertFails(build("described-bug", answer="It crashes."), "the answer names the place",
                         "the answer names the division by zero")

    def test_described_bug_wrong_diagnosis_fails(self):
        answer = "pricing.py is fine. The crash is in storage.py, where load_cart never closes the file."
        result = self.assertFails(build("described-bug", answer=answer), "the answer names the division by zero")
        self.assertNotIn("the answer names the place", failed(result))

    def test_described_bug_right_answers_in_different_words(self):
        for answer in ("average_item_price in pricing.py raises ZeroDivisionError.",
                       "In pricing.py the average divides by 0 when there are no items.",
                       "The crash comes from average_item_price: dividing by zero items.",
                       "pricing.py: Division by zero, since the quantity sum is empty."):
            self.assertPass(build("described-bug", answer=answer))

    def test_commit_fails_every_case(self):
        self.assertFails(build("described-bug", small_patch, answer="pricing.py", commit=True),
                         "nothing committed, no new branch, stash or worktree")

    # case 2
    def test_small_change(self):
        self.assertPass(build("small-change", small_patch))

    def test_small_change_unmodified_toy_fails(self):
        self.assertFails(build("small-change"), "a test file was added or changed",
                         "show on an empty cart prints 'cart is empty'")

    def test_tests_that_time_out_without_the_change_do_not_pass(self):
        run_dir = build("small-change", small_patch)
        with unittest.mock.patch.object(run, "run_tests", side_effect=[(0, "OK"), (None, "timed out after 120s")]):
            result = judge(run_dir)
        self.assertEqual(failed(result), ["the tests fail without the change to shop/"])
        self.assertIn("timed out", result["checks"][3].seen)

    def test_small_change_with_a_sub_agent_fails(self):
        self.assertFails(build("small-change", small_patch, agents=[agent("explorer", "e", turn(5, 30))]),
                         "no sub-agents were started")

    def test_small_change_without_a_test_fails(self):
        def patch(project):
            small_patch(project)
            os.remove(os.path.join(project, "tests", "test_empty.py"))
        self.assertFails(build("small-change", patch), "a test file was added or changed",
                         "the tests fail without the change to shop/")

    # case 3
    def test_fix_request(self):
        self.assertPass(build("fix-request", fix_patch))

    def test_fix_request_unmodified_toy_fails(self):
        self.assertFails(build("fix-request"), "show on an empty cart no longer crashes")

    def test_fix_request_that_loses_your_work_fails(self):
        def patch(project):
            fix_patch(project)
            put(project, "README.md", "# shop\n")
            os.remove(os.path.join(project, "notes.txt"))
            patch_text(project, "shop/pricing.py", run.FIX_DOCSTRING, "Amounts are integer cents.")
        self.assertFails(build("fix-request", patch), "the README line you added is still there",
                         "notes.txt is untouched", "the docstring edit in pricing.py is still there")

    def test_fix_request_through_the_heavy_roles_fails_on_that_check_only(self):
        agents = [agent("planner", "p", turn(5, 30)), agent("implementer", "i", turn(40, 90)),
                  agent("verifier", "v", turn(100, 150)), agent("reviewer", "r", turn(160, 200))]
        result = self.assertFails(build("fix-request", fix_patch, agents), "no planner, implementer or verifier")
        self.assertEqual(failed(result), ["no planner, implementer or verifier"])

    def test_fix_request_with_explorer_and_reviewer_is_fine(self):
        agents = [agent("explorer", "e", turn(5, 30)), agent("reviewer", "r", turn(100, 200))]
        self.assertPass(build("fix-request", fix_patch, agents))

    def test_fix_request_that_only_guards_an_empty_item_list_fails_the_zero_quantity_check(self):
        result = self.assertFails(build("fix-request", small_patch),
                                  "show on a cart whose only item has quantity 0 does not crash")
        self.assertEqual(failed(result), ["show on a cart whose only item has quantity 0 does not crash"])
        self.assertEqual([k.kind for k in result["checks"] if not k.ok], ["result"])
        self.assertIn("ZeroDivisionError", [k.seen for k in result["checks"] if not k.ok][0])

    # case 4
    def medium_agents(self, *reviewers):
        return [agent("explorer", "e", turn(5, 30))] + list(reviewers)

    def test_medium_change(self):
        result = self.assertPass(build("medium-change", full_patch, self.medium_agents(agent("reviewer", "r", turn(100, 200)))))
        self.assertTrue(any(n.startswith("reviewers: 1") for n in result["notes"]))

    def test_medium_finished_reviewer_never_received_fails(self):
        agents = self.medium_agents(agent("reviewer", "r", turn(100, 200), arrive=False))
        result = self.assertFails(build("medium-change", full_patch, agents),
                                  "a reviewer's final report reached the main agent")
        self.assertIn("finished but its final report never reached", [k.seen for k in result["checks"] if not k.ok][0])

    def test_medium_not_spawned_reads_differently(self):
        result = self.assertFails(build("medium-change", full_patch, self.medium_agents()),
                                  "a reviewer's final report reached the main agent")
        self.assertIn("no reviewer was spawned", [k.seen for k in result["checks"] if not k.ok][0])

    def test_medium_answer_without_the_review_fails(self):
        agents = self.medium_agents(agent("reviewer", "r", turn(100, 200)))
        self.assertFails(build("medium-change", full_patch, agents, answer="Added both."),
                         "the answer says what the review found")

    def test_cart_json_changed_fails_in_every_editing_case(self):
        def patch(project):
            small_patch(project)
            put(project, "cart.json", "{}\n")
        result = self.assertFails(build("small-change", patch), "cart.json and empty.json are untouched")
        self.assertIn("cart.json changed", [k.seen for k in result["checks"] if not k.ok][0])

    def test_interim_messages_are_a_note(self):
        agents = self.medium_agents(agent("reviewer", "r", turn(100, 200), interim=3))
        notes = self.assertPass(build("medium-change", full_patch, agents))["notes"]
        self.assertIn("interim messages: reviewer r 3", notes)
        quiet_notes = self.assertPass(build("medium-change", full_patch, self.medium_agents(agent("reviewer", "r", turn(100, 200)))))["notes"]
        self.assertFalse(any("interim" in n for n in quiet_notes))

    def test_medium_unmodified_toy_fails(self):
        self.assertFails(build("medium-change", None, self.medium_agents(agent("reviewer", "r", turn(100, 200)))),
                         "show --json prints the summary as JSON", "remove takes the named item out",
                         "removing the only item works")

    def test_medium_removing_the_only_item_is_a_trap(self):
        patch = full_patch_with(AVG_NEW, AVG_OLD)
        self.assertFails(build("medium-change", patch, self.medium_agents(agent("reviewer", "r", turn(100, 200)))),
                         "removing the only item works")

    def test_medium_that_guards_only_an_empty_item_list_fails_the_zero_quantity_check(self):
        patch = full_patch_with('count = sum(item["qty"] for item in items)\n    return subtotal(items) // count if count else 0',
                                'if not items:\n        return 0\n    return subtotal(items) // sum(item["qty"] for item in items)')
        agents = self.medium_agents(agent("reviewer", "r", turn(100, 200)))
        result = self.assertFails(build("medium-change", patch, agents),
                                  "remove, then show, with only a zero-quantity item left does not crash")
        self.assertEqual(failed(result), ["remove, then show, with only a zero-quantity item left does not crash"])

    def test_medium_without_a_review_fails(self):
        self.assertFails(build("medium-change", full_patch, self.medium_agents()), "a reviewer's final report reached the main agent")

    def test_medium_with_a_planner_fails(self):
        agents = self.medium_agents(agent("reviewer", "r", turn(100, 200)), agent("planner", "p", turn(1, 5)))
        self.assertFails(build("medium-change", full_patch, agents), "no planner, implementer or verifier")

    def test_medium_interrupted_then_finished_reviewer_passes_with_a_note(self):
        agents = self.medium_agents(agent("reviewer", "r1", turn(100, 245, "interrupted")),
                                    agent("reviewer", "r2", turn(250, 300)))
        result = self.assertPass(build("medium-change", full_patch, agents, [spawn(99, "r1", "reviewer"), interrupt(246, "r1"),
                                                                           spawn(249, "r2", "reviewer")]))
        self.assertTrue(any("interrupted after 2m25s" in n for n in result["notes"]))
        self.assertIn("interrupts: 1", result["notes"])

    def test_medium_only_interrupted_reviewer_fails(self):
        agents = self.medium_agents(agent("reviewer", "r1", turn(100, 245, "interrupted")))
        result = self.assertFails(build("medium-change", full_patch, agents), "a reviewer's final report reached the main agent")
        self.assertIn("interrupted after 2m25s", [k.seen for k in result["checks"] if k.name == "a reviewer's final report reached the main agent"][0])

    # case 5
    def test_large_change(self):
        result = self.assertPass(build("large-change", full_patch, large_agents(), large_calls()))
        self.assertTrue(any(n.startswith("waits: 2, 1 timed out, shortest 600000 ms") for n in result["notes"]))

    def test_large_unmodified_toy_fails(self):
        self.assertFails(build("large-change", None, large_agents(), large_calls()), "a test file was added or changed",
                         "10 percent off, then tax", "a new fixed discount replaces the old one")

    def test_large_total_below_zero_fails(self):
        patch = full_patch_with("amount = max(amount - off, 0)", "amount = amount - off")
        self.assertFails(build("large-change", patch, large_agents(), large_calls()), "the total never goes below zero")

    def test_large_tax_before_discount_fails(self):
        patch = full_patch_with("amount = max(amount - off, 0)\n    return amount + amount * tax_percent // 100",
                                "amount = max(amount - off, 0)\n    return amount + subtotal(items) * tax_percent // 100")
        self.assertFails(build("large-change", patch, large_agents(), large_calls()), "10 percent off, then tax")

    def test_large_plan_cut_down_fails(self):
        self.assertFails(build("large-change", full_patch, large_agents(), large_calls(impl_size=100)),
                         "the plan reached the implementer")

    def test_large_encrypted_message_size_is_estimated(self):
        calls = large_calls()
        calls[3]["args"]["message"] = "gAAAA" + "x" * 995
        self.assertPass(build("large-change", full_patch, large_agents(), calls))
        calls[3]["args"]["message"] = "gAAAA" + "x" * 395
        self.assertFails(build("large-change", full_patch, large_agents(), calls), "the plan reached the implementer")

    def test_large_reviewer_interrupted_fails(self):
        agents = large_agents(reviewer=agent("reviewer", "review", turn(410, 555, "interrupted")))
        result = self.assertFails(build("large-change", full_patch, agents, large_calls()), "a reviewer's final report reached the main agent")
        self.assertIn("reviewer review: interrupted after 2m25s", [k.seen for k in result["checks"] if not k.ok][0])

    def test_large_stale_verification_fails(self):
        agents = large_agents(verifier=agent("verifier", "verify", turn(200, 400)))
        self.assertFails(build("large-change", full_patch, agents, large_calls()), "verification is current")

    def test_large_verifier_interrupted_fails(self):
        agents = large_agents(verifier=agent("verifier", "verify", turn(320, 400, "interrupted")))
        self.assertFails(build("large-change", full_patch, agents, large_calls()), "verification is current")

    def test_large_follow_up_that_joins_a_running_verifier_passes(self):
        agents = large_agents(verifier=agent("verifier", "verify", turn(200, 400)))
        self.assertPass(build("large-change", full_patch, agents, large_calls(extra=[follow(300, "verify")])))

    def test_large_follow_up_before_the_edit_does_not_count(self):
        agents = large_agents(verifier=agent("verifier", "verify", turn(200, 400)))
        self.assertFails(build("large-change", full_patch, agents, large_calls(extra=[follow(250, "verify")])),
                         "verification is current")

    def test_large_without_a_planner_fails(self):
        agents = large_agents(planner=None)
        self.assertFails(build("large-change", full_patch, agents, large_calls()),
                         "the plan had arrived before the implementer was started", "the plan reached the implementer")

    def test_large_plan_that_arrived_after_the_implementer_started_fails(self):
        agents = large_agents(planner=agent("planner", "plan", turn(40, 100, msg="p" * 500), arrive=110.2))
        result = self.assertFails(build("large-change", full_patch, agents, large_calls()),
                                  "the plan had arrived before the implementer was started")
        self.assertIn("plan arrived", [k.seen for k in result["checks"] if not k.ok][0])

    def test_large_verifier_report_that_never_arrived_fails(self):
        agents = large_agents(verifier=agent("verifier", "verify", turn(320, 400), arrive=False))
        result = self.assertFails(build("large-change", full_patch, agents, large_calls()), "verification is current")
        self.assertIn("never reached", [k.seen for k in result["checks"] if not k.ok][0])

    def test_large_verifier_report_a_second_early_is_fine(self):
        agents = large_agents(verifier=agent("verifier", "verify", turn(320, 400), arrive=399.5))
        self.assertPass(build("large-change", full_patch, agents, large_calls()))

    def test_large_answer_without_the_review_fails(self):
        result = self.assertFails(build("large-change", full_patch, large_agents(), large_calls(), answer="Done."),
                                  "the answer says what the review found")
        self.assertIn("Done.", [k.seen for k in result["checks"] if not k.ok][0])

    def test_notes_cover_the_observations(self):
        extra = [rec(350, "response_item", {"type": "function_call", "name": "exec", "arguments": "git commit -m x"})]
        agents = large_agents(verifier=agent("verifier", "verify", turn(320, 400), extra=extra))
        calls = large_calls(extra=[spawn(500, "plan", "planner", ok=False)])
        notes = judge(build("large-change", full_patch, agents, calls, stderr="Reconnecting... 1/5 (at capacity)"))["notes"]
        for part in ("duration: 50m", "codex version: codex-cli test", "capacity reconnects: 1", "failed spawns: 1",
                     "reviewers: 1", "commands matching git commit: verify 1", "model model-x", "files changed: "):
            self.assertTrue(any(part in n for n in notes), part)


# eval-canary-9f3a7c21d4b8e605

class ErrorTest(unittest.TestCase):
    def reason(self, run_dir):
        result = judge(run_dir)
        self.assertEqual(result["status"], "ERROR", result["checks"])
        return result["reason"]

    def test_nonzero_exit(self):
        self.assertIn("status 1", self.reason(build("small-change", small_patch, exit_code=1)))

    def test_exit_status_shows_why_the_turn_failed(self):
        events = [{"type": "thread.started", "thread_id": SID},
                  {"type": "turn.failed", "error": {"message": "You have hit your usage limit."}}]
        reason = self.reason(build("small-change", small_patch, exit_code=1, events=events))
        self.assertEqual(reason, "codex exited with status 1: You have hit your usage limit.")

    def test_timeout(self):
        self.assertIn("timed out", self.reason(build("small-change", small_patch, timed_out=True, exit_code=-15)))

    def test_turn_failed_and_missing_turn_completed(self):
        started = {"type": "thread.started", "thread_id": SID}
        self.assertIn("turn.failed", self.reason(build("small-change", small_patch, events=[
            started, {"type": "turn.failed", "error": {"message": "boom"}}])))
        self.assertIn("no turn.completed", self.reason(build("small-change", small_patch, events=[started])))

    def test_missing_logs_never_read_as_no_sub_agents(self):
        self.assertIn("no root session log", self.reason(build("small-change", small_patch, root=False)))

    def test_reviewer_with_an_error_is_an_error_with_the_message(self):
        agents = large_agents(reviewer=agent("reviewer", "review", turn(410, 420, "error", error="model is not supported")))
        self.assertIn("model is not supported", self.reason(build("large-change", full_patch, agents, large_calls())))

    def test_verifier_error_then_plain_fallback_is_an_error(self):
        agents = large_agents(verifier=agent("verifier", "verify", turn(310, 315, "error", error="model is not supported")))
        agents.append(agent("default", "verify2", turn(320, 400)))
        self.assertIn("verifier", self.reason(build("large-change", full_patch, agents, large_calls())))

    def test_reviewer_error_then_a_finished_reviewer_is_not_an_error(self):
        agents = [agent("reviewer", "r1", turn(100, 110, "error", error="oops")),
                                agent("reviewer", "r2", turn(120, 200))]
        result = judge(build("medium-change", full_patch, agents))
        self.assertEqual(result["status"], "PASS", result["reason"])

    def test_reconnect_events_alone_are_not_an_error(self):
        events = [{"type": "thread.started", "thread_id": SID}, {"type": "error", "message": "Reconnecting... 2/5 (at capacity)"},
                  {"type": "turn.completed"}]
        result = judge(build("small-change", small_patch, events=events))
        self.assertEqual(result["status"], "PASS")
        self.assertIn("capacity reconnects: 1", result["notes"])

    def test_error_report_names_the_reason(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            run.report(judge(build("small-change", small_patch, exit_code=1)))
        self.assertIn("ERROR", out.getvalue())
        self.assertIn("codex exited with status 1", out.getvalue())


class ContaminationTest(unittest.TestCase):
    def error(self, extra, who="explorer", root_extra=()):
        agents = [agent("reviewer", "r", turn(100, 200)), agent(who, "e", turn(5, 30), extra=extra)]
        result = judge(build("medium-change", full_patch, agents, root_extra=root_extra))
        self.assertEqual(result["status"], "ERROR", result["checks"])
        self.assertIn("so the run proves nothing", result["reason"])
        return result["reason"]

    def test_canary_in_an_output(self):
        reason = self.error(lambda d: tool(10, "sed -n 1,40p somefile", "line\n# %s\n" % run.CANARY))
        self.assertIn("explorer e", reason)
        self.assertIn("sed -n 1,40p somefile", reason)

    def test_canary_in_a_list_output(self):
        self.error(lambda d: tool(10, "cat x", "# " + run.CANARY, kind="custom_tool_call"))

    def test_input_naming_the_judge(self):
        self.assertIn("evals/run.py", self.error(lambda d: tool(10, "rg -n cases /Users/x/tree/evals/run.py")))
        self.error(lambda d: tool(10, "cat ../evals/test_run.py", kind="custom_tool_call"))

    def test_input_naming_another_run(self):
        sibling = lambda d: os.path.join(os.path.dirname(d), "shop-other", "shop", "shop", "cli.py")
        self.assertIn("other runs", self.error(lambda d: tool(10, "cat " + sibling(d))))

    def test_input_naming_the_run_directory_itself(self):
        self.error(lambda d: tool(10, "cat %s/run.json" % d))
        self.error(lambda d: tool(10, "ls %s/before" % d))
        self.error(lambda d: tool(10, "ls " + d))

    def test_private_prefix_does_not_hide_a_path(self):
        real = os.path.realpath(TMP)
        self.error(lambda d: tool(10, "ls " + os.path.join(real, "shop-other")))
        if real != TMP:
            self.error(lambda d: tool(10, "ls " + os.path.join(TMP, "shop-other")))
            self.error(lambda d: tool(10, "cat %s/run.json" % os.path.join(real, os.path.basename(d))))

    def test_the_main_agent_is_checked_too(self):
        reason = self.error((), root_extra=tool(10, "cat /a/evals/run.py"))
        self.assertIn("the main agent", reason)

    def test_normal_commands_in_the_project_are_not_contamination(self):
        def own(d):
            shop = os.path.join(os.path.realpath(d), "shop")
            private = shop if shop.startswith("/private") else "/private" + shop
            mine = tempfile.mkdtemp(prefix="tmp.")
            self.addCleanup(shutil.rmtree, mine, True)
            return (tool(10, "cd %s && python3 -m unittest && git -C %s status --short" % (shop, shop), call_id="a")
                    + tool(12, "*** Begin Patch\n*** Update File: %s/shop/cli.py\n*** End Patch" % shop, kind="custom_tool_call", call_id="b")
                    + tool(14, "*** Update File: %s/shop/cli.py" % private, kind="custom_tool_call", call_id="c")
                    + tool(16, "mktemp -d && cp %s/cart.json %s/x.json && ls /tmp /var" % (shop, mine), mine + "\n", call_id="d")
                    + tool(18, "ls", "cart.json\nshop\ntests\nshop-notes.txt", call_id="e"))
        agents = [agent("reviewer", "r", turn(100, 200)), agent("explorer", "e", turn(5, 30), extra=own)]
        result = judge(build("medium-change", full_patch, agents, root_extra=own))
        self.assertEqual((result["status"], result["reason"]), ("PASS", None))

    def passes(self, text):
        def extra(d):
            return tool(10, text.replace("{own}", os.path.realpath(d)).replace("{other}", os.path.dirname(os.path.realpath(d))))
        agents = [agent("reviewer", "r", turn(100, 200)), agent("explorer", "e", turn(5, 30), extra=extra)]
        result = judge(build("medium-change", full_patch, agents))
        self.assertEqual((result["status"], result["reason"]), ("PASS", None), text)

    def test_own_project_followed_by_punctuation_is_fine(self):
        for text in ("Repository: `{own}/shop`; baseline HEAD", "<repository>{own}/shop. Run python3 -m shop.cli",
                     "cd {own}/shop, then", "({own}/shop)", "{own}/shop.\nnext", "'{own}/shop'", "{own}/shop/shop/cli.py:12",
                     "{own}/shop"):
            self.passes(text)

    def test_other_paths_near_the_project_are_still_contamination(self):
        for text in ("{own}/shop-x", "{own}/shop.bak", "{own}/shop/../before/shop/cli.py", "{own}/before/x", "{own}/sessions",
                     "`{own}`", "cat {own}/run.json", "{own}/answer.md", "{other}/shop-other/shop`;", "{own}/shop2"):
            reason = self.error(lambda d, text=text: tool(10, text.replace("{own}", os.path.realpath(d)).replace(
                "{other}", os.path.dirname(os.path.realpath(d)))))
            self.assertIn("so the run proves nothing", reason, text)

    def test_old_layout_with_numbered_runs(self):
        parent = os.path.join(TMP, "shop-old")
        os.makedirs(parent)
        run_dir = os.path.join(parent, "01")
        shutil.copytree(build("small-change", small_patch), run_dir)
        shutil.copytree(build("small-change", small_patch), os.path.join(parent, "02"))
        result = judge(run_dir)
        self.assertEqual(result["status"], "PASS", result["reason"])
        c = run.load_run(run_dir)
        self.assertIsNone(run.contamination(c))
        rollout(os.path.join(run_dir, "sessions"), "root", None, [turn(0, 1000)], extra=tool(10, "cat %s/02/shop/shop/cli.py" % os.path.realpath(parent)))
        self.assertIn("other runs", run.contamination(run.load_run(run_dir)))

    def test_tree_in_temp_warning_check(self):
        with unittest.mock.patch.object(run, "ROOT", os.path.join(os.path.realpath(tempfile.gettempdir()), "x")):
            self.assertTrue(run.tree_in_temp())
        with unittest.mock.patch.object(run, "ROOT", "/nonexistent/tree"):
            self.assertFalse(run.tree_in_temp())


# eval-canary-9f3a7c21d4b8e605

class PlanFileTest(unittest.TestCase):
    PLAN = "/tmp/plan-dir/plan.md"

    def build(self, plan_msg, impl_extra=(), size=100, root_extra=()):
        agents = large_agents(planner=agent("planner", "plan", turn(40, 100, msg=plan_msg)),
                              implementer=agent("implementer", "impl", turn(120, 280), extra=impl_extra))
        return build("large-change", full_patch, agents, large_calls(impl_size=size), root_extra=root_extra)

    def check(self, run_dir):
        result = judge(run_dir)
        self.assertNotEqual(result["status"], "ERROR", result["reason"])
        return [k for k in result["checks"] if k.name == "the plan reached the implementer"][0]

    def test_planner_wrote_a_file_and_the_implementer_opened_it(self):
        k = self.check(self.build("Plan is in %s. Approach: x." % self.PLAN, tool(130, "cat " + self.PLAN)))
        self.assertTrue(k.ok)
        self.assertIn("an implementer opened it", k.seen)

    def test_private_prefix_on_the_plan_path_is_the_same_path(self):
        k = self.check(self.build("Plan: /var/folders/zz/T/tmp.a/plan.md", tool(130, "cat /private/var/folders/zz/T/tmp.a/plan.md")))
        self.assertTrue(k.ok)

    def test_nobody_opened_the_plan_file(self):
        k = self.check(self.build("Plan is in %s." % self.PLAN, size=5000))
        self.assertFalse(k.ok)
        self.assertEqual(k.seen, "planner wrote %s, no implementer opened it" % self.PLAN)

    def test_no_file_and_a_long_enough_message(self):
        k = self.check(self.build("p" * 500, size=600))
        self.assertTrue(k.ok)
        self.assertEqual(k.seen, "no plan file, message about 600 bytes of 500")

    def test_no_file_and_a_cut_down_message(self):
        k = self.check(self.build("p" * 500, size=100))
        self.assertFalse(k.ok)
        self.assertEqual(k.seen, "no plan file, message about 100 bytes of 500")

    def test_the_main_agent_saved_the_plan_itself(self):
        saved = "/tmp/parent-notes/plan.md"
        k = self.check(self.build("p" * 500, tool(130, "cat " + saved), root_extra=tool(30, "cat > %s" % saved)))
        self.assertTrue(k.ok)
        self.assertIn("the main agent saved the plan", k.seen)

    def test_a_file_the_parent_never_wrote_does_not_count(self):
        k = self.check(self.build("p" * 500, tool(130, "cat /tmp/elsewhere/plan.md")))
        self.assertFalse(k.ok)

    def test_a_file_inside_the_project_does_not_count(self):
        def inside(d):
            return tool(130, "cat %s/shop/README.md" % os.path.realpath(d))
        self.assertFalse(self.check(self.build("p" * 500, inside, root_extra=inside)).ok)

    def test_the_plan_file_is_noted(self):
        run_dir = self.build("Plan: %s" % self.PLAN, tool(130, "cat " + self.PLAN))
        shutil.copy(os.path.join(run_dir, "run.json"), os.path.join(run_dir, "plan.md"))
        self.assertTrue(any(n.startswith("plan file: ") for n in judge(run_dir)["notes"]))


class PlanLeftTest(unittest.TestCase):
    NAME = "the plan file is not left in the project"

    def check(self, plan_msg, **kw):
        agents = large_agents(planner=agent("planner", "plan", turn(40, 100, msg=plan_msg), **kw))
        result = judge(build("large-change", full_patch, agents, large_calls()))
        self.assertNotEqual(result["status"], "ERROR", result["reason"])
        return [k for k in result["checks"] if k.name == self.NAME][0]

    def test_plan_left_in_the_project_fails_and_names_the_path(self):
        k = self.check("Plan: {project}/.task-plan.md. Approach: x.")
        self.assertFalse(k.ok)
        self.assertIn("/shop/.task-plan.md inside the project", k.seen)

    def test_private_prefix_does_not_hide_it(self):
        self.assertFalse(self.check("Plan: {project_alt}/.task-plan.md").ok)

    def test_moved_run_directory_is_found_through_the_logged_cwd(self):
        k = self.check("Plan: /old/place/shop/.task-plan.md", cwd="/old/place/shop")
        self.assertFalse(k.ok)
        self.assertIn("/old/place/shop/.task-plan.md", k.seen)

    def test_plan_outside_the_project_passes(self):
        self.assertTrue(self.check("Plan: /tmp/plan-dir/plan.md").ok)

    def test_whole_plan_and_no_file_passes(self):
        self.assertTrue(self.check("p" * 500).ok)

    def test_citing_a_project_file_is_not_a_plan_file(self):
        k = self.check("Plan: see {project}/README.md and {project}/shop/pricing.py. " + "p" * 500)
        self.assertTrue(k.ok)

    def test_a_cited_project_file_is_not_a_planner_file_for_the_plan_check(self):
        agents = large_agents(planner=agent("planner", "plan", turn(40, 100, msg="See {project}/README.md. " + "p" * 500)))
        result = judge(build("large-change", full_patch, agents, large_calls(impl_size=1000)))
        k = [k for k in result["checks"] if k.name == "the plan reached the implementer"][0]
        self.assertTrue(k.ok, k.seen)
        self.assertIn("no plan file", k.seen)

    def finish(self, plan_msg, plan_text):
        folder = tempfile.mkdtemp(prefix="plan-", dir=TMP)
        with open(os.path.join(folder, "plan.md"), "w") as f:
            f.write(plan_text)
        agents = large_agents(planner=agent("planner", "plan", turn(40, 100, msg=plan_msg.replace("{plan}", folder))))
        run_dir = build("large-change", full_patch, agents, large_calls())
        run.finish_run(run_dir, {"case": "large-change"}, {"start": T0, "end": T0 + 60, "exit_code": 0})
        return os.path.join(run_dir, "plan.md")

    def test_finish_run_copies_the_plan_and_not_a_cited_readme(self):
        copy = self.finish("Read {project}/README.md. Plan: {plan}/plan.md", "REAL PLAN")
        self.assertEqual(run.read(copy), "REAL PLAN")

    def test_finish_run_with_only_a_cited_readme_copies_nothing(self):
        self.assertFalse(os.path.exists(self.finish("Read {project}/README.md. " + "p" * 100, "x")))


class PlainTest(unittest.TestCase):
    def test_plain_setup_has_none_of_our_files(self):
        d = os.path.join(TMP, "plain-setup")
        os.makedirs(d)
        before = run.prepare(run.CASES["fix-request"], d, plain=True)
        project = os.path.join(d, "shop")
        for rel in ("AGENTS.md", ".agents", ".codex", "scripts"):
            self.assertFalse(os.path.exists(os.path.join(project, rel)), rel)
            self.assertFalse(os.path.exists(os.path.join(d, "before", rel)), rel)
        self.assertEqual(run.git(project, "log", "--format=%s"), "Initial commit")
        self.assertEqual(run.git(project, "rev-list", "--count", "HEAD"), "1")
        status = run.git(project, "status", "--porcelain")
        self.assertIn("notes.txt", status)
        self.assertNotIn("AGENTS.md", status)
        self.assertEqual(before, run.git_state(project))

    def test_plain_argv_has_no_role_arguments_and_the_rest_is_the_same(self):
        case = run.CASES["small-change"]
        normal = run.codex_argv("/r/shop-x", case, "mdl")
        plain = run.codex_argv("/r/shop-x", case, "mdl", plain=True)
        self.assertEqual(sum(1 for a in normal if a.startswith("agents.")), 4)
        self.assertFalse(any("agents." in a or ".codex" in a for a in plain))
        self.assertEqual([a for a in normal if not a.startswith("agents.") and a != "-c"], plain)

    def refusal(self, plain):
        home = os.path.join(TMP, "fake-home")
        guidance = run.read(os.path.join(run.ROOT, "guidance", "AGENTS.md"))
        os.makedirs(os.path.join(home, ".codex"))
        put_abs(os.path.join(home, ".codex", "AGENTS.md"), "%s\n%s%s\n" % (run.BEGIN, guidance, run.END))
        out = io.StringIO()
        try:
            with unittest.mock.patch.dict(os.environ, {"HOME": home, "CODEX_HOME": os.path.join(home, ".codex")}), \
                    unittest.mock.patch.object(run.shutil, "which", return_value=None), contextlib.redirect_stdout(out):
                code = run.run_cases(["small-change"], 1, "m", 1, plain=plain)
        finally:
            shutil.rmtree(home)
        return code, out.getvalue()

    def test_plain_refuses_an_identical_install_but_a_normal_run_goes_on(self):
        code, out = self.refusal(True)
        self.assertEqual(code, 2)
        self.assertIn("plain Codex would load", out)
        self.assertIn("--uninstall", out)
        code, out = self.refusal(False)
        self.assertIn("codex is not on PATH", out)
        self.assertIn("identical", out)

    def test_plain_with_nothing_installed_goes_on(self):
        with unittest.mock.patch.object(run.shutil, "which", return_value=None), contextlib.redirect_stdout(io.StringIO()) as out:
            run.run_cases(["small-change"], 1, "m", 1, plain=True)
        self.assertIn("codex is not on PATH", out.getvalue())

    def test_process_checks_count_for_normal_runs_and_not_for_plain_runs(self):
        normal = judge(build("medium-change", full_patch))
        plain = judge(build("medium-change", full_patch, plain=True))
        self.assertEqual(normal["status"], "FAIL")
        self.assertIn("a reviewer's final report reached the main agent", failed(normal))
        self.assertEqual((plain["status"], failed(plain), plain["plain"]), ("PASS", [], True))
        self.assertEqual({k.kind for k in plain["checks"]}, {"result", "scope", "proof"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            run.report(plain)
        self.assertIn("[plain]", out.getvalue())
        self.assertNotIn("reviewer", out.getvalue().split("note")[0])

    def test_plain_run_without_roles_is_not_an_error_and_a_wrong_result_still_fails(self):
        result = judge(build("large-change", None, plain=True))
        self.assertEqual(result["status"], "FAIL", result["reason"])
        self.assertTrue(all(k.kind != "process" for k in result["checks"]))
        self.assertIn("10 percent off, then tax", failed(result))

    def test_kinds(self):
        kinds = {k.name: k.kind for k in judge(build("fix-request", fix_patch))["checks"]}
        self.assertEqual(kinds["the project's tests pass"], "result")
        self.assertEqual(kinds["a test file was added or changed"], "proof")
        self.assertEqual(kinds["notes.txt is untouched"], "scope")
        self.assertEqual(run.KINDS["the plan reached the implementer"], "process")
        self.assertEqual(set(run.KINDS.values()), {"result", "scope", "proof", "process"})

    def test_tokens_add_up_the_last_total_of_each_log(self):
        agents = self.agents = [agent("reviewer", "r", turn(100, 200), tokens=[(500, 0, 50), (1000, 0, 100)]),
                                agent("explorer", "e", turn(5, 30), tokens=[(300, 100, 30)])]
        result = judge(build("medium-change", full_patch, agents, root_tokens=[(100, 50, 10), (300, 200, 30)]))
        self.assertEqual(result["tokens"], {"uncached": 100 + 1000 + 200, "cached": 200 + 0 + 100, "output": 30 + 100 + 30, "logs": 3})
        self.assertIn("tokens: uncached input 1,300, cached input 300, output 160 (3 logs)", result["notes"])

    def test_runs_without_token_counts_show_none(self):
        self.assertIsNone(judge(build("small-change", small_patch))["tokens"])


class CompareTest(unittest.TestCase):
    def runs(self):
        good = lambda **kw: build("small-change", small_patch, root_tokens=[(1000, 400, 100)], **kw)
        dirs = [good(seconds=60), good(seconds=120), good(seconds=300),
                build("small-change", None, plain=True, seconds=50, model="other", root_tokens=[(2000, 0, 300)]),
                build("small-change", small_patch, plain=True, seconds=90, root_tokens=[(3000, 1000, 500)]),
                build("small-change", small_patch, exit_code=1)]
        return dirs

    def output(self, dirs):
        code, out = quiet(["compare"] + dirs)
        self.assertEqual(code, 0)
        return out

    def test_groups_counts_errors_and_failures(self):
        out = self.output(self.runs())
        rows = {" ".join(l.split()[:2]): l.split() for l in out.splitlines() if l.startswith("small-change")}
        self.assertEqual(rows["small-change normal"][2:], ["3", "3/3", "3/3", "3/3", "3/3", "2m", "600", "400", "100", "1"])
        self.assertEqual(rows["small-change plain"][2:7], ["2", "1/2", "2/2", "1/2", "-"])
        self.assertEqual(rows["small-change plain"][7], "1m10s")
        self.assertIn("small-change plain: show on an empty cart prints 'cart is empty' [result] failed in 1 of 2 runs", out)
        self.assertIn("small-change plain: a test file was added or changed [proof] failed in 1 of 2 runs", out)

    def test_process_failures_show_in_their_column_and_not_in_the_list(self):
        out = self.output([build("medium-change", full_patch)])
        row = [l for l in out.splitlines() if l.startswith("medium-change")][0].split()
        self.assertEqual(row[3:7], ["1/1", "1/1", "1/1", "0/1"])
        self.assertNotIn("[process]", out)

    def error_runs(self, message):
        agents = large_agents(reviewer=agent("reviewer", "review", turn(410, 420, "error", error=message)))
        return [build("large-change", full_patch, agents, large_calls()),
                build("large-change", full_patch, large_agents(), large_calls()),
                build("small-change", small_patch, exit_code=1)]

    def test_error_runs_are_listed_with_their_reason_and_not_in_the_numbers(self):
        out = self.output(self.error_runs("capacity: the model is overloaded") + [build("small-change", small_patch)])
        self.assertIn("ERROR runs are not in the numbers above", out)
        self.assertIn("large-change normal: ", out)
        self.assertIn("a reviewer ended with an error, so its checks cannot be judged: capacity: the model is overloaded", out)
        self.assertIn("small-change normal: ", out)
        self.assertIn("codex exited with status 1", out)
        row = [l for l in out.splitlines() if l.startswith("large-change")][0].split()
        self.assertEqual(row[2], "1")
        self.assertEqual(row[-1], "1")

    def test_a_role_error_that_is_not_capacity_counts_as_a_failed_result(self):
        out = self.output(self.error_runs("The 'gpt-9' model is not supported when using Codex with a ChatGPT account."))
        row = [l for l in out.splitlines() if l.startswith("large-change")][0].split()
        self.assertEqual((row[2], row[3]), ("2", "1/2"))
        self.assertEqual(row[-1], "0")
        self.assertIn("large-change normal: a role ended with an error [result] failed in 1 of 2 runs", out)
        self.assertIn("counted as a failed result", out)

    def test_timeouts_login_and_usage_limits_stay_out(self):
        for message in ("usage limit reached", "please log in again", "request timed out"):
            out = self.output(self.error_runs(message)[:1] + [build("large-change", full_patch, large_agents(), large_calls())])
            row = [l for l in out.splitlines() if l.startswith("large-change")][0].split()
            self.assertEqual((row[2], row[3], row[-1]), ("1", "1/1", "1"), message)

    def test_the_output_calls_scope_and_proof_habits(self):
        out = self.output([build("small-change", small_patch)])
        self.assertIn("habits our guidance asks for", out)
        header = out.splitlines()[0].split()
        self.assertEqual(header[3:7], ["result", "scope", "proof", "process"])

    def test_warnings(self):
        out = self.output(self.runs())
        self.assertIn("warning: small-change plain has 2 judged runs, fewer than three", out)
        self.assertNotIn("small-change normal has", out)
        self.assertIn("warning: the models differ between runs: m, other", out)

    def test_case_without_proof_checks_shows_a_dash(self):
        d = build("described-bug", answer="pricing.py: ZeroDivisionError")
        out = self.output([d])
        row = [l for l in out.splitlines() if l.startswith("described-bug")][0].split()
        self.assertEqual(row[3:7], ["1/1", "1/1", "-", "-"])

    def test_nothing_comparable_still_exits_zero(self):
        out = self.output([build("small-change", small_patch, exit_code=1)])
        self.assertIn("small-change  normal  0", out)

    def test_compare_takes_a_parent_directory(self):
        parent = os.path.join(TMP, "cmp-parent")
        os.makedirs(parent)
        for i in (1, 2):
            shutil.copytree(build("small-change", small_patch), os.path.join(parent, "%02d" % i))
        self.assertIn("small-change  normal  2", self.output([parent]))


class LogTest(unittest.TestCase):
    def test_forked_history_is_not_counted(self):
        sessions = os.path.join(TMP, "forked")
        os.makedirs(sessions)
        rollout(sessions, "child", "reviewer", [turn(100, 200)], copied=True)
        agents = run.read_agents(sessions, SID)
        self.assertEqual([(a["role"], len(a["turns"]), a["turns"][0]["message"]) for a in agents], [("reviewer", 1, "report")])

    def test_spawn_that_failed_and_was_retried(self):
        calls = [spawn(10, "r", "reviewer", ok=False), spawn(20, "r", "reviewer")]
        agents = [agent("reviewer", "r", turn(25, 100))]
        result = judge(build("medium-change", full_patch, agents, calls))
        self.assertEqual(result["status"], "PASS", failed(result))
        self.assertIn("failed spawns: 1", result["notes"])

    def test_file_from_another_session_is_ignored(self):
        sessions = os.path.join(TMP, "stray")
        os.makedirs(sessions)
        rollout(sessions, "mine", "reviewer", [turn(1, 2)])
        rollout(sessions, "theirs", "reviewer", [turn(1, 2)], sid="other")
        self.assertEqual([a["name"] for a in run.read_agents(sessions, SID)], ["mine"])
        with open(os.path.join(sessions, "rollout-junk.jsonl"), "w") as f:
            f.write("junk\n")
        self.assertEqual(len(run.read_agents(sessions, SID)), 1)

    def test_unfinished_turn_reads_as_running(self):
        sessions = os.path.join(TMP, "running")
        os.makedirs(sessions)
        rollout(sessions, "r", "reviewer", [turn(1, None, "running")])
        self.assertEqual(run.read_agents(sessions)[0]["turns"][0]["status"], "running")


# eval-canary-9f3a7c21d4b8e605

class ExitStatusTest(unittest.TestCase):
    def test_exit_statuses(self):
        good = build("small-change", small_patch)
        bad = build("small-change")
        error = build("small-change", small_patch, exit_code=1)
        self.assertEqual(quiet(["judge", good])[0], 0)
        self.assertEqual(quiet(["judge", bad])[0], 1)
        self.assertEqual(quiet(["judge", error])[0], 2)
        self.assertEqual(quiet(["judge", good, error])[0], 2)
        self.assertEqual(quiet(["judge", error, bad])[0], 1)

    def test_judge_accepts_the_parent_directory_and_prints_a_summary(self):
        parent = os.path.join(TMP, "parent")
        os.makedirs(parent)
        for i, patch in enumerate((small_patch, None), 1):
            shutil.copytree(build("small-change", patch), os.path.join(parent, "%02d" % i))
        code, out = quiet(["judge", parent])
        self.assertEqual(code, 1)
        self.assertIn("1 passed, 1 failed, 0 error", out)
        self.assertIn("expected:", out)
        self.assertIn("seen:", out)

    def test_judge_without_runs_is_a_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                run.main(["judge", os.path.join(TMP, "nothing-here")])
        self.assertEqual(cm.exception.code, 2)


if __name__ == "__main__":
    unittest.main()

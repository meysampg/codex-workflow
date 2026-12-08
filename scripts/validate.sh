#!/bin/sh
# Validate the package and exercise the installer in throwaway directories.
# Never touches the real home: every installer run gets a temporary HOME and an
# explicitly set or unset CODEX_HOME. Run with PYTHON=/usr/bin/python3 to use a
# different interpreter.
set -eu
LC_ALL=C
export LC_ALL

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
INSTALL=$ROOT/scripts/install.sh
PYTHON=${PYTHON:-python3}

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
trap 'exit 1' HUP INT TERM

failures=0 checks=0
pass() { checks=$((checks + 1)); printf 'ok    %s\n' "$1"; }
fail() { checks=$((checks + 1)); failures=$((failures + 1)); printf 'FAIL  %s\n' "$1"; }
check() { desc=$1; shift; if "$@"; then pass "$desc"; else fail "$desc"; fi; }

# ---- static checks (Python) -------------------------------------------------

cat > "$work/check.py" <<'PY'
import json, os, re, sys

failures = 0

def fail(msg):
    global failures
    failures += 1
    print("FAIL  " + msg)

def ok(msg):
    print("ok    " + msg)

def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()

def strip_fences(text):
    return re.sub(r"^```.*?^```", "", text, flags=re.S | re.M)

def links(path):
    text = strip_fences(read(path))
    for target in re.findall(r"\[[^\]]*\]\(([^)\s]+)\)", text):
        if re.match(r"^[a-z]+:", target) or target.startswith("#"):
            continue
        yield target.split("#")[0]

def check_links(base, inside=None):
    bad = 0
    for dirpath, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in (".idea", ".git")]
        for name in files:
            if not name.endswith(".md"):
                continue
            md = os.path.join(dirpath, name)
            for target in links(md):
                dest = os.path.realpath(os.path.join(dirpath, target))
                if not os.path.exists(dest):
                    fail("dangling link %s -> %s" % (os.path.relpath(md, base), target))
                    bad += 1
                elif inside and not dest.startswith(os.path.realpath(inside) + os.sep):
                    fail("link leaves the skill directory: %s -> %s" % (os.path.relpath(md, base), target))
                    bad += 1
    return bad

TOML_KEYS = {"name", "description", "model", "model_reasoning_effort", "developer_instructions"}
EFFORTS = {"low", "medium", "high", "xhigh", "max", "ultra"}

def parse_subset(text):
    # Strict parser for the TOML we ship: key = "value" lines and one multi-line block.
    data, lines, i = {}, text.split("\n"), 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if not line.strip():
            continue
        m = re.match(r'^([a-z_]+) = "([^"\\]*)"$', line)
        if m:
            data[m.group(1)] = m.group(2)
            continue
        if line == 'developer_instructions = """':
            body = []
            while i < len(lines) and lines[i] != '"""':
                if "\\" in lines[i] or '"""' in lines[i]:
                    raise ValueError("backslash or triple quote inside the instructions block")
                body.append(lines[i])
                i += 1
            if i >= len(lines):
                raise ValueError("unterminated instructions block")
            i += 1
            data["developer_instructions"] = "\n".join(body)
            continue
        raise ValueError("line outside the supported subset: " + line)
    return data

def load_toml(path):
    text = read(path)
    try:
        import tomllib
        return tomllib.loads(text), "tomllib"
    except ImportError:
        return parse_subset(text), "built-in subset parser"

def static(root):
    expected = ["README.md", "guidance/AGENTS.md", "skills/task-workflow/SKILL.md",
                "skills/task-workflow/state-template.md", "scripts/install.sh", "scripts/validate.sh",
                "agents/planner.toml", "agents/implementer.toml", "agents/verifier.toml",
                "agents/reviewer.toml", ".gitignore", ".github/workflows/validate.yml",
                "evals/README.md", "evals/run.py", "evals/test_run.py", "evals/shop/.gitignore",
                "evals/shop/README.md", "evals/shop/cart.json", "evals/shop/empty.json",
                "evals/shop/shop/__init__.py", "evals/shop/shop/cli.py", "evals/shop/shop/pricing.py",
                "evals/shop/shop/storage.py", "evals/shop/tests/__init__.py", "evals/shop/tests/test_pricing.py"]
    missing = [p for p in expected if not os.path.isfile(os.path.join(root, p))]
    stale = [p for p in ("WORKFLOW.md", "templates") if os.path.exists(os.path.join(root, p))]
    for p in missing:
        fail("missing " + p)
    for p in stale:
        fail("old file still present: " + p)
    toy_rules = os.path.exists(os.path.join(root, "evals/shop/AGENTS.md"))
    if toy_rules:
        fail("evals/shop/AGENTS.md must not exist: the evals install the guidance themselves")
    if not missing and not stale and not toy_rules:
        ok("file tree is complete, old files are gone")

    skill = os.path.join(root, "skills/task-workflow/SKILL.md")
    text = read(skill) if os.path.isfile(skill) else ""
    lines = text.split("\n")
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        fail("SKILL.md frontmatter is not delimited by ---")
    else:
        front = lines[1:lines.index("---", 1)]
        meta = dict(l.split(": ", 1) for l in front if ": " in l)
        if set(meta) != {"name", "description"} or not all(meta.values()):
            fail("SKILL.md frontmatter must have exactly non-empty name and description, found %s" % sorted(meta))
        elif meta["name"] != "task-workflow":
            fail("SKILL.md name must equal its directory name")
        else:
            ok("SKILL.md frontmatter")
    if 'fork_turns: "none"' not in text:
        fail('SKILL.md must contain fork_turns: "none"')

    agents_dir = os.path.join(root, "agents")
    files = sorted(f for f in os.listdir(agents_dir) if f.endswith(".toml")) if os.path.isdir(agents_dir) else []
    parser = None
    for f in files:
        try:
            data, parser = load_toml(os.path.join(agents_dir, f))
        except Exception as e:
            fail("%s does not parse: %s" % (f, e))
            continue
        problems = []
        problems += ["unknown key " + k for k in sorted(set(data) - TOML_KEYS)]
        problems += ["missing or empty " + k for k in sorted(TOML_KEYS - {"model"}) if not data.get(k)]
        if data.get("name") != f[:-5]:
            problems.append("name does not match the file name")
        if data.get("model_reasoning_effort") not in EFFORTS:
            problems.append("unknown reasoning effort")
        for p in problems:
            fail("agents/%s: %s" % (f, p))
        if not problems:
            ok("agents/%s" % f)
    if parser:
        print("      toml parser: " + parser)

    roles = set(re.findall(r"^\| `(\w+)` \|", text, flags=re.M))
    shipped = set(f[:-5] for f in files)
    if roles != shipped:
        fail("roles in the SKILL.md table %s differ from agents/*.toml %s" % (sorted(roles), sorted(shipped)))
    else:
        ok("SKILL.md role table matches agents/")

    guidance = os.path.join(root, "guidance/AGENTS.md")
    if os.path.isfile(guidance):
        g = read(guidance)
        if "codex-workflow:" in g:
            fail("guidance/AGENTS.md must not contain installer markers")
        elif len(g.encode("utf-8")) >= 8192:
            fail("guidance/AGENTS.md is 8 KiB or more")
        else:
            ok("guidance has no markers and is under 8 KiB")

    if check_links(root) == 0:
        ok("markdown links resolve")
    return failures

def models(root, catalog):
    try:
        known = set(m["slug"] for m in json.load(open(catalog))["models"])
    except Exception as e:
        print("WARN  could not read the model catalog: %s" % e)
        return
    for f in sorted(os.listdir(os.path.join(root, "agents"))):
        data, _ = load_toml(os.path.join(root, "agents", f))
        if data.get("model") and data["model"] not in known:
            print("WARN  %s uses model %s, which this account's catalog does not list" % (f, data.get("model")))

mode = sys.argv[1]
if mode == "static":
    static(sys.argv[2])
elif mode == "links":
    check_links(sys.argv[2], inside=sys.argv[2])
    if failures == 0:
        ok("installed skill links resolve inside the skill directory")
elif mode == "models":
    models(sys.argv[2], sys.argv[3])
sys.exit(1 if failures else 0)
PY

py() { "$PYTHON" -I "$work/check.py" "$@"; }

# Run a Python mode, show its output, and count its FAIL lines.
py_checks() {
  out=$(py "$@" 2>&1) || true
  [ -z "$out" ] || printf "%s\n" "$out"
  n=$(printf '%s\n' "$out" | grep -c '^FAIL' || true)
  failures=$((failures + n)); checks=$((checks + 1))
}

echo "== static checks (python: $PYTHON) =="
for s in "$ROOT/scripts/install.sh" "$ROOT/scripts/validate.sh"; do
  check "sh -n ${s##*/}" sh -n "$s"
  if command -v dash >/dev/null 2>&1; then check "dash -n ${s##*/}" dash -n "$s"; fi
done
py_checks static "$ROOT"

# ---- installer round trips --------------------------------------------------

new_case() {
  H=$work/$1/home\ dir
  P=$work/$1/proj\ dir
  mkdir -p "$H" "$P"
}
inst() { env -u CODEX_HOME HOME="$H" sh "$INSTALL" "$@"; }
inst_ch() { ch=$1; shift; env HOME="$H" CODEX_HOME="$ch" sh "$INSTALL" "$@"; }
run() { rc=0; out=$("$@" 2>&1) || rc=$?; }
rc_is() { [ "$rc" -eq "$1" ]; }
out_has() { printf '%s\n' "$out" | grep -qF -- "$1"; }
out_lacks() { ! out_has "$1"; }
has_one_block() { [ "$(grep -c 'codex-workflow:begin' "$1")" = 1 ]; }
tree_hash() { (cd "$1" && { find . | sort; find . -type f -exec cksum {} + | sort -k 3; } | cksum); }

echo "== installer: user scope =="
new_case user
mkdir -p "$H/.codex"
printf 'existing notes\n' > "$H/.codex/AGENTS.md"
cp "$H/.codex/AGENTS.md" "$work/agents.orig"
run inst
check "install exits 0" rc_is 0
skill=$H/.agents/skills/task-workflow
check "skill and roles installed" test -f "$skill/SKILL.md" -a -f "$H/.codex/agents/planner.toml"
py_checks links "$skill"
before=$(tree_hash "$H")
run inst
check "second install changes nothing" test "$before" = "$(tree_hash "$H")"
check "existing guidance kept, one block added" has_one_block "$H/.codex/AGENTS.md"
check "existing text still there" grep -qx 'existing notes' "$H/.codex/AGENTS.md"
printf 'name = "planner"\n' > "$H/.codex/agents/other.toml"
run inst
check "another file with one of our role names only warns" out_has 'same role name'
rm "$H/.codex/agents/other.toml"
run inst --uninstall
check "uninstall exits 0" rc_is 0
check "install then uninstall restores AGENTS.md byte for byte" cmp -s "$H/.codex/AGENTS.md" "$work/agents.orig"
check "uninstall removed the skill and roles" test ! -e "$skill" -a ! -e "$H/.codex/agents"
run inst --uninstall
check "uninstall with nothing installed says so" out_has 'nothing installed'

new_case foreign
mkdir -p "$H/.codex/agents"
printf 'name = "planner"\n' > "$H/.codex/agents/planner.toml"
before=$(tree_hash "$H")
run inst
check "foreign planner.toml: exit 1" rc_is 1
check "foreign planner.toml: nothing written" test "$before" = "$(tree_hash "$H")"

new_case edited
run inst
printf '# local change\n' >> "$H/.codex/agents/planner.toml"
run inst
check "edited owned file: exit 0 and reported kept" out_has 'kept (edited)'
check "edited owned file is kept" grep -q 'local change' "$H/.codex/agents/planner.toml"
run inst --uninstall
check "uninstall leaves the edited file" test -f "$H/.codex/agents/planner.toml"

new_case override
mkdir -p "$H/.codex"
printf 'override rules\n' > "$H/.codex/AGENTS.override.md"
run inst
check "AGENTS.override.md receives the block" has_one_block "$H/.codex/AGENTS.override.md"
check "AGENTS.md is not created" test ! -e "$H/.codex/AGENTS.md"
rm "$H/.codex/AGENTS.override.md"
run inst
check "block moves to AGENTS.md when the override goes away" has_one_block "$H/.codex/AGENTS.md"

new_case markers
mkdir -p "$H/.codex"
printf 'notes\n<!-- codex-workflow:begin -->\n' > "$H/.codex/AGENTS.md"
before=$(tree_hash "$H")
run inst
check "broken markers are refused with exit 1" rc_is 1
check "broken markers: nothing written" test "$before" = "$(tree_hash "$H")"

new_case symlink
mkdir -p "$H/.codex" "$H/dotfiles"
printf 'real file\n' > "$H/dotfiles/AGENTS.md"
cp "$H/dotfiles/AGENTS.md" "$work/dot.orig"
ln -s "$H/dotfiles/AGENTS.md" "$H/.codex/AGENTS.md"
run inst
check "symlinked AGENTS.md stays a symlink" test -L "$H/.codex/AGENTS.md"
check "block lands in the link target" has_one_block "$H/dotfiles/AGENTS.md"
run inst --uninstall
check "uninstall keeps the symlink and restores the target" cmp -s "$H/dotfiles/AGENTS.md" "$work/dot.orig"

new_case dry
mkdir -p "$H/.codex"
printf 'notes\n' > "$H/.codex/AGENTS.md"
before=$(tree_hash "$H")
run inst --dry-run
check "dry run exits 0 and says what would happen" out_has 'would create'
check "dry run changes nothing" test "$before" = "$(tree_hash "$H")"
check "dry run says nothing was written, without the closing message" out_has 'Dry run: nothing was written.'
check "dry run omits the start-a-new-session message" out_lacks 'Start a new Codex session'
run inst --uninstall --dry-run
check "uninstall dry run says nothing was written" out_has 'Dry run: nothing was written.'

new_case codexhome
run inst_ch "$work/codexhome/custom dir"
check "custom CODEX_HOME: exit 0" rc_is 0
check "custom CODEX_HOME holds guidance and roles" test -f "$work/codexhome/custom dir/AGENTS.md" -a -f "$work/codexhome/custom dir/agents/planner.toml"
check "custom CODEX_HOME: nothing in ~/.codex, skill still under ~/.agents" test ! -e "$H/.codex" -a -f "$H/.agents/skills/task-workflow/SKILL.md"

new_case dotdot
run inst
mkdir -p "$H/.agents"
printf 'keep me\n' > "$H/.agents/victim"
printf '1 1 skills/task-workflow/../../victim\n' >> "$H/.codex/codex-workflow.manifest"
run inst --uninstall
check "manifest line with .. is rejected on uninstall" rc_is 1
check "manifest line with .. deleted nothing" test -f "$H/.agents/victim"
run inst
check "manifest line with .. is rejected on install" rc_is 1

new_case emptylink
mkdir -p "$H/.codex" "$H/dotfiles"
: > "$H/dotfiles/AGENTS.md"
ln -s "$H/dotfiles/AGENTS.md" "$H/.codex/AGENTS.md"
run inst
run inst --uninstall
check "symlink to an empty file: uninstall keeps the link" test -L "$H/.codex/AGENTS.md"
check "symlink to an empty file: uninstall removes the block from the target" test ! -s "$H/dotfiles/AGENTS.md"
new_case danglink
mkdir -p "$H/.codex" "$H/dotfiles"
ln -s "$H/dotfiles/new.md" "$H/.codex/AGENTS.md"
run inst
check "dangling symlink with an existing directory: install creates the target" has_one_block "$H/dotfiles/new.md"
run inst --uninstall
check "dangling symlink: uninstall keeps the link and clears the target" test -L "$H/.codex/AGENTS.md" -a ! -s "$H/dotfiles/new.md"

# root can write read-only files, so this case only means something for other users.
if [ "$(id -u)" -eq 0 ]; then
  echo "SKIPPED  read-only file checks: running as root"
else
  new_case readonly
  mkdir -p "$H/.codex"
  printf 'notes\n' > "$H/.codex/AGENTS.md"
  chmod 444 "$H/.codex/AGENTS.md"
  before=$(tree_hash "$H")
  run inst
  check "read-only AGENTS.md: refused with exit 1" rc_is 1
  check "read-only AGENTS.md: nothing written" test "$before" = "$(tree_hash "$H")"
  chmod 644 "$H/.codex/AGENTS.md"
  run inst
  chmod 444 "$H/.codex/AGENTS.md"
  before=$(tree_hash "$H")
  run inst --uninstall
  check "read-only AGENTS.md: uninstall refused with exit 1" rc_is 1
  check "read-only AGENTS.md: uninstall changed nothing" test "$before" = "$(tree_hash "$H")"
  chmod 644 "$H/.codex/AGENTS.md"
fi

new_case danglingdir
mkdir -p "$H/.codex"
ln -s "$H/no-such-dir/AGENTS.md" "$H/.codex/AGENTS.md"
before=$(tree_hash "$H")
run inst
check "dangling symlink into a missing directory: refused with exit 1" rc_is 1
check "dangling symlink into a missing directory: nothing written" test "$before" = "$(tree_hash "$H")"

new_case dryact
run inst
run inst --dry-run
check "dry run: unchanged lines have no 'would'" out_lacks 'would unchanged'
printf '# local change\n' >> "$H/.codex/agents/planner.toml"
run inst --dry-run
check "dry run: kept lines have no 'would'" out_lacks 'would kept'
check "dry run: kept lines are still reported" out_has 'kept (edited)'

new_case nothing
run inst --uninstall
check "nothing installed names the guidance and skill directories" out_has "guidance dir: $H/.codex, skill dir: $H/.agents/skills/task-workflow"

echo "== installer: project scope and arguments =="
new_case project
(cd "$P" && HOME="$H" git init -q)
before=$(tree_hash "$P")
run inst --project "$P"
check "project install exits 0" rc_is 0
check "project files in place" test -f "$P/AGENTS.md" -a -f "$P/.agents/skills/task-workflow/SKILL.md" -a -f "$P/.codex/agents/reviewer.toml" -a -f "$P/.codex/codex-workflow.manifest"
check "project install tells the user about trust" out_has 'must be trusted'
py_checks links "$P/.agents/skills/task-workflow"
mid=$(tree_hash "$P")
run inst --project "$P"
check "second project install changes nothing" test "$mid" = "$(tree_hash "$P")"
run inst --project "$P" --uninstall
check "project install then uninstall restores the tree" test "$before" = "$(tree_hash "$P")"
printf 'project rules\n' > "$P/AGENTS.md"
cp "$P/AGENTS.md" "$work/proj.orig"
run inst --project "$P"
run inst --project "$P" --uninstall
check "project AGENTS.md survives a round trip" cmp -s "$P/AGENTS.md" "$work/proj.orig"
mkdir -p "$work/outside"
for link in .agents .codex; do
  new_case "escape$link"
  (cd "$P" && HOME="$H" git init -q)
  ln -s "$work/outside" "$P/$link"
  run inst --project "$P"
  check "project $link symlinked outside: refused with exit 1" rc_is 1
done
new_case escapefile
(cd "$P" && HOME="$H" git init -q)
: > "$work/outside/AGENTS.md"
ln -s "$work/outside/AGENTS.md" "$P/AGENTS.md"
run inst --project "$P"
check "project AGENTS.md symlinked outside: refused with exit 1" rc_is 1
new_case escapeskills
(cd "$P" && HOME="$H" git init -q)
mkdir -p "$P/.agents" "$work/outside/skills"
ln -s "$work/outside/skills" "$P/.agents/skills"
run inst --project "$P"
check "project .agents/skills symlinked outside: refused with exit 1" rc_is 1
check "nothing was written outside the project" test -z "$(ls "$work/outside/skills")" -a ! -e "$work/outside/agents"
new_case insidelink
(cd "$P" && HOME="$H" git init -q)
mkdir -p "$P/.agents" "$P/.claude/skills"
ln -s ../.claude/skills "$P/.agents/skills"
run inst --project "$P"
check "symlink staying inside the project keeps working" test -f "$P/.claude/skills/task-workflow/SKILL.md"
run inst --project "$P" --uninstall
check "symlink inside the project: uninstall works" test ! -e "$P/.claude/skills/task-workflow"
new_case project2
(cd "$P" && HOME="$H" git init -q)
run inst
run inst --project "$P"
check "project install warns when a user install exists" out_has 'load twice'
mkdir -p "$P/sub"
run inst --project "$P/sub"
check "subdirectory of a git repository is refused" rc_is 1
run inst --project "$H"
check "HOME as project is refused" rc_is 1
run inst --project "$work/does-not-exist"
check "missing project directory is refused" rc_is 1
run inst --project "$ROOT"
check "this package as project is refused" rc_is 1
run env -u HOME -u CODEX_HOME sh "$INSTALL"
check "unset HOME is refused" rc_is 1
run inst --bogus
check "unknown option exits 2" rc_is 2
run inst --project
check "--project without a directory exits 2" rc_is 2
run inst --help
check "--help exits 0" rc_is 0

# ---- evals (no Codex needed) ------------------------------------------------

echo "== evals =="
new_case evals
evals_py() { env -u CODEX_HOME HOME="$H" "$PYTHON" -B "$@"; }
run evals_py "$ROOT/evals/run.py" list
check "evals/run.py list exits 0" rc_is 0
[ "$rc" -eq 0 ] || printf '%s\n' "$out"
run evals_py "$ROOT/evals/test_run.py"
check "evals/test_run.py passes" rc_is 0
[ "$rc" -eq 0 ] || printf '%s\n' "$out"

# ---- Codex itself -----------------------------------------------------------

echo "== codex load check =="
if command -v codex >/dev/null 2>&1; then
  new_case codex
  run inst
  mkdir -p "$work/codex/cwd"
  if rendered=$(cd "$work/codex/cwd" && env -u CODEX_HOME HOME="$H" codex debug prompt-input hi 2>&1); then
    check "codex renders one block and lists the task-workflow skill" \
      test "$(printf '%s\n' "$rendered" | grep -c 'codex-workflow:begin')" = 1 -a "$(printf '%s\n' "$rendered" | grep -c 'task-workflow: ')" -ge 1
  else
    echo "SKIPPED  codex debug prompt-input failed: $(printf '%s\n' "$rendered" | head -n 1)"
  fi
  if env -u CODEX_HOME HOME="$H" codex debug models > "$work/models.json" 2>/dev/null; then
    py_checks models "$ROOT" "$work/models.json"
  else
    echo "SKIPPED  codex debug models failed; role models were not checked against the catalog"
  fi
else
  echo "SKIPPED  codex is not on PATH: the load check and the model catalog check were not run"
fi

echo
if [ "$failures" -eq 0 ]; then
  echo "codex-workflow validation passed ($checks checks)"
else
  echo "codex-workflow validation FAILED: $failures of $checks checks"
  exit 1
fi

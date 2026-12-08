#!/bin/sh
# Install or remove the codex-workflow guidance, skill and role files.
# Files we install are tracked in a manifest so that only they are ever updated
# or removed. Everything is checked before the first write.
set -eu
LC_ALL=C
export LC_ALL

BEGIN='<!-- codex-workflow:begin -->'
END='<!-- codex-workflow:end -->'
SRC=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)

usage() {
  cat <<'EOF'
Usage: install.sh [--project DIR] [--uninstall] [--dry-run] [--help]

Installs the codex-workflow guidance, skill and role files for the current
user (default) or into the project at DIR. --dry-run prints what would happen.
EOF
}

die() { printf 'install.sh: %s\n' "$*" >&2; exit 1; }
warn() { printf 'warning: %s\n' "$*" >&2; }
# "unchanged" and "kept" lines describe the present, so they never get "would".
say() {
  case $1 in
    unchanged*|kept*) printf '%s\n' "$*" ;;
    *) printf '%s%s\n' "$prefix" "$*" ;;
  esac
}
usage_error() { usage >&2; exit 2; }

# ---- arguments and paths ---------------------------------------------------

scope=user project='' uninstall=0 dry=0 prefix=''
while [ $# -gt 0 ]; do
  case $1 in
    --project) [ $# -ge 2 ] || usage_error; project=$2; scope=project; shift 2 ;;
    --uninstall) uninstall=1; shift ;;
    --dry-run) dry=1; prefix='would '; shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage_error ;;
  esac
done

[ -n "${HOME:-}" ] || die "HOME is not set"
codex_home=${CODEX_HOME:-$HOME/.codex}
case $codex_home in /*) ;; *) codex_home=$PWD/$codex_home ;; esac
user_manifest=$codex_home/codex-workflow.manifest

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
trap 'exit 1' HUP INT TERM

setup_paths() {
  if [ "$scope" = user ]; then
    guide_dir=$codex_home
    skill_dir=$HOME/.agents/skills/task-workflow
    agents_dir=$codex_home/agents
    manifest=$user_manifest
    return
  fi
  [ -d "$project" ] || die "project directory does not exist: $project"
  dir=$(cd "$project" && pwd -P)
  home_p=$(cd "$HOME" 2>/dev/null && pwd -P || printf '%s' "$HOME")
  [ "$dir" != "$home_p" ] || die "refusing to install into HOME as a project; use the user install"
  [ "$dir" != "$SRC" ] || die "refusing to install into this package itself"
  if command -v git >/dev/null 2>&1; then
    top=$(git -C "$dir" rev-parse --show-toplevel 2>/dev/null || true)
    if [ -n "$top" ]; then
      top=$(cd "$top" && pwd -P)
      [ "$top" = "$dir" ] || die "$dir is inside a git repository; run again with --project $top"
    fi
  fi
  guide_dir=$dir
  skill_dir=$dir/.agents/skills/task-workflow
  agents_dir=$dir/.codex/agents
  manifest=$dir/.codex/codex-workflow.manifest
}

# Where a path relative to this package lands in the target.
dest_of() {
  case $1 in
    skills/task-workflow/*) printf '%s\n' "$skill_dir/${1#skills/task-workflow/}" ;;
    agents/*) printf '%s\n' "$agents_dir/${1#agents/}" ;;
  esac
}

list_shipped() {
  for f in "$SRC"/skills/task-workflow/* "$SRC"/agents/*.toml; do
    if [ -f "$f" ]; then printf '%s\n' "${f#"$SRC"/}"; fi
  done
}

sum_of() { cksum < "$1"; }

# ---- manifest ---------------------------------------------------------------
# One line per file: <cksum> <bytes> <path relative to this package>.

# A project manifest may come from a repository, so only paths we could have
# written are accepted. Otherwise uninstall could delete arbitrary files.
valid_rel() {
  case $1 in
    *..*|*//*) return 1 ;;
    skills/task-workflow/*) name=${1#skills/task-workflow/} ;;
    agents/*.toml) name=${1#agents/} ;;
    *) return 1 ;;
  esac
  case $name in ''|.|*/*) return 1 ;; esac
}

check_manifest() {
  [ -f "$manifest" ] || return 0
  n=0
  while read -r ck sz rel extra; do
    n=$((n + 1))
    case $ck$sz in ''|*[!0-9]*) die "bad manifest line $n in $manifest" ;; esac
    if [ -n "$extra" ] || ! valid_rel "$rel"; then
      die "refusing manifest line $n in $manifest: unexpected path"
    fi
  done < "$manifest"
}

manifest_sum() {
  if [ -f "$manifest" ]; then awk -v r="$1" '$3 == r { print $1, $2 }' "$manifest"; fi
}

# ---- guidance block ---------------------------------------------------------

# Prints the problem and fails unless the file has no markers or one ordered pair.
check_markers() {
  [ -f "$1" ] || return 0
  awk -v b="$BEGIN" -v e="$END" '
    { k = $0; sub(/\r$/, "", k) }
    k == b { nb++; bl = NR; lb = lb " " NR }
    k == e { ne++; el = NR; le = le " " NR }
    END {
      if (nb + ne == 0 || (nb == 1 && ne == 1 && bl < el)) exit 0
      print "unbalanced codex-workflow markers (begin at line" lb ", end at line" le ")"
      exit 1
    }' "$1"
}

has_block() {
  [ -f "$1" ] && awk -v b="$BEGIN" '{ k = $0; sub(/\r$/, "", k) } k == b { f = 1 } END { exit !f }' "$1"
}

# Copy $1 to $2 without our block and without the blank line before it.
strip_block() {
  awk -v b="$BEGIN" -v e="$END" '
    { key = $0; sub(/\r$/, "", key) }
    !inblk && key == b { inblk = 1; if (held && prev !~ /^\r?$/) print prev; held = 0; next }
    inblk { if (key == e) inblk = 0; next }
    { if (held) print prev; prev = $0; held = 1 }
    END { if (held) print prev }' "$1" > "$2"
}

# Write the contents of $1 (which may not exist) with our block inserted or
# replaced to $2.
add_block() {
  if has_block "$1"; then
    awk -v b="$BEGIN" -v e="$END" -v blk="$tmp/block" '
      { key = $0; sub(/\r$/, "", key) }
      !inblk && key == b { inblk = 1; while ((getline line < blk) > 0) print line; close(blk); next }
      inblk { if (key == e) inblk = 0; next }
      { print }' "$1" > "$2"
    return
  fi
  if [ -s "$1" ]; then
    cat "$1" > "$2"
    [ -z "$(tail -c 1 "$1")" ] || printf '\n' >> "$2"
    printf '\n' >> "$2"
  else
    : > "$2"
  fi
  cat "$tmp/block" >> "$2"
}

# Write file $1 over $2, restoring $2 if the write fails. Writing through cat
# keeps symlinks and file modes intact.
write_over() {
  mkdir -p "$(dirname "$2")"
  if [ -e "$2" ]; then
    cp "$2" "$tmp/backup"
    cat "$1" > "$2" || { cat "$tmp/backup" > "$2"; die "could not write $2"; }
  else
    cat "$1" > "$2" || { rm -f "$2"; die "could not write $2"; }
  fi
}

# ---- path checks ------------------------------------------------------------

# Follow symlinks on the last component only; the result may not exist.
follow_links() {
  t=$1 n=0
  while [ -L "$t" ] && [ "$n" -lt 20 ]; do
    l=$(readlink "$t")
    case $l in /*) t=$l ;; *) t=$(dirname "$t")/$l ;; esac
    n=$((n + 1))
  done
  printf '%s\n' "$t"
}

# Can we create or overwrite $1? A symlink is followed, and its target
# directory must already exist because only plain paths get mkdir -p.
can_write() {
  t=$(follow_links "$1")
  if [ -e "$t" ]; then [ -w "$t" ]; return; fi
  p=$(dirname "$t")
  if [ ! -L "$1" ]; then
    while [ ! -e "$p" ]; do p=$(dirname "$p"); done
  fi
  [ -d "$p" ] && [ -w "$p" ] && [ -x "$p" ]
}

# Physical path of $1 with every symlink resolved; $1 need not exist.
real_path() {
  t=$(follow_links "$1") tail=
  while [ ! -e "$t" ]; do tail=/$(basename "$t")$tail; t=$(dirname "$t"); done
  if [ -d "$t" ]; then printf '%s%s\n' "$(cd "$t" && pwd -P)" "$tail"
  else printf '%s/%s%s\n' "$(cd "$(dirname "$t")" && pwd -P)" "$(basename "$t")" "$tail"; fi
}

# Project installs must stay inside the project, even through symlinks.
plan_inside_project() {
  [ "$scope" = project ] || return 0
  for f in "$dir/.agents" "$dir/.agents/skills" "$skill_dir" "$dir/.codex" "$agents_dir" \
           "$dir/AGENTS.md" "$dir/AGENTS.override.md" "$manifest"; do
    case $(real_path "$f") in
      "$dir"|"$dir"/*) ;;
      *) conflict "$f resolves outside the project: $(real_path "$f")" ;;
    esac
  done
}

# Everything an install would write or delete must be writable.
plan_writable() {
  while IFS='|' read -r act rel; do
    d=$(dest_of "$rel")
    case $act in
      create|update) can_write "$d" || conflict "cannot write $d" ;;
      delete) [ -w "$(dirname "$d")" ] || conflict "cannot delete $d" ;;
    esac
  done < "$tmp/plan"
  can_write "$target" || conflict "cannot write $target"
  if has_block "$other"; then can_write "$other" || conflict "cannot write $other"; fi
  can_write "$manifest" || conflict "cannot write $manifest"
}

# ---- planning ---------------------------------------------------------------

conflict() { printf '%s\n' "$*" >> "$tmp/conflicts"; }

plan_files() {
  list_shipped > "$tmp/shipped"
  : > "$tmp/plan"; : > "$tmp/newman"
  for d in "$skill_dir" "$agents_dir"; do
    if [ -L "$d" ]; then conflict "$d is a symlink"; fi
  done
  while read -r rel; do
    d=$(dest_of "$rel"); s=$SRC/$rel
    rec=$(manifest_sum "$rel")
    if [ -L "$d" ]; then conflict "$d is a symlink"
    elif [ ! -e "$d" ]; then act=create
    elif [ ! -f "$d" ]; then conflict "$d is not a regular file"
    elif cmp -s "$s" "$d"; then act=unchanged
    elif [ -z "$rec" ]; then conflict "$d exists and was not installed by codex-workflow"
    elif [ "$(sum_of "$d")" = "$rec" ]; then act=update
    else act="kept (edited)"
    fi
    case ${act:-} in
      '') continue ;;
      "kept (edited)") printf '%s %s\n' "$rec" "$rel" >> "$tmp/newman" ;;
      *) printf '%s %s\n' "$(sum_of "$s")" "$rel" >> "$tmp/newman" ;;
    esac
    printf '%s|%s\n' "$act" "$rel" >> "$tmp/plan"
    act=
  done < "$tmp/shipped"
  plan_obsolete
}

# Files from an older version that we no longer ship.
plan_obsolete() {
  [ -f "$manifest" ] || return 0
  while read -r ck sz rel; do
    grep -qxF "$rel" "$tmp/shipped" && continue
    d=$(dest_of "$rel")
    if [ ! -e "$d" ] && [ ! -L "$d" ]; then continue
    elif [ ! -L "$d" ] && [ "$(sum_of "$d")" = "$ck $sz" ]; then printf 'delete|%s\n' "$rel" >> "$tmp/plan"
    else
      printf 'kept (edited)|%s\n' "$rel" >> "$tmp/plan"
      printf '%s %s %s\n' "$ck" "$sz" "$rel" >> "$tmp/newman"
    fi
  done < "$manifest"
}

plan_guidance() {
  g1=$guide_dir/AGENTS.md
  g2=$guide_dir/AGENTS.override.md
  for f in "$g1" "$g2"; do
    if ! msg=$(check_markers "$f"); then conflict "$f: $msg"; fi
  done
  # Codex reads AGENTS.override.md instead of AGENTS.md when it is non-empty.
  if [ -s "$g2" ]; then target=$g2 other=$g1; else target=$g1 other=$g2; fi
  { printf '%s\n' "$BEGIN"; cat "$SRC/guidance/AGENTS.md"; printf '%s\n' "$END"; } > "$tmp/block"
}

report_conflicts() {
  [ -s "$tmp/conflicts" ] || return 0
  printf 'install.sh: nothing was changed. Resolve these first:\n' >&2
  sed 's/^/  /' "$tmp/conflicts" >&2
  exit 1
}

# ---- install ----------------------------------------------------------------

do_install() {
  check_manifest
  plan_files
  plan_guidance
  plan_writable
  plan_inside_project
  report_conflicts

  add_block "$target" "$tmp/new.target"
  warnings

  while IFS='|' read -r act rel; do
    d=$(dest_of "$rel")
    say "$act $d"
    [ "$dry" -eq 0 ] || continue
    case $act in
      create|update) write_over "$SRC/$rel" "$d" ;;
      delete) rm -f "$d" ;;
    esac
  done < "$tmp/plan"

  if [ ! -e "$target" ]; then act=create
  elif cmp -s "$tmp/new.target" "$target"; then act=unchanged
  else act=update; fi
  say "$act guidance $target"
  if [ "$dry" -eq 0 ] && [ "$act" != unchanged ]; then write_over "$tmp/new.target" "$target"; fi
  if has_block "$other"; then
    say "remove block from $other (Codex reads $target)"
    if [ "$dry" -eq 0 ]; then strip_block "$other" "$tmp/new.other"; finish_guidance "$other" "$tmp/new.other"; fi
  fi

  if [ "$dry" -eq 0 ]; then
    sort "$tmp/newman" > "$tmp/manifest"
    write_over "$tmp/manifest" "$manifest"
  fi
  if grep -q '^kept (edited)|' "$tmp/plan"; then
    echo "Edited files were kept. To get the new version, move them away and rerun."
  fi
  closing_message
}

# Write the stripped guidance file back. When nothing is left, delete a regular
# file but empty a symlink's target, so the link survives.
finish_guidance() {
  if [ -s "$2" ] || [ -L "$1" ]; then write_over "$2" "$1"; else rm -f "$1"; fi
}

warnings() {
  if [ "$scope" = project ] && [ -f "$user_manifest" ]; then
    warn "a user-scope install exists; the guidance will load twice in this project"
  fi
  if [ "$scope" = project ] && [ -f "$dir/CLAUDE.md" ] && [ ! -f "$dir/AGENTS.md" ] && [ ! -s "$dir/AGENTS.override.md" ]; then
    warn "the project has CLAUDE.md but no AGENTS.md; a new AGENTS.md takes precedence over a CLAUDE.md fallback"
  fi
  for f in "$agents_dir"/*.toml; do
    [ -f "$f" ] || continue
    grep -qxF "agents/${f##*/}" "$tmp/shipped" && continue
    if grep -Eq '^[[:space:]]*name[[:space:]]*=[[:space:]]*"(planner|implementer|verifier|reviewer)"' "$f"; then
      warn "$f declares the same role name as one of ours"
    fi
  done
  size=$(wc -c < "$tmp/new.target" | tr -d ' ')
  if [ "$size" -gt 32768 ]; then warn "$target will be $size bytes; Codex reads at most 32768 by default"; fi
  command -v codex >/dev/null 2>&1 || warn "codex is not on PATH"
}

closing_message() {
  echo
  if [ "$dry" -eq 1 ]; then echo "Dry run: nothing was written."; return 0; fi
  echo "Start a new Codex session to pick this up. Check it with:"
  echo "  codex debug prompt-input hi | grep -c 'codex-workflow:begin'"
  if [ "$scope" = project ]; then
    echo "The project must be trusted in Codex, or the roles in .codex/agents are silently ignored."
  fi
}

# ---- uninstall --------------------------------------------------------------

# Everything an uninstall would delete or rewrite must be writable.
uninstall_writable() {
  if [ -f "$manifest" ]; then
    while read -r ck sz rel; do
      d=$(dest_of "$rel")
      if [ -f "$d" ] && [ ! -L "$d" ] && [ "$(sum_of "$d")" = "$ck $sz" ] && [ ! -w "$(dirname "$d")" ]; then
        conflict "cannot delete $d"
      fi
    done < "$manifest"
    [ -w "$(dirname "$manifest")" ] || conflict "cannot delete $manifest"
  fi
  for f in "$g1" "$g2"; do
    if has_block "$f"; then can_write "$f" || conflict "cannot write $f"; fi
  done
}

do_uninstall() {
  check_manifest
  plan_guidance
  uninstall_writable
  plan_inside_project
  report_conflicts
  found=0

  if [ -f "$manifest" ]; then
    found=1
    while read -r ck sz rel; do
      d=$(dest_of "$rel")
      if [ ! -e "$d" ] && [ ! -L "$d" ]; then continue; fi
      if [ ! -L "$d" ] && [ "$(sum_of "$d")" = "$ck $sz" ]; then
        say "delete $d"
        [ "$dry" -eq 1 ] || rm -f "$d"
      else
        say "kept (edited) $d"
      fi
    done < "$manifest"
    say "delete $manifest"
    [ "$dry" -eq 1 ] || rm -f "$manifest"
  fi

  for f in "$g1" "$g2"; do
    has_block "$f" || continue
    found=1
    say "remove block from $f"
    if [ "$dry" -eq 0 ]; then strip_block "$f" "$tmp/stripped"; finish_guidance "$f" "$tmp/stripped"; fi
  done

  [ "$found" -eq 1 ] || { echo "nothing installed (guidance dir: $guide_dir, skill dir: $skill_dir)"; return 0; }
  if [ "$dry" -eq 0 ]; then remove_empty_dirs; fi
}

remove_empty_dirs() {
  for d in "$skill_dir" "$agents_dir"; do rmdir "$d" 2>/dev/null || true; done
  if [ "$scope" = project ]; then
    for d in "$dir/.agents/skills" "$dir/.agents" "$dir/.codex"; do rmdir "$d" 2>/dev/null || true; done
  fi
}

setup_paths
if [ "$uninstall" -eq 1 ]; then
  do_uninstall
  if [ "$dry" -eq 1 ]; then echo; echo "Dry run: nothing was written."; fi
else
  do_install
fi

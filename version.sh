#!/usr/bin/env bash
set -euo pipefail

# version.sh - compute repo version from git tags/branches.
#
# Rules:
#   main:   <major>.<minor>.<build>
#           where <major>.<minor> is the latest major.minor tag on main,
#           and <build> is the number of commits from that tag to HEAD on main.
#   branch: <major>.<minor>.<build>.<branch>.<commit>
#           where <major>.<minor>.<build> is the main version at the branch
#           point (merge-base with main), <branch> is the current branch name,
#           and <commit> is the number of commits from the branch point to HEAD.

repo_root="$(git rev-parse --show-toplevel 2>/dev/null)" || {
  echo "error: not inside a git repository" >&2
  exit 1
}
cd "$repo_root"

# Resolve main reference (prefer local, then remote).
main_ref=""
main_name=""
for cand in main master; do
  if git rev-parse --verify --quiet "refs/heads/$cand" >/dev/null; then
    main_ref="$cand"
    main_name="$cand"
    break
  fi
done
if [[ -z "$main_ref" ]]; then
  for cand in origin/main origin/master; do
    if git rev-parse --verify --quiet "refs/remotes/$cand" >/dev/null; then
      main_ref="$cand"
      main_name="${cand#origin/}"
      break
    fi
  done
fi
if [[ -z "$main_ref" ]]; then
  echo "error: cannot find main/master branch" >&2
  exit 1
fi

# Latest major.minor tag reachable from main.
base_tag="$(git tag --merged "$main_ref" --sort=-v:refname | grep -E '^[0-9]+\.[0-9]+$' | head -n1 || true)"
if [[ -n "$base_tag" ]]; then
  major="${base_tag%%.*}"
  minor="${base_tag#*.}"
else
  major=0
  minor=0
  base_tag=""
fi

build_count() {
  local from_ref="$1" to_ref="$2"
  if [[ -n "$from_ref" ]]; then
    git rev-list --count "${from_ref}..${to_ref}"
  else
    git rev-list --count "$to_ref"
  fi
}

current_branch="$(git symbolic-ref --quiet --short HEAD || echo "")"

if [[ -z "$current_branch" || "$current_branch" == "$main_name" ]]; then
  build="$(build_count "$base_tag" HEAD)"
  printf '%s.%s.%s\n' "$major" "$minor" "$build"
  exit 0
fi

merge_base="$(git merge-base "$main_ref" HEAD)"
main_build="$(build_count "$base_tag" "$merge_base")"
branch_commits="$(git rev-list --count "${merge_base}..HEAD")"
safe_branch="${current_branch//\//-}"

printf '%s.%s.%s.%s.%s\n' "$major" "$minor" "$main_build" "$safe_branch" "$branch_commits"

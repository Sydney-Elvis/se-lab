# se-lab agent guide

All agents working in this repository, including Claude Code and Codex, must read and follow this file first.
se-lab is the shared lab framework used by several product labs, usually as a git submodule at `se-lab/`.
A change here affects every product lab that pins it.

## Where changes are made

- Make changes in this repository's own clone, commit, and push. A product lab then bumps its submodule
  pointer in its own commit.
- Do not edit `se-lab/` only inside a product lab's checkout, and above all not on a lab host. A host copy is a
  deployment of committed code, not a workspace.
- Local edits on a lab host are for short-lived testing only. Resolve them before the session ends by
  committing and pushing, or by abandoning them after saving them. Until then, each must be declared (what, why,
  who or which agent, date, removal condition) in the product lab's `LOCAL_EDITS.md`. An undeclared edit is
  treated as an accident.

## What the framework does to help

`agent/local_edits.py` runs on every command: if the product lab's checkout has uncommitted tracked edits, it
prints a banner (with the product lab's `LOCAL_EDITS.md` entry, or a note that none exists) and saves a
recoverable `refs/lab-snapshots/<UTC time>` copy. It never blocks a command and swallows its own failures;
`LAB_NO_LOCAL_EDIT_GUARD=1` turns it off. The built-in `lab sync` does a snapshot-first `git pull --ff-only`
(plus submodule update), refuses while tracked files are edited, and offers `--stash` instead of discarding.
Keep these generic and non-blocking; do not turn the guard into a gate that stops a lab from running.

## Never discard work you did not write

`git restore`, `git checkout -- <path>`, `git reset --hard`, `git clean`, and `git stash drop` permanently
destroy uncommitted work. If a `git pull` is blocked by local changes, stop and ask the user. Set work aside
reversibly with `git stash push -m "<why>"` or a `git diff > file.patch` kept outside the work tree. If you did
not make a local change in this session, assume it is someone's unfinished work and find out whose first.

## Keep it generic

- Reuse an existing compatible running scenario group before introducing another container lifecycle.
  Keep group ownership, failure recovery and lifecycle counts in the shared framework; consumers supply
  their verified reset/isolation callbacks. Fresh-stack exceptions need an assertion-specific reason and
  regression coverage. Preserve individual results and selection; verify repetition and changed ordering.

Nothing here may name a product, provider, host, or credential belonging to one product lab. Product-specific
behavior goes in the product lab, driven by its untracked local registry.

## Before reporting work complete

- Run this repository's tests, and say plainly if any check was skipped.
- Never create a Git commit without first asking the user for an explicit yes-or-no confirmation.

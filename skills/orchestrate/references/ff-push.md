# Fast-forward push command

Install the toolkit at `~/claude-toolkit`, then add this single
Claude Code Bash permission allow line:

```
Bash(~/claude-toolkit/scripts/ff-push.sh *)
```

The git guard sees only the outer `ff-push.sh` command, so this script guards
the inner push. The allow line trusts the file at that fixed path. The allow
line names only this fixed script path; do not allow a general `git push`
command.

Run `~/claude-toolkit/scripts/ff-push.sh <repo-path> <branch>` as
one bare command. It requires a clean worktree checked out on the named
branch, and the local tip must strictly descend from origin's own tip for
that branch. It refuses the remote's default branch under any spelling that
resolves to it (`default_branch`). Every run reads origin's default branch
and branch tip over the network with one `git ls-remote` of the origin URL,
never from local refs, and refuses when that read fails or names no branch
(`default_branch_unknown`). It then pushes
`git push -- <origin-url> <commit>:refs/heads/<branch>` and reports the two
commit SHAs.

## Why it runs in a clean repository

A confined lane can write its worktree and the git common dir (config, hooks,
refs), and ff-push runs in the unsandboxed seat. Many repository config keys
name programs git runs (hooks, `core.fsmonitor`, filter drivers,
`remote.origin.receivepack`, `credential.helper`, `core.sshCommand`, and
more each git release). So ff-push works in two phases:

1. **Read phase, in the lane's repository:** plumbing only (`rev-parse`,
   `symbolic-ref HEAD`, `config --local` for `remote.origin.url` and
   `remote.origin.pushurl`). These read the lane's config but run no program
   from it.
2. **Clean phase:** the network read, the worktree check, the ancestry check
   and the push run with `GIT_DIR` set to an empty bare repository that
   ff-push owns, borrowing the lane's object store through
   `GIT_OBJECT_DIRECTORY`. Git reads the seat's own system and global config
   (where the credential helper lives) and never the lane repository's
   config, hooks folder, remote definitions, filters or submodule
   repositories. `core.hooksPath=/dev/null` and `core.fsmonitor=false` are
   pinned so a global setting cannot run anything either, and
   `core.commitGraph=false` is pinned so git never takes parents from a
   commit-graph file the lane wrote. No repository hook runs.

The clean repository is `$XDG_STATE_HOME/ff-push/clean.git` (default
`~/.local/state/ff-push/clean.git`; `FF_PUSH_STATE_DIR` overrides the folder,
and the path must be absolute). It is created on first use with
`git init --bare --template=` (no hooks folder) and never written afterwards.
It carries the same trust as the script file: keep it outside every lane's
writable roots.

## Why the ancestry is checked twice

The invariant: ff-push never moves origin's branch to a commit that does not
descend from origin's current tip. The lane can write the object store ff-push
borrows, and git does not check a parent object's bytes against its name when
it walks history. A lane that rewrites the loose object stored under an
ancestor's name, so that its parent line names origin's tip, passes
`merge-base --is-ancestor`, `rev-list --verify-objects` and git's own
fast-forward check at push time.

So after `merge-base` (which still refuses `non_ff`), ff-push walks the
ancestry again from the commit to push, on bytes it reads once and hashes
itself. Each commit must hash to the name it was looked up by, and its parents
come from those same bytes, parsed as git parses a commit header (the tree
line, then consecutive `parent` lines). A commit that hashes to its name has
one fixed parent list, so a store the lane rewrites during the run cannot
change a verified answer. The walk stops with success on reaching origin's
tip. Otherwise it refuses `ancestry_unverified`: when it has visited 2000
commits, when an object does not hash to its name, or when a header does not
parse. It never passes on doubt.

The cap counts commits visited by a breadth-first walk from the commit to
push, the sides of merges included, so a branch fewer than 2000 commits ahead
of origin's tip can still meet it when merges bring in other history. An
honest repository meets `ancestry_unverified` only at that cap, or when a
commit on the way has a NUL byte in its message (the shell cannot hold it, so
the bytes cannot be hashed).

Cost: about two git processes per commit walked. An honest push 1990 commits
ahead took about 50 s (Apple silicon Mac, git 2.54), so about 25 ms per
commit. A
sha256 repository would fail the walk too, since the clean repository is sha1
and no hash would match; today it is refused earlier, at the worktree check
(`status_failed`).
`FF_PUSH_WALK_LIMIT`, set in the seat's environment, can lower the cap; it
cannot raise it.

## Behaviour to expect

- **A local-path origin is refused.** Only `https` and `ssh` transports are
  allowed (`GIT_ALLOW_PROTOCOL`); a local "remote" would run its own receive
  hooks in the seat's process tree. `FF_PUSH_ALLOW_PROTOCOLS` overrides the
  list; the test suite uses it for its local remotes.
- **The push does not update `refs/remotes/origin/<branch>`.** It pushes to
  the URL, not the named remote, so no local ref is written. A `git fetch`
  refreshes the tracking ref.
- **`non_ff` is decided from origin's own tip,** read live, not from the local
  tracking ref (which a lane can write). If origin moved on, ff-push refuses
  itself instead of leaving it to the server.
- **Lane-local transport config is not read:** `url.*.insteadOf`,
  `pushInsteadOf`, `remote.origin.push`, `mirror`, `uploadpack` and
  `receivepack` have no effect. A `pushurl` other than the origin URL is still
  refused (`pushurl_differs`), not silently ignored.
- **The worktree check reads the lane's index and files as data:** staged,
  unstaged and untracked changes refuse (`dirty_tree`), honouring
  `.gitignore`, the repository's `info/exclude` and the seat's global
  excludes. Lane-local filter and line-ending config is not applied. An index
  git cannot read refuses (`status_failed`).
- **A staged gitlink change refuses** (`dirty_tree`): a submodule pointer
  changed, added or removed in the index. The index-against-commit compare
  spells `--ignore-submodules=dirty`, so neither a `.gitmodules`
  `ignore = all` nor a global `diff.ignoreSubmodules` hides it, and in that
  mode git compares the recorded ids only, starting nothing inside the
  submodule. A present, unchanged submodule stays clean.
- **`core.fileMode=false` is carried over.** When the lane's own config sets
  it (any boolean spelling git accepts), the worktree check ignores mode-only
  changes. The value is read as a git boolean and only git's canonical
  `false` changes the check; the lane's text never reaches a command line. A
  content change still refuses, and so does a mode change with fileMode on.

## What it guarantees

The default branch is read from, and the push goes to, the same URL string,
over https or ssh only, with the destination ref spelled in full. The URL is
used as the lane's config spells it: confirm a repository's origin before you
trust a push from it.

What is pushed is the commit, whose gitlinks are the index's. Commit a moved
submodule before the push.

Git's push compares against origin's tip as advertised at push time, and
ff-push walks the ancestry itself as well. `--force-with-lease=<ref>:<tip
read>` would drop git's own fast-forward check; two checks that must agree are
kept instead.

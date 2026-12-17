"""Pull requests kept as refs/pull/<n>/head (GitHub) or refs/pr/<n>: how each one landed, and the
commit order inside a squashed PR, which the main branch no longer shows.

A main commit is matched to the PR it squashes by, in order:
  1. `(#n)` at the end of its title (GitHub's squash button);
  2. `Closes/Fixes/Resolves #n` in its body (merge scripts such as Spark's), trusted only when the
     commit touches the same files as the PR, since in a repo with GitHub issues `Fixes #n` often
     names an issue, and issues and PRs share one numbering;
  3. the same content (patch-id) as the PR's whole diff, among commits no PR took by 1 or 2."""
import re
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

SQUASH_TITLE = re.compile(r"\(#(\d+)\)\s*$")
PR_IN_BODY = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+#(\d+)\b", re.IGNORECASE)
BODY_MISMATCH = "named in the body of a main commit whose files differ from the PR's"
PR_REF = re.compile(r"^refs/(?:pull/(\d+)/head|pr/(\d+))$")


def pr_number(message):
    """(n, "title") if the title ends in `(#n)`, else (n, "body") for the last `Closes/Fixes/Resolves #n`
    in the body (a merge script appends its own last), else (None, None)."""
    subject, _, body = (message or "").partition("\n")
    m = SQUASH_TITLE.search(subject)
    if m:
        return int(m.group(1)), "title"
    found = PR_IN_BODY.findall(body)
    return (int(found[-1]), "body") if found else (None, None)


def files_touched(commit):
    """Every path a commit's changes name, old and new (a rename counts as both)."""
    return frozenset(p for _, old, new in commit.changes for p in (old, new))


@dataclass
class Landing:
    """How one PR landed, filled in over the two rounds in `PullRequests.__init__`."""
    n: int
    row: dict
    base: str = ""
    commits: list = field(default_factory=list)
    paths: frozenset | None = None     # files the PR's whole diff touches, once worked out
    main: str | None = None            # the main commit it landed as
    how: str = ""
    mismatch: bool = False             # a main commit names it in its body, but touches other files
    open: bool = False                 # still needs a content match


class PullRequests:
    def __init__(self, git, history, workers=1):
        self.git, self.history, self.workers = git, history, workers
        self.rows, self.squashed = [], {}          # squashed: main commit -> (pr number, pr commits)
        self._by_paths = None                      # set of files touched -> main commits touching exactly those
        self._patch_ids = {}                       # main commit -> patch-id, worked out only when needed
        self._lock = threading.Lock()
        self._pr_changes, self._exists_cache = {}, {}
        self.titled, self.body_named = {}, defaultdict(list)    # PR number -> main commit(s) naming it
        for c in history.commits:
            n, where = pr_number(c.message) if len(c.parents) == 1 else (None, None)
            if where == "title":
                self.titled.setdefault(n, c.sha)
            elif where == "body":
                self.body_named[n].append(c.sha)
        refs = {}
        for line in git.run("for-each-ref", "--format=%(refname) %(objectname)", "refs/pull", "refs/pr").splitlines():
            ref, sha = line.split()
            m = PR_REF.match(ref)
            if m:
                refs.setdefault(int(m.group(1) or m.group(2)), sha)
        # Each PR is worked out on its own, several at once, in two rounds. First every PR takes the main
        # commit that names it. Then the PRs still without one are matched by content, among the commits
        # no PR took by name: a commit whose message names a PR belongs to that PR, but a commit that names
        # a PR which already has another commit (a wrong or reused number) is still free.
        with ThreadPoolExecutor(max(1, workers)) as pool:
            landings = list(pool.map(lambda item: self._land_by_name(*item), sorted(refs.items())))
            self._claimed = frozenset(x.main for x in landings if x.main)
            list(pool.map(self._land_by_content, [x for x in landings if x.open]))
        for x in landings:                                   # applied in PR order
            self.rows.append(x.row)
            if x.main and x.main in self.squashed:           # two PRs with the same content: keep the first
                x.row.update(landed_as="not landed", error=f"same content as PR {self.squashed[x.main][0]}, "
                                                           f"already mapped to this main commit")
            elif x.main:
                x.row.update(main_commit=x.main, landed_as=x.how)
                self.squashed[x.main] = (x.n, x.commits)
        self._heads = {row["pr_number"]: row["pr_head"] for row in self.rows}

    def _land_by_name(self, n, head):
        """Round one for PR `n`: its commits, whether it was merged as is, and the main commit naming it."""
        x = Landing(n, {"pr_number": n, "pr_head": head, "main_commit": "", "n_pr_commits": 0,
                        "n_merge_commits_dropped": 0, "fetched": True, "error": "", "landed_as": "not landed"})
        if not self.git.ok("merge-base", head, "HEAD"):
            x.row["error"] = "no history in common with the main branch"
            return x
        try:
            x.base = self.git.run("merge-base", head, "HEAD").strip()
            listed = self.git.run("rev-list", "--reverse", "--topo-order", "--parents", f"{x.base}..{head}").splitlines()
            x.commits = [l.split()[0] for l in listed if len(l.split()) <= 2]
            x.row["n_pr_commits"] = len(x.commits)
            x.row["n_merge_commits_dropped"] = len(listed) - len(x.commits)
            if head in self.history.by_sha:
                x.row.update(main_commit=head, landed_as="merged")
                return x
            x.main, x.how = self.titled.get(n), "squashed (title)"
            if not x.main and n in self.body_named:
                x.paths = self._pr_files(x.base, head)
                x.main = next((s for s in self.body_named[n]
                               if files_touched(self.history.by_sha[s]) == x.paths), None)
                x.how, x.mismatch = "squashed (body)", x.main is None
            x.open = x.main is None
        except RuntimeError as e:
            x.row["error"] = str(e)
        return x

    def _land_by_content(self, x):
        """Round two for a PR no main commit names (or names with other files)."""
        try:
            x.main = self._match_by_content(x.base, x.row["pr_head"], x.paths)
        except RuntimeError as e:
            x.row["error"] = str(e)
            return
        x.how = "one commit (same content)"
        if not x.main and x.mismatch:
            x.row["error"] = BODY_MISMATCH

    def _pr_files(self, base, head):
        """Every path the PR's whole diff touches. Renames are off, so a rename shows both paths,
        the same set `files_touched` gives for a main commit that Git saw as a rename."""
        return frozenset(self.git.run("diff", "--name-only", "--no-renames", base, head).splitlines())

    def _match_by_content(self, base, head, paths=None):
        """A squash that does not name its PR: the PR's whole diff equals one main commit.
        Equal diffs touch the same files, so only main commits touching exactly the PR's files are compared,
        and the full diff is only made for PRs that have such a commit. Commits another PR took by name are
        skipped. Where several main commits match, the one `git log` lists last wins."""
        paths = self._pr_files(base, head) if paths is None else paths
        candidates = [sha for sha in self._main_commits_touching().get(paths, ()) if sha not in self._claimed]
        if not candidates:
            return None
        pid = self.git.pipe(["diff", base, head], ["patch-id", "--stable"]).split()
        if not pid:
            return None
        ids = self._patch_ids_of(candidates)
        matches = [sha for sha in candidates if ids.get(sha) == pid[0]]
        return matches[-1] if matches else None

    def _main_commits_touching(self):
        with self._lock:
            if self._by_paths is None:
                by_paths = defaultdict(list)
                for sha in self.git.run("rev-list", "--no-merges", "HEAD").split():   # `git log` order
                    by_paths[files_touched(self.history.by_sha[sha])].append(sha)
                self._by_paths = by_paths
        return self._by_paths

    def _patch_ids_of(self, shas):
        with self._lock:
            todo = [sha for sha in shas if sha not in self._patch_ids]
        if todo:
            out = self.git.log_commits(todo, ["-p", "--format=commit %H"], ["patch-id", "--stable"])
            found = dict(reversed(line.split()) for line in out.splitlines())
            with self._lock:
                for sha in todo:
                    self._patch_ids[sha] = found.get(sha)
        return self._patch_ids

    @property
    def squash_commits(self):
        return set(self.squashed) | set(self.titled.values())

    def _changes(self, main_sha):
        """Name-status of every commit of the PR squashed into `main_sha`, oldest first. Read once per PR."""
        with self._lock:
            if main_sha in self._pr_changes:
                return self._pr_changes[main_sha]
        _, commits = self.squashed[main_sha]
        out = self.git.log_commits(commits, ["-M", "--name-status", "--format=%x1e%H"])
        by_sha = {}
        for block in out.split("\x1e")[1:]:
            lines = block.strip("\n").split("\n")
            by_sha[lines[0].strip()] = [l.split("\t") for l in lines[1:] if "\t" in l]
        changes = [(sha, by_sha.get(sha, [])) for sha in commits]
        with self._lock:
            self._pr_changes[main_sha] = changes
        return changes

    def _exists(self, rev, path):
        key = (rev, path)
        if key not in self._exists_cache:
            self._exists_cache[key] = self.git.ok("cat-file", "-e", f"{rev}:{path}")
        return self._exists_cache[key]

    def recover(self, main_sha, *paths):
        """(PR number, add commits, paths when added) of `paths` inside the PR squashed into `main_sha`,
        or None if any of them was not created in that PR.

        `paths` are the files' paths in `main_sha` (when they were added on main), not today's paths.
        A file renamed inside the PR from a file that already existed before the PR was not created in it.
        A file moved inside the PR as a delete + add (git saw no rename) is dated from its first add."""
        if main_sha not in self.squashed:
            return None
        n, _ = self.squashed[main_sha]
        changes = self._changes(main_sha)
        before = f"{main_sha}^"
        head = self._heads.get(n)
        found, born_as = [], []
        for path in paths:
            born, at_birth, current, existed = None, None, path, False
            for i in range(len(changes) - 1, -1, -1):        # newest first, so renames lead to the original
                for parts in changes[i][1]:
                    if parts[-1] != current:
                        continue
                    if parts[0][:1] == "A":
                        born, at_birth = i, current
                    elif parts[0][:1] == "R":
                        if self._exists(before, parts[1]):
                            existed = True
                        else:
                            born, at_birth, current = i, current, parts[1]
                if existed:
                    break
            if existed:
                return None
            if born is None:                                  # path never shows up: moved in a merge commit
                name = path.rsplit("/", 1)[-1]
                moved = [(j, p[-1]) for j in range(len(changes)) for p in changes[j][1]
                         if p[0][:1] == "A" and p[-1].rsplit("/", 1)[-1] == name
                         and not (head and self._exists(head, p[-1])) and not self._exists(before, p[-1])]
                if not moved:
                    return None
                born, at_birth = moved[0]
            if changes[born][1] and any(p[0][:1] == "A" and p[-1] == at_birth for p in changes[born][1]):
                same_names = {at_birth.rsplit("/", 1)[-1], path.rsplit("/", 1)[-1]}
                earlier = [(j, p[-1]) for j in range(born) for p in changes[j][1]
                           if p[0][:1] == "A" and p[-1] != at_birth and (
                               p[-1] == path                    # same file deleted and created again
                               or (p[-1].rsplit("/", 1)[-1] in same_names
                                   and not (head and self._exists(head, p[-1])) and not self._exists(before, p[-1])))]
                if earlier:                                   # moved inside the PR without git seeing a rename
                    born, at_birth = earlier[0]
            found.append(changes[born][0])
            born_as.append(at_birth)
        return n, found, born_as

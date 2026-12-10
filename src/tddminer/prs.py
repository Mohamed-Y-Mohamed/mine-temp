"""Pull requests kept as refs/pull/<n>/head (GitHub) or refs/pr/<n>: how each one landed, and the
commit order inside a squashed PR, which the main branch no longer shows."""
import re
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

SQUASH_TITLE = re.compile(r"\(#(\d+)\)\s*$")
PR_REF = re.compile(r"^refs/(?:pull/(\d+)/head|pr/(\d+))$")


class PullRequests:
    def __init__(self, git, history, workers=1):
        self.git, self.history, self.workers = git, history, workers
        self.rows, self.squashed = [], {}          # squashed: main commit -> (pr number, pr commits)
        self._by_paths = None                      # set of files touched -> main commits touching exactly those
        self._patch_ids = {}                       # main commit -> patch-id, worked out only when needed
        self._lock = threading.Lock()
        self._pr_changes, self._exists_cache = {}, {}
        self.titled = {}
        for c in history.commits:
            m = SQUASH_TITLE.search(c.message.splitlines()[0] if c.message else "")
            if m and len(c.parents) == 1:
                self.titled.setdefault(int(m.group(1)), c.sha)
        refs = {}
        for line in git.run("for-each-ref", "--format=%(refname) %(objectname)", "refs/pull", "refs/pr").splitlines():
            ref, sha = line.split()
            m = PR_REF.match(ref)
            if m:
                refs.setdefault(int(m.group(1) or m.group(2)), sha)
        # each PR is worked out on its own, several at once; results are applied in PR order as before
        with ThreadPoolExecutor(max(1, workers)) as pool:
            landed = list(pool.map(lambda item: self._land(*item), sorted(refs.items())))
        for row, squash in landed:
            self.rows.append(row)
            if squash:
                self.squashed[squash[0]] = squash[1]
        self._heads = {row["pr_number"]: row["pr_head"] for row in self.rows}

    def _land(self, n, head):
        row = {"pr_number": n, "pr_head": head, "main_commit": "", "n_pr_commits": 0,
               "n_merge_commits_dropped": 0, "fetched": True, "error": "", "landed_as": "not landed"}
        squash = None
        if not self.git.ok("merge-base", head, "HEAD"):
            row["error"] = "no history in common with the main branch"
            return row, squash
        try:
            base = self.git.run("merge-base", head, "HEAD").strip()
            listed = self.git.run("rev-list", "--reverse", "--topo-order", "--parents", f"{base}..{head}").splitlines()
            commits = [l.split()[0] for l in listed if len(l.split()) <= 2]
            row["n_pr_commits"] = len(commits)
            row["n_merge_commits_dropped"] = len(listed) - len(commits)
            if head in self.history.by_sha:
                row.update(main_commit=head, landed_as="merged")
                return row, squash
            main, how = self.titled.get(n), "squashed (title)"
            if not main:
                main, how = self._match_by_content(base, head), "one commit (same content)"
            if main:
                row.update(main_commit=main, landed_as=how)
                squash = (main, (n, commits))
        except RuntimeError as e:
            row["error"] = str(e)
        return row, squash

    def _match_by_content(self, base, head):
        """A squash without '(#n)' in its title: the PR's whole diff equals one main commit.
        Equal diffs touch the same files, so only main commits touching exactly the PR's files are compared,
        and the full diff is only made for PRs that have such a commit. Where several main commits match,
        the one `git log` lists last wins, as in a single pass over all of them."""
        paths = frozenset(self.git.run("diff", "--name-only", "--no-renames", base, head).splitlines())
        candidates = self._main_commits_touching().get(paths)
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
                    changes = self.history.by_sha[sha].changes
                    by_paths[frozenset(p for _, old, new in changes for p in (old, new))].append(sha)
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

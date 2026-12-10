"""Walk every commit reachable from HEAD and work out when each file at HEAD was created.

A file's creation (its "add commit") follows renames back to the original add, and starts
again after a delete: a path that was deleted and re-added counts from the re-add.
An added file is also followed back when a file with the same name existed just before
it with mostly the same code: a move or copy Git did not report as a rename.
Only non-merge commits count, unless a file exists solely because a merge created it.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .detect import JVM, strip_noise

RENAME_LIMIT = "10000"        # Git's default (1000) misses big layout migrations
SAME_NAME_SIMILARITY = 0.8    # code lines two same-named files must share to count as one file (Git asks 50%
                              # for a rename; we ask more, as the old file often still exists beside the copy)
MAX_SAME_NAME = 10            # names shared by more files than this (Util, Constants) are too common to follow


@dataclass
class Commit:
    sha: str
    index: int
    parents: list
    time: int = 0
    message: str = ""
    changes: list = field(default_factory=list)   # (status, old_path, new_path), non-merges only
    n_files: int = 0
    n_added: int = 0                              # files added, copied or moved in

    @property
    def is_merge(self):
        return len(self.parents) > 1


@dataclass
class Lifetime:
    born: int | None                 # commit index of the add commit
    path: str | None = None          # the file's path in its add commit
    in_merge: bool = False
    name_seen_before: bool = False   # a file with this name existed earlier and was not followed
    followed_by_name: bool = False   # joined to an earlier same-named file by content


def code_lines(text):
    """Lines of real code: no comments, strings, package or import lines, or lines of only braces."""
    lines = (l.strip() for l in strip_noise(text or "").splitlines())
    return Counter(l for l in lines if any(ch.isalnum() for ch in l) and not l.startswith(("package ", "import ")))


def similarity(a, b):
    total = sum(a.values()) + sum(b.values())
    return 2 * sum((a & b).values()) / total if total else 0.0


class History:
    def __init__(self, git, workers=1):
        self.git, self.workers = git, workers
        self.commits, self.by_sha = [], {}
        for i, line in enumerate(git.run("rev-list", "--topo-order", "--reverse", "--parents", "HEAD").splitlines()):
            sha, *parents = line.split()
            c = Commit(sha, i, parents)
            self.commits.append(c)
            self.by_sha[sha] = c
        self._read_messages()
        self._read_changes()
        self.lifetimes, self.path_life, self.touched, self.names_seen = [], {}, {}, set()
        self.alive = defaultdict(set)    # file name -> paths that exist now
        self._walk()
        self.head_files = git.run("ls-tree", "-r", "--name-only", "HEAD").splitlines()
        self._resolve_merge_adds()

    def _read_messages(self):
        for record in self.git.run("log", "--format=%H%x00%at%x00%B%x1e", "HEAD").split("\x1e"):
            if "\x00" in record:
                sha, t, body = record.strip("\n").split("\x00", 2)
                c = self.by_sha[sha]
                c.time, c.message = int(t), body.strip()

    def _read_changes(self):
        plain = [c.sha for c in self.commits if not c.is_merge]
        log = self.git.log_commits(plain, ["-M", f"-l{RENAME_LIMIT}", "--name-status", "--format=%x1e%H"],
                                   workers=self.workers)
        for block in log.split("\x1e")[1:]:
            sha, *lines = block.strip("\n").splitlines()
            c = self.by_sha[sha]
            for line in lines:
                parts = line.split("\t")
                if len(parts) == 3:
                    c.changes.append((parts[0][0], parts[1], parts[2]))
                elif len(parts) == 2:
                    c.changes.append((parts[0][0], parts[1], parts[1]))
            c.n_files = len(c.changes)
            c.n_added = sum(s in "ARC" for s, _, _ in c.changes)

    def _new_life(self, born, path=None):
        name = path.rsplit("/", 1)[-1] if path else None
        self.lifetimes.append(Lifetime(born, path, name_seen_before=name in self.names_seen))
        if name:
            self.names_seen.add(name)
        return len(self.lifetimes) - 1

    def _place(self, path, life):
        self.path_life[path] = life
        self.alive[path.rsplit("/", 1)[-1]].add(path)

    def _drop(self, path):
        self.alive[path.rsplit("/", 1)[-1]].discard(path)
        return self.path_life.pop(path, None)

    def _walk(self):
        pending = []    # added files that may be a move or copy of a same-named file
        for c in self.commits:
            if c.is_merge:
                continue
            touched = self.touched.setdefault(c.index, set())
            before = {}
            for status, _, new in c.changes:
                name = new.rsplit("/", 1)[-1]
                if status == "A" and new.endswith(JVM) and c.parents and 0 < len(self.alive[name]) <= MAX_SAME_NAME:
                    before[new] = [(p, self.path_life[p]) for p in self.alive[name] if p != new]
            for status, old, new in c.changes:
                if status == "A":
                    life = self._new_life(c.index, new)
                    self._place(new, life)
                    if before.get(new) and self.lifetimes[life].name_seen_before:
                        pending.append((c, new, life, before[new]))
                elif status == "R":
                    life = self._drop(old)
                    self._place(new, life if life is not None else self._new_life(c.index, new))
                    self.names_seen.add(new.rsplit("/", 1)[-1])
                    touched.add(self.path_life[new])
                elif status == "D":
                    self._drop(old)
                else:
                    if new not in self.path_life:
                        self._place(new, self._new_life(None))
                    touched.add(self.path_life[new])
        self._follow_same_names(pending)

    def _follow_same_names(self, pending):
        """Join an added file to the same-named file it was moved or copied from, if their code mostly matches."""
        specs = {f"{c.sha}:{new}" for c, new, _, _ in pending}
        specs |= {f"{c.parents[0]}:{p}" for c, _, _, cands in pending for p, _ in cands}
        texts = self.git.read_specs(specs)
        for c, new, life, cands in pending:      # in history order, so chains of moves resolve
            mine = code_lines(texts.get(f"{c.sha}:{new}"))
            scored = [(similarity(mine, code_lines(texts.get(f"{c.parents[0]}:{p}"))), src)
                      for p, src in cands if f"{c.parents[0]}:{p}" in texts]
            score, src = max(scored, key=lambda s: s[0], default=(0.0, None))
            if score >= SAME_NAME_SIMILARITY and self.lifetimes[src].born is not None:
                s = self.lifetimes[src]
                self.lifetimes[life] = Lifetime(s.born, s.path, s.in_merge, followed_by_name=True)
                self.touched[c.index].add(life)

    def _resolve_merge_adds(self):
        """Files with no non-merge add commit were created by a merge (e.g. a conflict resolution)."""
        missing = {p for p in self.head_files
                   if p not in self.path_life or self.lifetimes[self.path_life[p]].born is None}
        for c in self.commits:
            if not missing:
                break
            if not c.is_merge:
                continue
            for status, _, path in self.first_parent_diff(c):
                if status == "A" and path in missing:
                    life = self.path_life.get(path)
                    if life is None:
                        life = self.path_life[path] = self._new_life(None)
                    self.lifetimes[life] = Lifetime(c.index, path, in_merge=True)
                    missing.discard(path)

    def first_parent_diff(self, c):
        out = self.git.run("diff", "--name-status", "-M", f"-l{RENAME_LIMIT}", c.parents[0], c.sha)
        return [(p[0][0], p[1], p[-1]) for p in (line.split("\t") for line in out.splitlines()) if len(p) >= 2]

    def files_in(self, c):
        """(files changed, files added or moved in) by a commit; a merge counts its first-parent diff."""
        if c.is_merge and not c.n_files:
            diff = self.first_parent_diff(c)
            c.n_files, c.n_added = len(diff), sum(s in "ARC" for s, _, _ in diff)
        return c.n_files, c.n_added

    def life_of(self, path):
        life = self.path_life.get(path)
        return self.lifetimes[life] if life is not None and self.lifetimes[life].born is not None else None

    def add_commit(self, path):
        """(add commit, created by a merge, name seen before) for a file at HEAD."""
        lt = self.life_of(path)
        if lt is None:
            return None, False, False
        return self.commits[lt.born], lt.in_merge, lt.name_seen_before

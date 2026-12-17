"""One row per test/class pair: creation order, commit sizes, flags and how much the order can be trusted."""
import re
from collections import Counter
from datetime import datetime, timezone

from .detect import SRC_SET, parse
from .prs import pr_number

BULK_FILES = 200            # more than this in an add commit = bulk
RESTRUCTURE_FILES = 50      # an add commit this big, made mostly of new or moved files,
RESTRUCTURE_SHARE = 0.8     # is an import or a restructure, not a development step
COCHANGE_MAX_FILES = 20     # bigger commits are reformatting or refactoring, not maintenance
MOVE_WORDS = re.compile(r"\b(?:mov(?:e|ed|es|ing)|migrat\w*|port(?:s|ed|ing)?)\b", re.IGNORECASE)
JIRA_KEY = re.compile(r"\b([A-Z][A-Z0-9]+)-\d+\b")
NOT_ISSUE_KEYS = {"SHA", "UTF", "ISO", "RFC", "TODO", "FIXME", "XXX", "CVE", "JDK", "JSR", "JEP", "HTTP", "TLS", "FINISHED"}
OWN_KEY_SHARE = 0.1         # a project's own JIRA keys: at least this share of the most used key's mentions


def order(git, test_sha, prod_sha):
    if test_sha == prod_sha:
        return "same_commit"
    if git.is_ancestor(test_sha, prod_sha):
        return "test_before"
    if git.is_ancestor(prod_sha, test_sha):
        return "test_after"
    return "concurrent"


def rung(order_, bulk, imported, move, unit, seen, restructure=False, about_class=True, existed=False,
         weak_link=False):
    """0: order can't be judged. That is: same commit, parallel branches, bulk, import, a file
    whose name existed before (a move we could not follow), a link found by class name alone (L3), or a
    test-first test that was not about its class when added (not named after it and not naming it) or whose
    class already existed elsewhere at that point (nested, or in another file).
    1: ordered but nothing ties the commits together, or a move. 2: ordered within one PR or JIRA issue.
    `restructure` is reported but does not lower the rung: checked by hand, it removed one false test-first
    pair but also 12 of 40 genuine test-after ones."""
    if order_ in ("same_commit", "concurrent") or bulk or imported or seen or weak_link:
        return 0
    if order_ == "test_before" and (not about_class or existed):
        return 0
    if move or not unit:
        return 1
    return 2


def when(ts):
    """Commit time as a readable UTC date."""
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M")


def gap_band(order_, gap_days):
    if order_ == "same_commit":
        return "same commit"
    gap = abs(gap_days)
    return "1 day" if gap <= 1 else "30 days" if gap <= 30 else "1 year" if gap <= 365 else "over 1 year"


def own_keys(history):
    """The project's JIRA keys (MATH, COLLECTIONS...), so TODO-4 or SHA-256 in a message is not an issue."""
    counts = Counter(k for c in history.commits for k in JIRA_KEY.findall(c.message) if k not in NOT_ISSUE_KEYS)
    top = max(counts.values(), default=0)
    return {k for k, n in counts.items() if n >= max(3, OWN_KEY_SHARE * top)}


def unit_of_work(test_msg, prod_msg, pr=None, keys=None):
    if pr:
        return f"PR#{pr}"
    issues = lambda msg: {m.group() for m in JIRA_KEY.finditer(msg) if keys is None or m.group(1) in keys}
    shared = issues(test_msg) & issues(prod_msg)
    if shared:
        return min(shared)
    # both commits name the same number: PR#n if either title does (a PR), else GH#n (an issue or a PR)
    (t, t_where), (p, p_where) = pr_number(test_msg), pr_number(prod_msg)
    if t is None or t != p:
        return ""
    return f"PR#{t}" if "title" in (t_where, p_where) else f"GH#{t}"


class CommitInfo:
    """Time, message and size of any commit, including PR commits that are not on the main branch."""
    def __init__(self, git, history):
        self.git, self.history, self.cache = git, history, {}

    def __call__(self, sha):
        if sha in self.history.by_sha:
            c = self.history.by_sha[sha]
            return (c.time, c.message, *self.history.files_in(c), c.parents)
        if sha not in self.cache:
            t, parents, body = self.git.run("log", "-1", "--format=%at%x00%P%x00%B", sha).split("\x00", 2)
            status = [l[0] for l in self.git.run("show", "--name-status", "-M", "--format=", sha).splitlines() if l]
            self.cache[sha] = (int(t), body.strip(), len(status), sum(s in "ARC" for s in status), parents.split())
        return self.cache[sha]


def written_for(path, text, name):
    """Was this test, as first added, about the class: named after it, or naming it in code?"""
    if text is None:
        return False
    src, _ = parse(path, text)
    return src.target == name or name in src.mentions or any(cls == name for _, cls in src.imports)


def is_test_path(path):
    m = SRC_SET.search(path)
    return m.group("set") != "main" if m else bool({"test", "tests"} & set(path.lower().split("/")[:-1]))


def declared_elsewhere(git, sha, names):
    """Was a class with one of these names already declared in production code at this commit?"""
    pattern = r"\b(class|interface|enum|record|object|trait)\s+(" + "|".join(map(re.escape, names)) + r")\b"
    try:
        out = git.run("grep", "-l", "-E", pattern, sha, "--", "*.java", "*.kt", "*.scala", "*.groovy")
    except RuntimeError:          # git grep exits 1 when nothing matches
        return False
    return any(not is_test_path(line.split(":", 1)[1]) for line in out.splitlines())


def build(repo, git, history, links, prs):
    info = CommitInfo(git, history)
    keys = own_keys(history)
    found = []
    for test, prod, level in links:
        tc, t_merge, t_seen = history.add_commit(test.path)
        pc, p_merge, p_seen = history.add_commit(prod.path)
        if tc is None or pc is None:
            continue
        squash = next((s for s in (tc.sha, pc.sha) if prs and s in prs.squashed), None)
        # look inside the PR by the paths the files had when they landed, not today's paths
        at_landing = [(history.life_of(f.path).path or f.path) for f in (test, prod)]
        recovered = prs.recover(squash, *at_landing) if squash else None
        found.append((test, prod, level, tc, pc, t_merge or p_merge, t_seen or p_seen, recovered))

    # what each test looked like when it was added: was it already about its class?
    births = {}
    for test, _, _, tc, _, _, _, recovered in found:
        births[(test.path, "main")] = (tc.sha, history.life_of(test.path).path)
        if recovered:
            births[(test.path, "pr")] = (recovered[1][0], recovered[2][0])
    texts = git.read_specs({f"{sha}:{path}" for sha, path in births.values()})

    def class_name_at_birth(prod, source, recovered):
        """The name the class had when it was added (a later rename must not make an older test 'about' it)."""
        path = recovered[2][1] if source == "pr" else (history.life_of(prod.path).path or prod.path)
        return path.rsplit("/", 1)[-1].rsplit(".", 1)[0]

    def about(test, prod, source, recovered=None, first=True):
        """Was the test, as first added, about this class? A test that came first is judged against the name
        the class had when it was added (so a later rename can't make an older test match); otherwise against
        the class's current name."""
        sha, path = births[(test.path, source)]
        name = class_name_at_birth(prod, source, recovered) if first else prod.name
        return written_for(path, texts.get(f"{sha}:{path}"), name)

    def existed(test, prod, source):
        """Only asked when the test came first: did its class already exist somewhere when it was added?"""
        sha, _ = births[(test.path, source)]
        names = {prod.name, (history.life_of(prod.path).path or prod.path).rsplit("/", 1)[-1].rsplit(".", 1)[0]}
        return declared_elsewhere(git, sha, sorted(names))

    pairs, cochange, extras = [], [], []
    for test, prod, level, tc, pc, in_merge, seen, recovered in found:
        weak = level == "L3"
        main_about = about(test, prod, "main")
        row = describe(git, info, tc.sha, pc.sha, None, seen, main_about, keys=keys, weak_link=weak)
        main_existed = row["order"] == "test_before" and row["rung"] > 0 and existed(test, prod, "main")
        if main_existed:
            row = describe(git, info, tc.sha, pc.sha, None, seen, main_about, True, keys, weak)
        main_order, main_rung, about_class, was_there = row["order"], row["rung"], main_about, main_existed
        if recovered:
            pr, (t_sha, p_sha), _ = recovered
            about_class = about(test, prod, "pr", recovered)
            row = describe(git, info, t_sha, p_sha, pr, seen, about_class, keys=keys, weak_link=weak)
            was_there = row["order"] == "test_before" and row["rung"] > 0 and existed(test, prod, "pr")
            if was_there:
                row = describe(git, info, t_sha, p_sha, pr, seen, about_class, True, keys, weak)
        if row["order"] != "test_before":     # the column is only a rule for test-first pairs
            about_class = about(test, prod, "pr" if recovered else "main", recovered, first=False)
        restructure = row.pop("restructure")
        pairs.append({"repo": repo, "test_path": test.path, "prod_path": prod.path, "link_level": level,
                      **row, "in_merge": in_merge,
                      "history_source": "pr" if recovered else "main",
                      "pr_number": recovered[0] if recovered else "",
                      "order_main_only": main_order, "rung_main_only": main_rung})
        followed = history.life_of(test.path).followed_by_name or history.life_of(prod.path).followed_by_name
        extras.append({"name_seen_before": seen, "followed_by_name": followed,
                       "test_for_class_at_birth": about_class, "class_existed_at_test_birth": was_there,
                       "restructure_commit": restructure, "gap_band": gap_band(row["order"], row["gap_days"])})
        cochange.append(later_changes(repo, history, test.path, prod.path, max(tc.index, pc.index)))
    return pairs, cochange, extras


def describe(git, info, t_sha, p_sha, pr, seen, about_class=True, existed=False, keys=None, weak_link=False):
    t_time, t_msg, t_files, t_added, t_parents = info(t_sha)
    p_time, p_msg, p_files, p_added, p_parents = info(p_sha)
    o = order(git, t_sha, p_sha)
    bulk = t_files > BULK_FILES or p_files > BULK_FILES
    restructure = any(n >= RESTRUCTURE_FILES and added >= RESTRUCTURE_SHARE * n
                      for n, added in ((t_files, t_added), (p_files, p_added)))
    imported = not t_parents or not p_parents
    move = bool(MOVE_WORDS.search(t_msg) or MOVE_WORDS.search(p_msg))
    unit = unit_of_work(t_msg, p_msg, pr, keys)
    return {"rung": rung(o, bulk, imported, move, unit, seen, restructure, about_class, existed, weak_link),
            "order": o,
            "test_commit": t_sha, "test_created": when(t_time), "prod_commit": p_sha, "prod_created": when(p_time),
            "test_commit_files": t_files, "prod_commit_files": p_files,
            "gap_days": round((p_time - t_time) / 86400, 2), "bulk_commit": bulk, "move_flag": move,
            "unit_of_work_id": unit, "restructure": restructure}


def later_changes(repo, history, test_path, prod_path, after):
    """After both files exist: how often the class changes, and how often its test changes with it."""
    t_life, p_life = history.path_life.get(test_path), history.path_life.get(prod_path)
    prod = both = test_only = 0
    for c in history.commits[after + 1:]:
        if c.is_merge or c.n_files > COCHANGE_MAX_FILES:
            continue
        touched = history.touched.get(c.index, ())
        p, t = p_life in touched, t_life in touched
        prod += p
        both += p and t
        test_only += t and not p
    return {"repo": repo, "test_path": test_path, "prod_path": prod_path, "later_prod_changes": prod,
            "later_with_test": both, "later_test_only": test_only,
            "cochange_rate": round(both / prod, 3) if prod else ""}

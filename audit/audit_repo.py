"""Independent audit of one repo's tdd-miner report, with plain git only (no tdd-miner code).

Check 1, signs of real TDD: for every pair the tool calls test-first (any rung), look at the test's
first commit and the class's first commit and record simple signs:
  uses_class   the test's code (comments and imports removed) names the class when the test is born
  class_new    no file named after the class, and no declaration of it, exists anywhere at that moment
  gap_hours    author time from the test commit to the class commit
  same_dev     the same author made both commits (yes/no only; no name or email is kept)
  test_only    the test commit adds or changes no production source
  msg_cue      the test commit message says "failing test", "TDD", "test first", "red" or "reproduce"
and puts the pair in one verdict group.

Check 2, are the not-pairs really not pairs: every test with no class, and every class with no test,
is searched for again across the whole repo at the mined commit.

usage: python audit_repo.py <clone> <report.xlsx> <out dir>
"""
import csv, os, re, subprocess, sys
from collections import defaultdict
from functools import lru_cache

import openpyxl

clone, report, out = sys.argv[1:4]
repo = os.path.basename(clone.rstrip("/"))
os.makedirs(out, exist_ok=True)
JVM = (".java", ".kt", ".scala", ".groovy")
SUFFIX = re.compile(r"^Test(?=[A-Z])|(Tests?|TestCase|ITCase|IT|Suite|Spec)$")
TEST_BODY = re.compile(r"@Test\b|@ParameterizedTest|@RepeatedTest|@TestFactory|\bassert\w*\s*\(|\bassertThat\b|"
                       r"\bextends\s+\w*(TestCase|TestBase|Specification)\b|\bpublic\s+void\s+test\w*\s*\(|"
                       r"\bFunSuite\b|\bFlatSpec\b|\bWordSpec\b|\bexpect\s*:|\bthen\s*:|@org\.junit\.\w*Test\b|\bshould\s*\(")
SUITE = re.compile(r"@RunWith\s*\(\s*Suite\.class|@Suite\b|@SelectClasses|@SelectPackages|\bTestSuite\b")
DECL = r"\b(class|interface|enum|record|object|trait|@interface)\s+{}\b"
CUE = re.compile(r"\btdd\b|test[- ]first|failing test|\bred\b|reproduc|\bfails?\b.*\btest", re.I)


def git(*a, check=False):
    p = subprocess.run(["git", "-C", clone, *a], capture_output=True, text=True, errors="replace")
    return p.stdout


wb = openpyxl.load_workbook(report, read_only=True)


def table(name):
    if name not in wb.sheetnames:
        return []
    it = wb[name].iter_rows(values_only=True)
    head = next(it, None)
    return [dict(zip(head, r)) for r in it] if head else []


pairs, not_pairs = table("pairs"), table("not_pairs")
info = (table("run_info") or [{}])[0]
head = info.get("head_commit") or git("rev-parse", "HEAD").strip()


def stem(path):
    return os.path.basename(path).rsplit(".", 1)[0]


def is_test_dir(path):
    p = "/" + path
    return "/src/test" in p or "/test/" in p or "/tests/" in p or "/src/it/" in p or "/testFixtures/" in p


@lru_cache(None)
def tree(rev):
    return git("ls-tree", "-r", "--name-only", rev).splitlines()


@lru_cache(None)
def by_stem(rev):
    d = defaultdict(list)
    for p in tree(rev):
        if p.endswith(JVM):
            d[stem(p)].append(p)
    return d


def show(rev, path):
    return git("show", f"{rev}:{path}")


def read_many(rev, paths):
    """Contents of many files at one commit, in one `git cat-file --batch` call."""
    paths = list(paths)
    if not paths:
        return {}
    p = subprocess.run(["git", "-C", clone, "cat-file", "--batch"], input="".join(f"{rev}:{q}\n" for q in paths).encode(),
                       capture_output=True)
    data, i, out = p.stdout, 0, {}
    for q in paths:
        j = data.index(b"\n", i)
        head_line = data[i:j].split()
        if len(head_line) < 3 or head_line[1] == b"missing":
            out[q], i = "", j + 1
            continue
        size = int(head_line[2])
        out[q] = data[j + 1:j + 1 + size].decode("utf-8", "replace")
        i = j + 1 + size + 1
    return out


def code_only(text):
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    text = re.sub(r"//[^\n]*", " ", text)
    return "\n".join(l for l in text.splitlines() if not re.match(r"\s*(import|package)\s", l))


@lru_cache(None)
def meta(sha):
    out = git("log", "-1", "--format=%at%x00%ae%x00%B", sha)
    at, ae, msg = (out.split("\x00", 2) + ["", "", ""])[:3]
    return int(at or 0), ae.strip().lower(), msg


def changed(sha):
    out = git("diff-tree", "-r", "--root", "--no-commit-id", "--name-status", "-M", sha)
    rows = []
    for line in out.splitlines():
        parts = line.split("\t")
        rows.append((parts[0][0], parts[-1]))
    return rows


def path_at(sha, path):
    """The file's path in the commit that created it: an added or renamed file with the same name."""
    name = os.path.basename(path)
    for status, p in changed(sha):
        if status in "AR" and os.path.basename(p) == name:
            return p
    for status, p in changed(sha):
        if status in "AR" and is_test_dir(p) and p.endswith(JVM):
            return p
    return path


def class_exists(rev, cls, test_file):
    if any(not is_test_dir(p) for p in by_stem(rev).get(cls, [])):
        return True
    hit = git("grep", "-l", "-E", DECL.format(re.escape(cls)), rev, "--", *[f"*{e}" for e in JVM])
    return any(not is_test_dir(h.split(":", 1)[-1]) and h.split(":", 1)[-1] != test_file for h in hit.splitlines())


# ---------- check 1: signs of real TDD in test-first pairs ----------
tf_rows = []
for p in pairs:
    if p.get("order") != "test_before":
        continue
    tc, cc, cls = p["test_commit"], p["prod_commit"], stem(p["prod_path"])
    if not (git("cat-file", "-t", tc).strip() == "commit" and git("cat-file", "-t", cc).strip() == "commit"):
        tf_rows.append(dict(repo=repo, test_path=p["test_path"], prod_path=p["prod_path"], rung=p["rung"],
                            history_source=p["history_source"], verdict="commit not reachable"))
        continue
    tpath = path_at(tc, p["test_path"])
    body = show(tc, tpath)
    uses = bool(re.search(r"\b" + re.escape(cls) + r"\b", code_only(body))) if body else False
    new = not class_exists(tc, cls, tpath)
    (t_at, t_ae, t_msg), (c_at, c_ae, _) = meta(tc), meta(cc)
    gap = round((c_at - t_at) / 3600, 2)
    same = bool(t_ae) and t_ae == c_ae
    test_only = not any(f.endswith(JVM) and not is_test_dir(f) for _, f in changed(tc))
    cue = bool(CUE.search(t_msg))
    if not new:
        verdict = "no: class already existed when the test was born"
    elif not uses:
        verdict = "no: test does not use the class at birth"
    elif cue:
        verdict = "strong: commit message says failing test / TDD"
    elif 0 <= gap <= 1/6:
        verdict = "unclear: class follows within 10 minutes (TDD or a split commit)"
    elif same and gap <= 24 * 7:
        verdict = "strong: same developer, class within a week"
    else:
        verdict = "some: test first, but slower or another developer"
    tf_rows.append(dict(repo=repo, test_path=p["test_path"], prod_path=p["prod_path"], rung=p["rung"],
                        history_source=p["history_source"], uses_class=uses, class_new=new, gap_hours=gap,
                        same_dev=same, test_only=test_only, msg_cue=cue, verdict=verdict))

# ---------- check 2: are the not-pairs really not pairs ----------
heads = by_stem(head)
jvm_files = [f for f in tree(head) if f.endswith(JVM)]
content = read_many(head, jvm_files)
test_files = [f for f in jvm_files if is_test_dir(f)]
words = defaultdict(set)                 # word -> test files that use it in code
for f in test_files:
    for w in set(re.findall(r"\b[A-Z]\w+\b", code_only(content[f]))):
        words[w].add(f)
declared = set()                         # names declared in non-test sources (inner and extra classes too)
for f in jvm_files:
    if not is_test_dir(f):
        declared.update(m.group(2) for m in re.finditer(r"\b(class|interface|enum|record|object|trait)\s+([A-Z]\w*)",
                                                         code_only(content[f])))
deleted = {stem(p) for p in git("log", "--diff-filter=D", "--name-only", "--format=", head).splitlines() if p.endswith(JVM)}


def declared_elsewhere(name):
    return name in declared


paired_tests = {p["test_path"] for p in pairs}
np_rows = []
for n in not_pairs:
    t, c, reason = n.get("test_path"), n.get("prod_path"), n.get("reason") or ""
    if t:                                                     # a test the tool found no class for
        body = content.get(t) or show(head, t)
        base = SUFFIX.sub("", stem(t))
        prods = [q for q in heads.get(base, []) if not is_test_dir(q)]
        if reason.startswith("abstract test base"):
            verdict = "right: abstract base" if re.search(r"\babstract\s+class\b", body) else "check: not abstract"
        elif reason.startswith("named like a test but in src/main"):
            verdict = "right: in src/main" if "/src/main/" in "/" + t else "check: not in src/main"
        elif reason.startswith("named like a test but not a JVM"):
            verdict = "right: not a JVM file" if not t.endswith(JVM) else "check: is a JVM file"
        elif reason.startswith("no test annotation"):
            code = code_only(body)
            verdict = ("right: a test suite, no tests of its own" if SUITE.search(code) and "@Test" not in code
                       else "missed: it is a real test" if TEST_BODY.search(code) else "right: no test code")
        elif "classes named" in reason:
            verdict = "right: several classes, none in its package" if len(prods) > 1 else "check: only one class"
        elif prods:
            verdict = "missed: class with that name exists"
        elif declared_elsewhere(base):
            verdict = "missed: class declared inside another file"
        elif base in deleted:
            verdict = "right: class was deleted earlier"
        else:
            used = [w for w in re.findall(r"\b[A-Z]\w+\b", code_only(body)) if base.startswith(w) and len(w) >= 4
                    and any(not is_test_dir(q) for q in heads.get(w, []))]
            verdict = "right: no such class (tests a related class)" if used else "right: no class with that name"
        np_rows.append(dict(repo=repo, side="test", path=t, reason=re.sub(r"\b[A-Z]\w+\b", "X", reason), verdict=verdict))
    elif c:                                                   # a class with no test
        cls = stem(c)
        named = [f for f in test_files if SUFFIX.sub("", stem(f)) == cls and TEST_BODY.search(code_only(content[f]))]
        taken = [f for f in named if f in paired_tests]
        body = content.get(c, "")
        kind = ("interface/enum/annotation" if re.search(r"\b(interface|enum|@interface)\s+" + re.escape(cls) + r"\b", body)
                else "abstract class" if re.search(r"\babstract\s+class\s+" + re.escape(cls) + r"\b", body) else "class")
        if not c.endswith(JVM):
            verdict = "right: not a JVM class"
        elif named and len(taken) == len(named):
            verdict = "right: its test name belongs to another class of the same name"
        elif named:
            verdict = "missed: a test with its name exists"
        elif words.get(cls):
            verdict = "no name pair, but used by a test"
        else:
            verdict = "right: no test mentions it"
        np_rows.append(dict(repo=repo, side="class", path=c, reason=reason, verdict=verdict, kind=kind))

n_tests = len({p["test_path"] for p in pairs}) + sum(1 for n in not_pairs if n.get("test_path"))
n_prods = len({p["prod_path"] for p in pairs}) + sum(1 for n in not_pairs if n.get("prod_path"))
counts = dict(repo=repo, pairs=len(pairs), not_pairs=len(not_pairs),
              tests_paired=len({p["test_path"] for p in pairs}), tests_unpaired=sum(1 for n in not_pairs if n.get("test_path")),
              classes_paired=len({p["prod_path"] for p in pairs}), classes_unpaired=sum(1 for n in not_pairs if n.get("prod_path")),
              test_files=n_tests, class_files=n_prods, test_first=len(tf_rows))


def dump(name, rows, cols):
    with open(f"{out}/{name}", "w", newline="") as f:
        w = csv.DictWriter(f, cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


dump("tdd_signs.csv", tf_rows, ["repo", "test_path", "prod_path", "rung", "history_source", "uses_class", "class_new",
                                "gap_hours", "same_dev", "test_only", "msg_cue", "verdict"])
dump("not_pairs_audit.csv", np_rows, ["repo", "side", "path", "kind", "reason", "verdict"])
dump("counts.csv", [counts], list(counts))
print(repo, counts)

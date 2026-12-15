"""Estimate what two rule fixes would add, without changing tdd-miner. Plain git only.

Fix A: accept test names ending in ITCase (FooITCase -> Foo).
Fix B: accept a test with no @Test of its own when it extends a test class (in the repo) that has tests,
       or extends JUnit 3 TestCase.
For each test the fixes would newly accept, look for its class the way the tool does
(L1 = same module, same package, same name; L2 = same name elsewhere and the test uses it in code),
then date both files with `git log --follow` and record the order.

usage: python fix_estimate.py <clone> <report.xlsx> <out dir>
"""
import csv, os, re, subprocess, sys
from collections import defaultdict

import openpyxl

clone, report, out = sys.argv[1:4]
repo = os.path.basename(clone.rstrip("/"))
os.makedirs(out, exist_ok=True)
JVM = (".java", ".kt", ".scala", ".groovy")
NAME = re.compile(r"^(?:Test(?P<pre>[A-Z]\w*)|(?P<suf>[A-Z]\w*?)(?:Tests?|TestCase|ITCase|IT|Suite))$")
MARK = re.compile(r"@(?:Test|ParameterizedTest|RepeatedTest|TestFactory|TestTemplate)\b|\bpublic\s+void\s+test\w*\s*\(")
EXTENDS = re.compile(r"\b(?:class|object)\s+\w+(?:<[^{]*?>)?\s+extends\s+([A-Z]\w*)")
SRC = re.compile(r"(?:^|/)src/[^/]+/(?:java|scala|kotlin|groovy)/")


def git(*a):
    return subprocess.run(["git", "-C", clone, *a], capture_output=True, text=True, errors="replace").stdout


wb = openpyxl.load_workbook(report, read_only=True)


def table(name):
    if name not in wb.sheetnames:
        return []
    it = wb[name].iter_rows(values_only=True)
    h = next(it, None)
    return [dict(zip(h, r)) for r in it] if h else []


info = (table("run_info") or [{}])[0]
head = info.get("head_commit") or git("rev-parse", "HEAD").strip()
cands = [n for n in table("not_pairs") if n.get("test_path") and (
    (n.get("reason") or "").startswith("no test annotation") or
    ((n.get("reason") or "").startswith("has tests") and n["test_path"].rsplit(".", 1)[0].endswith("ITCase")))]


def stem(p):
    return os.path.basename(p).rsplit(".", 1)[0]


def is_test_dir(p):
    p = "/" + p
    return "/src/test" in p or "/test/" in p or "/tests/" in p or "/src/it/" in p or "/testFixtures/" in p


def code(t):
    return re.sub(r"/\*.*?\*/|//[^\n]*", " ", t, flags=re.S)


def read_many(paths):
    paths = list(paths)
    if not paths:
        return {}
    p = subprocess.run(["git", "-C", clone, "cat-file", "--batch"], capture_output=True,
                       input="".join(f"{head}:{q}\n" for q in paths).encode())
    d, i, res = p.stdout, 0, {}
    for q in paths:
        j = d.index(b"\n", i)
        h = d[i:j].split()
        if len(h) < 3 or h[1] == b"missing":
            res[q], i = "", j + 1
            continue
        n = int(h[2]); res[q] = d[j + 1:j + 1 + n].decode("utf-8", "replace"); i = j + 2 + n
    return res


rows = []
if cands:
    files = [f for f in git("ls-tree", "-r", "--name-only", head).splitlines() if f.endswith(JVM)]
    test_files = [f for f in files if is_test_dir(f)]
    body = read_many(test_files)
    by_name = defaultdict(list)
    for f in files:
        by_name[stem(f)].append(f)

    def has_tests(name, depth=0):
        """Does a test class with this name (in the repo) have tests, itself or through its own parent?"""
        if name == "TestCase":
            return True
        for f in by_name.get(name, []):
            if f in body:
                c = code(body[f])
                if MARK.search(c):
                    return True
                m = EXTENDS.search(c)
                if m and depth < 4 and has_tests(m.group(1), depth + 1):
                    return True
        return False

    def module(p):
        m = SRC.search(p)
        return (p[:m.start()], os.path.dirname(p[m.end():])) if m else (os.path.dirname(p), "")

    def birth(p):
        out = git("log", "--follow", "-M70%", "--diff-filter=A", "--format=%H %at", head, "--", p).split()
        return (out[-2], int(out[-1])) if len(out) >= 2 else (None, 0)

    for n in cands:
        t = n["test_path"]
        c = code(body.get(t, ""))
        fix = "A: ITCase name" if n["reason"].startswith("has tests") else None
        if not fix:
            m = EXTENDS.search(c)
            if not (m and has_tests(m.group(1))):
                continue
            fix = "B: inherits its tests"
        m = NAME.match(stem(t))
        if not m:
            rows.append(dict(repo=repo, fix=fix, test_path=t, link="no test name", order="")); continue
        base = m.group("pre") or m.group("suf")
        prods = [p for p in by_name.get(base, []) if not is_test_dir(p)]
        tm = module(t)
        l1 = [p for p in prods if module(p) == tm]
        if l1:
            prod, link = l1[0], "L1"
        elif prods and re.search(r"\b" + re.escape(base) + r"\b", c):
            prod, link = prods[0], "L2"
        else:
            rows.append(dict(repo=repo, fix=fix, test_path=t, link="no class", order="")); continue
        (tc, ta), (cc, ca) = birth(t), birth(prod)
        if not tc or not cc:
            order = "unknown"
        elif tc == cc:
            order = "same_commit"
        elif subprocess.run(["git", "-C", clone, "merge-base", "--is-ancestor", tc, cc]).returncode == 0:
            order = "test_before"
        elif subprocess.run(["git", "-C", clone, "merge-base", "--is-ancestor", cc, tc]).returncode == 0:
            order = "test_after"
        else:
            order = "concurrent"
        uses = ""
        if order == "test_before":
            at_birth = git("show", f"{tc}:{t}") or ""
            uses = bool(re.search(r"\b" + re.escape(base) + r"\b", code(at_birth)))
        rows.append(dict(repo=repo, fix=fix, test_path=t, prod_path=prod, link=link, order=order,
                         gap_days=round((ca - ta) / 86400, 1) if tc and cc else "", uses_class_at_birth=uses))

with open(f"{out}/fix_estimate.csv", "w", newline="") as f:
    w = csv.DictWriter(f, ["repo", "fix", "test_path", "prod_path", "link", "order", "gap_days", "uses_class_at_birth"],
                       extrasaction="ignore")
    w.writeheader(); w.writerows(rows)
print(repo, len(cands), "candidates,", len(rows), "accepted by a fix")

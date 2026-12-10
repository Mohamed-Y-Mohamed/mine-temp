"""Independent check of one repo's tdd-miner report. Uses only git and the report, never tdd-miner code.

For a seeded random sample of pairs (plus every test-first pair the tool trusts), it re-derives with plain git:
  - is_test:   the test file is a real test (test-like name, outside src/main, has @Test / assert / a test base)
  - linked:    the test is named after the class or names it in its code
  - commits:   the commit that first added each file on main (git log --follow), or inside the PR for PR pairs
  - order:     same commit / test before / test after / concurrent, by commit ancestry
and writes one CSV row per checked pair with the tool's answer next to the independent one.

usage: python check_repo.py <clone> <report.xlsx> <out.csv> [pairs_per_repo]
"""
import csv, random, re, subprocess, sys
from functools import lru_cache

import openpyxl

clone, report, out = sys.argv[1:4]
PER_REPO = int(sys.argv[4]) if len(sys.argv) > 4 else 20
repo = clone.rstrip("/").rsplit("/", 1)[-1]


def git(*a):
    return subprocess.run(["git", "-C", clone, *a], capture_output=True, text=True, errors="replace").stdout


def ok(*a):
    return subprocess.run(["git", "-C", clone, *a], capture_output=True).returncode == 0


wb = openpyxl.load_workbook(report, read_only=True)
def table(name):
    it = wb[name].iter_rows(values_only=True)
    head = next(it)
    return [dict(zip(head, r)) for r in it]


pairs = table("pairs")
info = table("run_info")[0] if "run_info" in wb.sheetnames else {}
head = info.get("head_commit") or git("rev-parse", "HEAD").strip()

random.seed(104)
trusted_first = [p for p in pairs if p["order"] == "test_before" and (p["rung"] or 0) >= 1]
rest = [p for p in pairs if p not in trusted_first]
sample = trusted_first + random.sample(rest, min(PER_REPO, len(rest)))

TEST_NAME = re.compile(r"(^Test.+|.+(Test|Tests|TestCase|IT|ITCase|Suite|Spec))\.(java|kt|scala|groovy)$")
TEST_BODY = re.compile(r"@Test\b|@ParameterizedTest|@RepeatedTest|\bassert\w*\s*\(|\bassertThat\b|extends\s+\w*TestCase\b"
                       r"|\bshould\b|\bSpecification\b|\bFunSuite\b|\bAnyFunSuite\b|\bFlatSpec\b|\bWordSpec\b")


def text_at(rev, path):
    return git("show", f"{rev}:{path}")


def is_test(path):
    name = path.rsplit("/", 1)[-1]
    if "/src/main/" in "/" + path or not TEST_NAME.match(name):
        return False
    body = text_at(head, path)
    return bool(TEST_BODY.search(body)) and not re.search(r"\babstract\s+class\s+" + re.escape(name.split(".")[0]) + r"\b", body)


def linked(test_path, prod_path):
    cls = prod_path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    tname = test_path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    if cls in re.sub(r"^Test|(Test|Tests|TestCase|IT|ITCase|Suite|Spec)$", "", tname) or tname.replace("Test", "") == cls:
        return True
    return bool(re.search(r"\b" + re.escape(cls) + r"\b", text_at(head, test_path)))


@lru_cache(None)
def main_add(path):
    """Newest commit that added this file (following renames), i.e. its add after any delete."""
    out = git("log", "--follow", "-M70%", "--diff-filter=A", "--format=%H", head, "--", path).split()
    return out[0] if out else None


def order_of(t, c):
    if not t or not c:
        return "unknown"
    if t == c:
        return "same_commit"
    if ok("merge-base", "--is-ancestor", t, c):
        return "test_before"
    if ok("merge-base", "--is-ancestor", c, t):
        return "test_after"
    return "concurrent"


@lru_cache(None)
def pr_commits(n):
    ref = f"refs/pull/{n}/head"
    if not ok("rev-parse", "--verify", "-q", ref):
        return None
    base = git("merge-base", ref, head).strip()
    lines = git("rev-list", "--reverse", "--topo-order", "--parents", f"{base}..{ref}").split("\n")
    commits = [l.split()[0] for l in lines if l and len(l.split()) <= 2]
    changes = [[l.split("\t") for l in git("show", "--name-status", "-M", "--format=", c).splitlines() if l] for c in commits]
    return commits, changes


def landing_path(main_sha, path):
    """The file's path in the squash commit on main (it may have moved since)."""
    name = path.rsplit("/", 1)[-1]
    hits = [l.split("\t")[-1] for l in git("show", "--name-status", "-M", "--format=", main_sha).splitlines()
            if l[:1] in "AR" and l.split("\t")[-1].rsplit("/", 1)[-1] == name]
    return hits[0] if len(hits) == 1 else path


def pr_birth(n, path, main_sha):
    data = pr_commits(n)
    if not data:
        return None, "PR branch missing"
    commits, changes = data
    current = landing_path(main_sha, path) if main_sha else path
    before = f"{main_sha}^" if main_sha else None
    born = None
    for i in range(len(commits) - 1, -1, -1):
        for parts in changes[i]:
            if parts[-1] != current:
                continue
            if parts[0][:1] == "A":
                born = i
            elif parts[0][:1] == "R":
                if before and ok("cat-file", "-e", f"{before}:{parts[1]}"):
                    return None, "existed before the PR"
                born, current = i, parts[1]
    name = path.rsplit("/", 1)[-1]
    first_same_name = next((j for j in range(len(commits)) for p in changes[j]
                            if p[0][:1] == "A" and p[-1].rsplit("/", 1)[-1] == name), None)
    if born is None:
        return (commits[first_same_name], "") if first_same_name is not None else (None, "not found in PR")
    return commits[born], ""


rows = []
for p in sample:
    t, c = p["test_path"], p["prod_path"]
    src = p.get("history_source") or "main"
    note = ""
    if src == "pr" and str(p.get("unit_of_work_id", "")).startswith("PR#"):
        n = int(str(p["unit_of_work_id"])[3:])
        squash = main_add(t) if main_add(t) == main_add(c) else (main_add(t) or main_add(c))
        tb, why_t = pr_birth(n, t, squash)
        cb, why_c = pr_birth(n, c, squash)
        note = why_t or why_c
        mine = order_of(tb, cb) if tb and cb else "unclear"
        tc, cc = tb, cb
    else:
        tc, cc = main_add(t), main_add(c)
        mine = order_of(tc, cc)
    rows.append({
        "repo": repo, "repo_pairs_total": len(pairs), "test_path": t, "prod_path": c, "history_source": src, "unit_of_work_id": p.get("unit_of_work_id") or "",
        "link_level": p.get("link_level"), "tool_rung": p.get("rung"), "tool_order": p["order"], "check_order": mine,
        "order_agree": mine == p["order"], "test_commit_agree": (tc or "") == (p.get("test_commit") or ""),
        "prod_commit_agree": (cc or "") == (p.get("prod_commit") or ""),
        "is_test": is_test(t), "linked": linked(t, c), "trusted_test_first": p in trusted_first,
        "tool_test_commit": p.get("test_commit"), "check_test_commit": tc or "",
        "tool_prod_commit": p.get("prod_commit"), "check_prod_commit": cc or "", "note": note,
    })

with open(out, "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else ["repo", "repo_pairs_total"])
    w.writeheader()
    w.writerows(rows) if rows else w.writerow({"repo": repo, "repo_pairs_total": 0})
agree = sum(r["order_agree"] for r in rows)
print(f"{repo}: {len(pairs)} pairs, checked {len(rows)}, order agrees {agree}, "
      f"is_test {sum(r['is_test'] for r in rows)}, linked {sum(r['linked'] for r in rows)}")

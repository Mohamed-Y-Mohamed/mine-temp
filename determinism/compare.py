"""Compare two mining runs of the same repo list, repo by repo and sheet by sheet.
usage: python compare.py <old results dir> <new results dir> <repo list> <label> <out.md>
Writes a markdown report: identical repos, repos that differ (which sheet, which columns),
and the headline counts (pairs, test_before, trusted test-first) for both runs."""
import csv, hashlib, os, sys
from collections import Counter

import openpyxl

old, new, listfile, label, out = sys.argv[1:6]
repos = []
for line in open(listfile, encoding="utf-8"):
    line = line.split("#", 1)[0].strip()
    if line:
        repos.append(line.split()[0].rstrip("/").rsplit("/", 1)[-1].removesuffix(".git"))


def norm(v):
    if isinstance(v, float):
        return round(v, 9)
    return v


def sheets(path):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    res = {}
    for ws in wb.worksheets:
        rows = [tuple(norm(c) for c in r) for r in ws.iter_rows(values_only=True)]
        res[ws.title] = rows
    wb.close()
    return res


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def counts(sh):
    rows = sh.get("pairs") or []
    if not rows:
        return Counter()
    cols = list(rows[0])
    c = Counter(pairs=len(rows) - 1)
    for r in rows[1:]:
        d = dict(zip(cols, r))
        c[str(d.get("order"))] += 1
        if d.get("order") == "test_before" and str(d.get("rung")) in ("1", "2"):
            c["trusted_test_first"] += 1
    c["not_pairs"] = max(len(sh.get("not_pairs") or []) - 1, 0)
    return c


same, diff, missing = [], {}, []
col_diffs = Counter()
tot_old, tot_new = Counter(), Counter()
for repo in repos:
    po, pn = f"{old}/{repo}", f"{new}/{repo}"
    ro, rn = os.path.isfile(f"{po}/report.xlsx"), os.path.isfile(f"{pn}/report.xlsx")
    if not ro or not rn:
        missing.append((repo, ro, rn))
        continue
    notes = []
    fo = sorted(f for f in os.listdir(po) if f != "report.xlsx")
    fn = sorted(f for f in os.listdir(pn) if f != "report.xlsx")
    if fo != fn:
        notes.append(f"other files differ: old {fo} new {fn}")
    for f in set(fo) & set(fn):
        if os.path.isfile(f"{po}/{f}") and sha(f"{po}/{f}") != sha(f"{pn}/{f}"):
            notes.append(f"file {f} differs")
    so, sn = sheets(f"{po}/report.xlsx"), sheets(f"{pn}/report.xlsx")
    tot_old.update(counts(so)); tot_new.update(counts(sn))
    if list(so) != list(sn):
        notes.append(f"sheet names differ: {list(so)} vs {list(sn)}")
    for name in set(so) & set(sn):
        a, b = so[name], sn[name]
        if a == b:
            continue
        if sorted(a[1:], key=repr) == sorted(b[1:], key=repr) and a[:1] == b[:1]:
            notes.append(f"{name}: same rows, different order")
            continue
        if len(a) != len(b):
            notes.append(f"{name}: {len(a) - 1} rows vs {len(b) - 1} rows")
            continue
        head = a[0] if a else ()
        cols = Counter()
        for ra, rb in zip(a[1:], b[1:]):
            for i, (x, y) in enumerate(zip(ra, rb)):
                if x != y:
                    cols[head[i] if i < len(head) else i] += 1
        for c, n in cols.items():
            col_diffs[(name, c)] += n
        notes.append(f"{name}: {sum(1 for ra, rb in zip(a[1:], b[1:]) if ra != rb)} rows differ in columns {dict(cols)}")
    if notes:
        diff[repo] = notes
    else:
        same.append(repo)


def runlog(d):
    p = f"{d}/run_log.csv"
    if not os.path.isfile(p):
        return {}
    return {r.get("repo") or r.get("name") or str(i): r for i, r in enumerate(csv.DictReader(open(p, encoding="utf-8")))}


lo, ln = runlog(old), runlog(new)
log_cols = Counter()
for k in set(lo) & set(ln):
    for c in lo[k]:
        if lo[k].get(c) != ln[k].get(c):
            log_cols[c] += 1

with open(out, "w", encoding="utf-8") as f:
    f.write(f"# Determinism check: {label}\n\n")
    f.write(f"- Repos in list: {len(repos)}\n- Identical reports: {len(same)}\n- Reports that differ: {len(diff)}\n")
    f.write(f"- Missing a report in one run: {len(missing)}\n\n")
    f.write("## Headline counts\n\n| count | first run | second run |\n|---|---|---|\n")
    for k in sorted(set(tot_old) | set(tot_new)):
        f.write(f"| {k} | {tot_old.get(k, 0)} | {tot_new.get(k, 0)} |\n")
    if missing:
        f.write("\n## Missing\n\n")
        for r, a, b in missing:
            f.write(f"- {r}: first run {'ok' if a else 'no report'}, second run {'ok' if b else 'no report'}\n")
    if diff:
        f.write("\n## Differences\n\n")
        for r, ns in sorted(diff.items()):
            f.write(f"- **{r}**\n")
            for n in ns:
                f.write(f"  - {n}\n")
        f.write("\n## Cells that differ, by sheet and column\n\n")
        for (s, c), n in col_diffs.most_common():
            f.write(f"- {s} / {c}: {n}\n")
    f.write("\n## run_log.csv columns that differ (per repo)\n\n")
    for c, n in log_cols.most_common():
        f.write(f"- {c}: {n} repos\n")
    if not log_cols:
        f.write("- none\n")
print(open(out).read())

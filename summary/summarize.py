"""Flatten a results folder (one report.xlsx per repo) into small CSV files for analysis.
No author names or emails are in the reports, so none are in these files.
usage: python summarize.py <results dir> <out dir>"""
import csv, os, sys
import openpyxl

res, out = sys.argv[1:3]
os.makedirs(out, exist_ok=True)


def table(wb, name):
    if name not in wb.sheetnames:
        return []
    it = wb[name].iter_rows(values_only=True)
    head = next(it, None)
    return [dict(zip(head, r)) for r in it] if head else []


PAIR = ["repo", "test_path", "prod_path", "link_level", "rung", "order", "test_commit", "prod_commit", "test_created",
        "prod_created", "test_commit_files", "prod_commit_files", "gap_days", "in_merge", "bulk_commit", "move_flag",
        "unit_of_work_id", "history_source", "pr_number", "order_main_only", "rung_main_only"]
EXTRA = ["name_seen_before", "followed_by_name", "test_for_class_at_birth", "class_existed_at_test_birth",
         "restructure_commit", "gap_band", "later_prod_changes", "later_with_test", "later_test_only", "cochange_rate"]
pairs_f = open(f"{out}/all_pairs.csv", "w", newline="")
pw = csv.DictWriter(pairs_f, fieldnames=PAIR + EXTRA, extrasaction="ignore")
pw.writeheader()
profiles, reasons, prs = [], {}, {}
for repo in sorted(os.listdir(res)):
    path = f"{res}/{repo}/report.xlsx"
    if not os.path.isfile(path):
        continue
    wb = openpyxl.load_workbook(path, read_only=True)
    pairs, extras = table(wb, "pairs"), table(wb, "pair_extras")
    ex = {(e["test_path"], e["prod_path"]): e for e in extras}
    for p in pairs:
        row = dict(p)
        row.update({k: v for k, v in ex.get((p["test_path"], p["prod_path"]), {}).items() if k in EXTRA})
        pw.writerow(row)
    prof = (table(wb, "repo_profile") or [{}])[0]
    info = (table(wb, "run_info") or [{}])[0]
    prof.update({"repo": repo, "head_commit": info.get("head_commit"), "pr_refs": info.get("pr_refs"),
                 "n_pairs": len(pairs), "n_not_pairs": 0})
    for n in table(wb, "not_pairs"):
        prof["n_not_pairs"] += 1
        key = (repo, n.get("case"), n.get("reason"))
        reasons[key] = reasons.get(key, 0) + 1
    for x in table(wb, "pr_extras"):
        key = (repo, x.get("landed_as"))
        prs[key] = prs.get(key, 0) + 1
    profiles.append(prof)
pairs_f.close()
with open(f"{out}/repo_profiles.csv", "w", newline="") as f:
    keys = sorted({k for p in profiles for k in p})
    w = csv.DictWriter(f, fieldnames=["repo"] + [k for k in keys if k != "repo"])
    w.writeheader(); w.writerows(profiles)
with open(f"{out}/not_pair_reasons.csv", "w", newline="") as f:
    w = csv.writer(f); w.writerow(["repo", "case", "reason", "count"])
    for (r, c, why), n in sorted(reasons.items()):
        w.writerow([r, c, why, n])
with open(f"{out}/pr_landing.csv", "w", newline="") as f:
    w = csv.writer(f); w.writerow(["repo", "landed_as", "count"])
    for (r, how), n in sorted(prs.items()):
        w.writerow([r, how, n])
print(len(profiles), "repos;", sum(p["n_pairs"] for p in profiles), "pairs")

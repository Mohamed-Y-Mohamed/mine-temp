"""One-off: merge every repo's report.xlsx in a results folder into one workbook. One tab per table,
all repos stacked, 'repo' column first, commit and PR links rebuilt with the same rule as tdd-miner.
An 'overview' tab gives one row per repo.
usage: python merge_reports.py <results dir> <out.xlsx> [repo list file: only these repos]"""
import os, sys
from collections import Counter

import openpyxl
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font, PatternFill

res, out = sys.argv[1:3]
KEEP = {l.strip().rstrip("/").rsplit("/", 1)[-1] for l in open(sys.argv[3]) if l.strip()} if len(sys.argv) > 3 else None
LINK_COLUMNS = {"test_commit", "prod_commit", "main_commit", "pr_head", "restructure_commit", "head_commit", "pr_number"}
LINK_FONT = Font(color="0563C1", underline="single")
BOLD = Font(bold=True)
HEAD_FILL = PatternFill("solid", fgColor="DDE6F0")
EXCEL_ROWS = 1_048_575


def link(col, row, web):
    """Same rule as tdd-miner's report.link: commits found inside a PR open on the PR's page."""
    value = row.get(col)
    if col not in LINK_COLUMNS or value in (None, ""):
        return None
    pr = row.get("pr_number")
    if col == "pr_number":
        return f"{web}/pull/{value}"
    if pr and (col == "pr_head" or (col in ("test_commit", "prod_commit") and row.get("history_source") == "pr")):
        return f"{web}/pull/{pr}/commits/{value}"
    return f"{web}/commit/{value}"


repos = sorted(r for r in os.listdir(res) if os.path.isfile(f"{res}/{r}/report.xlsx") and (KEEP is None or r in KEEP))
tables, columns, rows = [], {}, {}
overview = []
for repo in repos:
    wb = openpyxl.load_workbook(f"{res}/{repo}/report.xlsx", read_only=True)
    counts = {}
    for ws in wb.worksheets:
        it = ws.iter_rows(values_only=True)
        cols = next(it, None)
        if not cols:
            continue
        cols = list(cols)
        name = ws.title
        if name not in columns:
            tables.append(name); columns[name] = cols; rows[name] = []
        else:
            columns[name] += [c for c in cols if c not in columns[name]]
        before = len(rows[name])
        rows[name].extend((repo, dict(zip(cols, r))) for r in it)
        counts[name] = len(rows[name]) - before
    wb.close()
    P = [v for v in rows.get("pairs", [])[-counts.get("pairs", 0):]] if counts.get("pairs") else []
    order = Counter(v.get("order") for _, v in P)
    rung = Counter(str(v.get("rung")) for _, v in P)
    tf = sum(1 for _, v in P if v.get("order") == "test_before" and str(v.get("rung")) in ("1", "2"))
    overview.append([repo, f"https://github.com/apache/{repo}", counts.get("pairs", 0), order.get("same_commit", 0),
                     order.get("test_after", 0), order.get("test_before", 0), order.get("concurrent", 0),
                     rung.get("0", 0), rung.get("1", 0), rung.get("2", 0), tf, counts.get("not_pairs", 0)])

wb = Workbook(write_only=True)


def header(ws, cols):
    cells = []
    for c in cols:
        cell = WriteOnlyCell(ws, value=c); cell.font, cell.fill = BOLD, HEAD_FILL; cells.append(cell)
    ws.append(cells)
    ws.freeze_panes = "B2"


ov = wb.create_sheet("overview")
ov_head = ["repo", "github", "pairs", "same_commit", "test_after", "test_before", "concurrent",
           "rung_0", "rung_1", "rung_2", "trusted_test_first", "not_pairs"]
header(ov, ov_head)
ov.column_dimensions["A"].width = ov.column_dimensions["B"].width = 40
for r in overview:
    g = WriteOnlyCell(ov, value=r[1]); g.hyperlink, g.font = r[1], LINK_FONT
    ov.append([r[0], g] + r[2:])
tot = [WriteOnlyCell(ov, value="TOTAL"), None]
tot[0].font = BOLD
for j, letter in enumerate("CDEFGHIJKL"):
    tot.append(sum(r[j + 2] for r in overview))
ov.append(tot)

for name in tables:
    cols = columns[name]
    head = cols if "repo" in cols else ["repo"] + cols
    data = rows[name]
    for k in range(0, max(len(data), 1), EXCEL_ROWS):
        ws = wb.create_sheet(name if k == 0 else f"{name}_{k // EXCEL_ROWS + 1}"[:31])
        header(ws, head)
        ws.column_dimensions["A"].width = 30
        for repo, vals in data[k:k + EXCEL_ROWS]:
            web = f"https://github.com/apache/{repo}"
            line = []
            for c in head:
                v = repo if c == "repo" and "repo" not in cols else vals.get(c)
                url = link(c, vals, web)
                if url:
                    cell = WriteOnlyCell(ws, value=v); cell.hyperlink, cell.font = url, LINK_FONT; line.append(cell)
                else:
                    line.append(v)
            ws.append(line)
wb.save(out)
print(f"{len(repos)} repos merged into {out}: " + ", ".join(f"{t} {len(rows[t])}" for t in tables))

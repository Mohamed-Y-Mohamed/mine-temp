"""Write one repo's tables: one Excel workbook (a tab per table), optionally CSV files too.
For repos built by test/BuildGitTestRepos.py, commit hashes are shown as the case tags (P01a)
used in the expected files, so the two can be compared by eye."""
import csv, json, re, subprocess
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from .analyse import TABLES

COMMIT_COLUMNS = {"test_commit", "prod_commit", "main_commit", "pr_head"}
LINK_COLUMNS = COMMIT_COLUMNS | {"restructure_commit", "head_commit", "pr_number"}
GITHUB = re.compile(r"^(?:https?://|ssh://git@|git@)github\.com[/:]([^/\s]+)/([^/\s]+?)(?:\.git)?/?$")
LINK_FONT = Font(color="0563C1", underline="single")


def web_url(source, repo_path=None):
    """https://github.com/<owner>/<repo> for a repo on GitHub (from its URL, or a local clone's origin), else None."""
    candidates = [str(source)]
    if repo_path:
        origin = subprocess.run(["git", "-C", str(repo_path), "remote", "get-url", "origin"],
                                capture_output=True, text=True)
        candidates.append(origin.stdout.strip())
    for text in candidates:
        m = GITHUB.match(text.strip())
        if m:
            return f"https://github.com/{m.group(1)}/{m.group(2)}"
    return None


def link(col, row, web):
    """Web address for a commit or PR cell: commits found inside a PR open on the PR's own page."""
    value = row.get(col)
    if not web or col not in LINK_COLUMNS or value in (None, ""):
        return None
    pr = row.get("pr_number")
    if col == "pr_number":
        return f"{web}/pull/{value}"
    if pr and (col == "pr_head" or (col in ("test_commit", "prod_commit") and row.get("history_source") == "pr")):
        return f"{web}/pull/{pr}/commits/{value}"
    return f"{web}/commit/{value}"


def load_tags(repo_path):
    """SHA -> case tag, if the repo has a manifest next to it (artificial test repos only)."""
    manifest = Path(repo_path).parent / f"{Path(repo_path).name}.manifest.json"
    if not manifest.exists():
        return {}
    return {sha: tag for tag, sha in json.loads(manifest.read_text())["commits"].items()}


def tidy(col, value, tags):
    if col in COMMIT_COLUMNS:
        return tags.get(value, value)
    if col == "case":
        tag = tags.get(value, "")
        return re.sub(r"[a-z]+$", "", tag)
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return "" if value is None else value


def rows_of(result, table, tags):
    columns = TABLES[table]
    return columns, [[tidy(c, row.get(c, ""), tags) for c in columns] for row in result[table]]


def write(out_dir, result, tags, csv_too=False, web=None):
    """`web` (the repo's GitHub address) turns commit and PR cells into links; CSV files get *_url columns."""
    out_dir.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    wb.remove(wb.active)
    for table in TABLES:
        columns, rows = rows_of(result, table, tags)
        links = [[link(c, row, web) for c in columns] for row in result[table]] if web else None
        ws = wb.create_sheet(table)
        ws.append(columns)
        for i, row in enumerate(rows):
            ws.append(row)
            for j, url in enumerate(links[i] if links else ()):
                if url:
                    cell = ws.cell(row=i + 2, column=j + 1)
                    cell.hyperlink, cell.font = url, LINK_FONT
        for cell in ws[1]:
            cell.font = Font(bold=True)
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        for i, col in enumerate(columns, 1):
            longest = max([len(str(col))] + [len(str(r[i - 1])) for r in rows[:200]])
            ws.column_dimensions[get_column_letter(i)].width = min(60, longest + 2)
        if csv_too:
            linked = [j for j, c in enumerate(columns) if web and c in LINK_COLUMNS]
            with open(out_dir / f"{table}.csv", "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(columns + [f"{columns[j]}_url" for j in linked])
                for i, row in enumerate(rows):
                    w.writerow(row + [links[i][j] or "" for j in linked])
    wb.save(out_dir / "report.xlsx")

"""Mine every repo listed in a text file.

    python mine.py repos.txt

repos.txt: one GitHub URL or local folder per line, optionally followed by a commit to pin; # starts a comment.
Each repo is cloned with its pull-request branches, mined, saved to results/<repo>/report.xlsx, then deleted.
Repos already in results/ are skipped, so a stopped run carries on where it left off. To redo one, delete its folder.

Optional:
--out DIR   where to save results (default: results)
--jobs N    repos mined at once (default 2; use 1 on a slow machine)
--csv       also write each table as a CSV file next to report.xlsx
"""
import argparse, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
from tddminer.runner import run  # noqa: E402

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Mine Git history for test-first evidence.")
    ap.add_argument("list", help="text file with one repo URL or path per line")
    ap.add_argument("--out", default="results")
    ap.add_argument("--jobs", type=int, default=2, help="repos mined at once (default 2)")
    ap.add_argument("--csv", action="store_true", help="also write each table as a CSV file")
    a = ap.parse_args()
    run(a.list, a.out, a.csv, jobs=a.jobs)

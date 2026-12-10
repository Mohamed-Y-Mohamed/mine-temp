"""Run the miner on the artificial repos from test/BuildGitTestRepos.py and compare with expected/*.csv.

    python tests/check_fixture.py <build dir> <expected dir>

Closed world: the pair set must match exactly. Every expected value except '*' must match.
Commit columns in the expected files hold case tags (P01a); the build's manifest maps them to SHAs.
"""
import csv, json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from tddminer.analyse import analyse  # noqa: E402

COMMITS = {"test_commit", "prod_commit", "main_commit", "pr_head"}
NUMBERS = {"gap_days", "squash_share", "test_commit_files", "prod_commit_files", "commits", "merges",
           "n_roots", "n_pr_commits", "n_merge_commits_dropped", "pr_number", "rung", "rung_main_only"}


def same(col, want, got, tags):
    if col in COMMITS:
        return tags.get(want, want) == got
    if col in NUMBERS and want != "" and got != "":
        return float(want) == float(got)
    return want == str(got).lower() if isinstance(got, bool) else want == str(got)


def compare(table, expected, got, key, tags, out):
    want = {tuple(r[k] for k in key): r for r in expected}
    have = {tuple(str(r[k]) for k in key): r for r in got}
    for k in want.keys() - have.keys():
        out.append(f"{table}: missing {k}")
    for k in have.keys() - want.keys():
        out.append(f"{table}: unexpected {k}")
    checked = 0
    for k in want.keys() & have.keys():
        for col, w in want[k].items():
            if w == "*" or col in key or col not in have[k]:
                continue
            checked += 1
            if not same(col, w, have[k][col], tags):
                g = have[k][col]
                inv = {v: t for t, v in tags.items()}
                out.append(f"{table} {k[-1].rsplit('/', 1)[-1]}: {col} expected {w}, got {inv.get(g, g)}")
    return checked


def main(build, expected):
    failures, checked = 0, 0
    for exp_dir in sorted(Path(expected).iterdir()):
        if not exp_dir.is_dir():
            continue
        repo = exp_dir.name
        tags = json.loads((Path(build) / f"{repo}.manifest.json").read_text())["commits"]
        result = analyse(Path(build) / repo, repo)
        problems = []
        for table, key in (("pairs", ("test_path", "prod_path")), ("repo_profile", ("repo",)),
                           ("pr_map", ("pr_number",))):
            f = exp_dir / f"{table}.csv"
            if f.exists():
                checked += compare(table, list(csv.DictReader(f.open())), result[table], key, tags, problems)
        failures += len(problems)
        print(f"{repo}: {len(result['pairs'])} pairs, {'OK' if not problems else f'{len(problems)} problem(s)'}")
        for p in problems:
            print("   ", p)
    print(f"\n{checked} expected values checked, {failures} problem(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:3]))

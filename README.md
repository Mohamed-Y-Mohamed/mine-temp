# tdd-miner

Mines Git history for test-first evidence: for each test and the class it tests, which was committed first, how far that order can be trusted, and how often they change together afterwards.

Needs Python 3.10+, Git and `pip install -r requirements.txt` (openpyxl).

## Run

```
python mine.py repos.txt
```

That is all. Results go to `results/<repo>/report.xlsx`, and `results/run_log.csv` logs each repo.

- `repos.txt`: one GitHub URL or local folder per line, optionally followed by a commit to pin. `#` starts a comment.
- Each repo is cloned with its pull-request branches, mined, saved and deleted. Two repos run at once.
- Repos already in `results/` are skipped, so a stopped run carries on. To redo a repo, delete its folder.
- A failed PR fetch is retried 3 times; if it still fails the repo is mined without PRs and `run_info` says so.

Lists included:
- `repos.txt`: our 3 repos
- `repos-31.txt`: the 31 repos mined so far, same pinned commits (re-run them with this version)
- `repos-201.txt`: 201 more Apache JVM repos, the 67 with most GitHub stars in each size band (small, mid, large)
- `local.txt`: the four test repos from `test/BuildGitTestRepos.py` (edit the paths to where you built them)

Optional: `--out DIR` (results folder), `--jobs N` (repos at once, default 2), `--csv` (also write each tab as CSV).

Speed: each cloned repo gets a git commit-graph (much faster ancestry checks), and the CPU cores are shared between the repos running at once, so one big repo alone (e.g. `--jobs 1`) uses every core. A repo with tens of thousands of PRs (doris: 60,936) takes about 45 minutes on 4 cores. Each PR's commits are read once, so a PR with thousands of commits no longer slows every pair in it (hertzbeat: 48 minutes down to 1).

## Output: one report.xlsx per repo

The first four tabs have the columns of the expected files in `test/expected/`, plus `test_created` and `prod_created` in `pairs` (UTC date and time of each add commit, next to its hash). For repos built by `test/BuildGitTestRepos.py`, commits show as case tags (`P01a`); real repos show commit hashes. For repos on GitHub (from the URL in the list, or a local clone's `origin`), commit and PR cells are links: a commit on main opens `…/commit/<hash>`, a commit found inside a PR opens `…/pull/<n>/commits/<hash>`, and a PR number opens the PR. With `--csv`, each linked column gets a `<column>_url` column instead.

- `pairs`: order, link level, rung, add commits and when they were made, commit sizes, flags
- `not_pairs`: rejected tests, tests with no class, classes with no test, each with a reason
- `repo_profile`: commits, merges, squash share, SVN origin, age, runtime
- `pr_map`: each PR's head, its commits, and the main commit it landed as
- `pair_extras`: per pair
  - `name_seen_before`: a file with this name existed before and could not be followed (a likely move Git missed)
  - `followed_by_name`: an add was joined to an earlier same-named file with mostly the same code (a move or copy Git missed)
  - `test_for_class_at_birth`: when first added, the test was named after the class (by the name the class had when it was added) or named it in code
  - `class_existed_at_test_birth`: for test-first pairs, the class was already declared in production code (nested, or in another file) when the test was added
  - `restructure_commit`: an add commit of 50+ files, 80%+ of them new or moved in (for information; does not change the rung)
  - `gap_band`: same commit, 1 day, 30 days, 1 year, over 1 year
  - co-change after creation
- `pr_extras`: how each PR landed (merged, squashed, same content, not landed)
- `run_info`: the exact commit analysed, and whether PR refs were fetched

**order:** `test_before` / `same_commit` / `test_after` / `concurrent`, by commit ancestry.
**link_level:** L1 same module, package and name. L2 test imports or mentions the class. L3 only class with that name.
**rung:** 0 can't judge: same commit, parallel branches, bulk, import, name seen before, an L3 link, or a test-first test that was not about its class when added or whose class already existed. 1 ordered but not tied together, or a move. 2 ordered within one PR or JIRA issue of the project.

## Rules

- Add commits follow renames and restart after a delete. Merges count only if they alone created the file.
- An added `.java`/`.scala`/`.kt`/`.groovy` file is also followed back to a same-named file that existed just before it (in the parent commit) when 80%+ of their code lines match: moves Git does not report as renames.
- Tests: `.java .scala .kt .groovy` outside `src/main`, named like `FooTest`/`TestFoo`/`FooIT`/`FooSuite`, not abstract, with a test annotation, assertion, or a Spock/ScalaTest base class.
- JIRA keys count only for the project's own keys (the ones its messages use most), so `TODO-4` or `SHA-256` is not an issue.
- Squashes are found by a `(#n)` title, or by the PR's diff matching a main commit.
- Inside a squashed PR, each file is looked up by the path it had when it landed on main (not today's path), and its first add in the PR's own commits gives the order (`history_source = pr`). A file renamed inside the PR from a file that already existed before the PR was not created there, so the pair keeps the main-branch order. A file moved inside the PR as a delete + add (or in a merge commit) is dated from its first add.
- No author names or e-mails are read.

## Check

```
python test/BuildGitTestRepos.py --out build
python tests/check_fixture.py build test/expected
```

## Limits

- A class moved, renamed and rewritten in one commit looks new.
- A test that uses its class only through a factory or interface, and is not named after it, counts as not written for it.
- Code copied from another repo counts as created when it arrives.
- `not_pairs` lists only files at HEAD, so old paths from before a rename never appear.
- Big repos with many PRs take much longer (PR branches are fetched and matched).
- The rung ladder is a working definition until the group agrees one.

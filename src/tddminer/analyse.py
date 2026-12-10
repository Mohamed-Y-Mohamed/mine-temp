import time

from .detect import classify, JVM
from .git import Git
from .history import History
from .link import link
from .pairs import build
from .profile import profile
from .prs import PullRequests

PAIR_COLUMNS = ["repo", "test_path", "prod_path", "link_level", "rung", "order", "test_commit", "test_created",
                "prod_commit", "prod_created",
                "test_commit_files", "prod_commit_files", "gap_days", "in_merge", "bulk_commit", "move_flag",
                "unit_of_work_id", "history_source", "pr_number", "order_main_only", "rung_main_only"]
NOT_PAIR_COLUMNS = ["test_path", "prod_path", "case", "reason"]
PROFILE_COLUMNS = ["repo", "commits", "merges", "squash_share", "svn_origin", "n_roots", "median_files_per_commit",
                   "median_lines_per_commit", "age_years", "runtime_s"]
PR_COLUMNS = ["repo", "main_commit", "pr_number", "pr_head", "n_pr_commits", "n_merge_commits_dropped",
              "fetched", "error"]
# Our additions, kept apart so the four tables above have exactly the shape of the expected files
PAIR_EXTRA_COLUMNS = ["test_path", "prod_path", "name_seen_before", "followed_by_name",
                      "test_for_class_at_birth", "class_existed_at_test_birth", "restructure_commit", "gap_band",
                      "later_prod_changes", "later_with_test", "later_test_only", "cochange_rate"]
PR_EXTRA_COLUMNS = ["pr_number", "landed_as"]
RUN_COLUMNS = ["repo", "head_commit", "pr_refs"]
TABLES = {"pairs": PAIR_COLUMNS, "not_pairs": NOT_PAIR_COLUMNS, "repo_profile": PROFILE_COLUMNS,
          "pr_map": PR_COLUMNS, "pair_extras": PAIR_EXTRA_COLUMNS, "pr_extras": PR_EXTRA_COLUMNS,
          "run_info": RUN_COLUMNS}


def analyse(path, repo, pr_refs="not fetched", workers=1):
    """Everything for one repo, as lists of row dicts keyed like the CSV columns above.
    `workers`: how many git processes may run side by side for the heavy steps."""
    start = time.time()
    git = Git(path)
    history = History(git, workers)
    files = git.read_files("HEAD", [p for p in history.head_files if p.endswith(JVM)])
    tests, prods, rejected = classify(files, [p for p in history.head_files if not p.endswith(JVM)])
    links, unlinked = link(tests, prods)
    prs = PullRequests(git, history, workers)
    pairs, cochange, flags = build(repo, git, history, links, prs)

    def added_in(path):
        c = history.add_commit(path)[0]
        return c.sha if c else ""

    linked = {p.path for _, p, _ in links}
    not_pairs = ([{"test_path": p, "prod_path": "", "case": added_in(p), "reason": r} for p, r in rejected]
                 + [{"test_path": t.path, "prod_path": "", "case": added_in(t.path), "reason": r} for t, r in unlinked]
                 + [{"test_path": "", "prod_path": p.path, "case": added_in(p.path), "reason": "no test linked"}
                    for p in prods if p.path not in linked])
    extras = [{**c, **f} for c, f in zip(cochange, flags)]
    prof = profile(repo, git, history, prs, time.time() - start, workers)
    return {"pairs": pairs, "not_pairs": not_pairs, "repo_profile": [prof],
            "pr_map": [{"repo": repo, **row} for row in prs.rows],
            "pair_extras": extras, "pr_extras": prs.rows,
            "run_info": [{"repo": repo, "head_commit": prof["head_commit"], "pr_refs": pr_refs}]}

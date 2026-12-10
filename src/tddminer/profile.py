from statistics import median


def profile(repo, git, history, prs, runtime_s, workers=1):
    commits = history.commits
    plain = [c for c in commits if not c.is_merge]
    lines = {}
    numstat = git.log_commits([c.sha for c in plain], ["--numstat", "--format=%x1e%H"], workers=workers)
    for block in numstat.split("\x1e")[1:]:
        sha, *rows = block.strip("\n").splitlines()
        lines[sha] = sum(int(a) + int(d) for a, d, *_ in (r.split("\t") for r in rows if r) if a.isdigit() and d.isdigit())
    times = [c.time for c in commits]
    return {"repo": repo, "commits": len(commits), "merges": sum(c.is_merge for c in commits),
            "squash_share": round(len(prs.squash_commits) / len(commits), 3) if commits else 0,
            "svn_origin": any("git-svn-id:" in c.message for c in commits),
            "n_roots": sum(not c.parents for c in commits),
            "median_files_per_commit": median(c.n_files for c in plain) if plain else 0,
            "median_lines_per_commit": median(lines.values()) if lines else 0,
            "age_years": round((max(times) - min(times)) / (365.25 * 86400), 2) if times else 0,
            "runtime_s": round(runtime_s, 1), "head_commit": commits[-1].sha if commits else ""}

# Runs

- `run/result-30.txt`: first 30 repos of the seed-104 Java sample (`samples/java_sample_n30_seed104.*`).
- `run/result-250.txt`: 250-repo seed-104 Java sample (`samples/java_sample_n250_seed104.*`). The samples are nested: the 30 are the first 30 of the 250.
- Samples made with the group's `repo_selection/sample_repositories.py` on the 6 Dec 2026 snapshot (`20261206T172304Z`), seed 104.
- Each repo is pinned to the last main-branch commit before 2026-12-06T17:24:02Z (see `SNAPSHOT` in `.github/workflows/mine.yml`).
- Pushing a list into `run/` starts a run; results download from the run page as an artifact named after the list (`result-30`, `result-250`).

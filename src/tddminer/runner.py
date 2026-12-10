"""Clone each repo in a list (with its GitHub PR branches), analyse it, save its report, delete the clone.
A repo whose results already exist is skipped, so a stopped run picks up where it left off.
With jobs > 1, that many repos are mined at once, each in its own process and temporary clone."""
import csv, os, shutil, stat, subprocess, tempfile, time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

from .analyse import analyse
from .report import load_tags, web_url, write


def read_list(path):
    """One repo per line: a URL or local path, optionally followed by the commit to analyse."""
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            source, *pin = line.split()
            yield source, (pin[0] if pin else None)


def repo_name(source):
    return Path(source.rstrip("/")).name.removesuffix(".git")


def _remove(path):
    def unlock(func, p, _):        # Windows keeps Git's pack files read-only
        os.chmod(p, stat.S_IWRITE)
        func(p)
    shutil.rmtree(path, onerror=unlock)


def git(*args):
    r = subprocess.run(["git", *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip())


def fetch_pull_refs(path, tries=3, wait=10):
    """Fetch GitHub PR branches, retrying network hiccups. Says what happened, for run_info."""
    for attempt in range(1, tries + 1):
        try:
            git("-C", str(path), "fetch", "--quiet", "origin", "+refs/pull/*/head:refs/pull/*/head")
            return "fetched"
        except RuntimeError as e:
            error = next((l for l in str(e).splitlines() if l.strip()), "unknown error")
            print(f"      PR refs not fetched (try {attempt}/{tries}): {error}")
            if attempt < tries:
                time.sleep(wait * attempt)
    return f"failed: {error}"


def mine_one(source, pin, target, csv_too, workdir, workers=1):
    """Clone, analyse and save one repo. Returns its run_log row."""
    name = repo_name(source)
    local = Path(source).is_dir()
    tmp = None if local else Path(tempfile.mkdtemp(prefix="mine-", dir=workdir))
    path = Path(source) if local else tmp / name
    start = time.time()
    try:
        if not local:
            print(f"clone {name}", flush=True)
            git("clone", "--quiet", "--no-checkout", source, str(path))
        pr_refs = "not fetched (local folder)" if local else fetch_pull_refs(path)
        if pin:
            git("-C", str(path), "reset", "--quiet", "--soft", pin)
        if not local:   # Git's index of the commit graph: makes the many merge-base and rev-list calls far faster
            git("-C", str(path), "commit-graph", "write", "--reachable")
        print(f"mine  {name}", flush=True)
        write(Path(target), analyse(path, name, pr_refs, workers), load_tags(path) if local else {}, csv_too,
              web_url(source, path))
        print(f"done  {name} ({time.time() - start:.0f}s)", flush=True)
        return [name, source, pin or "", "ok", round(time.time() - start, 1), ""]
    except Exception as e:
        print(f"FAIL  {name}: {e}", flush=True)
        return [name, source, pin or "", "failed", round(time.time() - start, 1), str(e)]
    finally:
        if tmp:
            _remove(tmp)


def run(list_file, out="results", csv_too=False, workdir=None, jobs=2):
    out = Path(out)
    log = out / "run_log.csv"
    out.mkdir(parents=True, exist_ok=True)
    todo = []
    for source, pin in read_list(list_file):
        target = out / repo_name(source)
        if (target / "report.xlsx").exists():
            print(f"skip  {repo_name(source)} (already done; delete its folder to redo it)")
            continue
        todo.append((source, pin, str(target), csv_too, workdir))
    # CPU threads are shared out between the repos running at once (a single repo gets them all)
    workers = max(1, (os.cpu_count() or 2) // max(1, min(jobs, len(todo))))
    todo = [(*args, workers) for args in todo]
    new_log = not log.exists()
    with open(log, "a", newline="", encoding="utf-8") as f:
        logger = csv.writer(f)
        if new_log:
            logger.writerow(["repo", "source", "commit", "status", "seconds", "error"])
        if jobs <= 1:
            for args in todo:
                logger.writerow(mine_one(*args))
                f.flush()
            return
        with ProcessPoolExecutor(max_workers=jobs) as pool:
            for done in as_completed([pool.submit(mine_one, *args) for args in todo]):
                logger.writerow(done.result())
                f.flush()

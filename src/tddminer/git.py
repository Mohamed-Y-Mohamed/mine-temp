import subprocess
from concurrent.futures import ThreadPoolExecutor


class Git:
    def __init__(self, path):
        self.path = str(path)

    def _cmd(self, args):
        return ["git", "-C", self.path, "-c", "core.quotepath=false", *args]

    def run(self, *args, input=None):
        r = subprocess.run(self._cmd(args), input=input, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        if r.returncode != 0:
            raise RuntimeError(f"git {' '.join(args[:2])} failed: {r.stderr.strip()}")
        return r.stdout

    def ok(self, *args):
        return subprocess.run(self._cmd(args), capture_output=True).returncode == 0

    def pipe(self, first, second):
        """`git <first> | git <second>`, streamed between the two processes so big output never sits in memory."""
        producer = subprocess.Popen(self._cmd(first), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        r = subprocess.run(self._cmd(second), stdin=producer.stdout, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        producer.stdout.close()
        producer.wait()
        return r.stdout

    def log_commits(self, shas, args, then=None, workers=1):
        """`git log <args>` for exactly these commits (optionally piped into `git <then>`), split into
        `workers` chunks run side by side. Returns the outputs joined; the order of commits is not kept."""
        chunks = [shas[i::workers] for i in range(workers)] if workers > 1 else [shas]
        def one(chunk):
            log = subprocess.Popen(self._cmd(["log", "--no-walk=unsorted", "--stdin", *args]),
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            log.stdin.write("".join(f"{s}\n" for s in chunk).encode())
            log.stdin.close()                     # git reads every commit before it prints anything
            if then:
                out = subprocess.run(self._cmd(then), stdin=log.stdout, capture_output=True).stdout
            else:
                out = log.stdout.read()
            log.stdout.close()
            log.wait()
            return out.decode("utf-8", "replace")
        chunks = [c for c in chunks if c]
        if len(chunks) <= 1:
            return "".join(one(c) for c in chunks)
        with ThreadPoolExecutor(len(chunks)) as pool:
            return "".join(pool.map(one, chunks))

    def is_ancestor(self, a, b):
        return a == b or self.ok("merge-base", "--is-ancestor", a, b)

    def read_files(self, rev, paths):
        """Contents of many files at one revision, in a single git call."""
        texts = self.read_specs([f"{rev}:{p}" for p in paths])
        return {p: texts[f"{rev}:{p}"] for p in paths if f"{rev}:{p}" in texts}

    def read_specs(self, specs):
        """Contents of many `<rev>:<path>` blobs in a single git call; missing ones are left out."""
        specs = list(specs)
        request = "".join(f"{s}\n" for s in specs).encode()
        out = subprocess.run(self._cmd(["cat-file", "--batch"]), input=request, capture_output=True).stdout
        files, i = {}, 0
        for s in specs:
            end = out.index(b"\n", i)
            header = out[i:end].split()
            if header[-1] == b"missing" or header[1] != b"blob":
                i = end + 1 + (0 if header[-1] == b"missing" else int(header[2]) + 1)
                continue
            size = int(header[2])
            files[s] = out[end + 1:end + 1 + size].decode("utf-8", "replace")
            i = end + 2 + size
        return files

"""Which files are tests, which are production code, and what each one declares and mentions."""
import re
from dataclasses import dataclass, field

JVM = (".java", ".scala", ".kt", ".groovy")
TEST_NAME = re.compile(r"^(?:Test(?P<pre>[A-Z]\w*)|(?P<suf>[A-Z]\w*?)(?:Tests?|TestCase|IT|Suite))$")
SRC_SET = re.compile(r"(?:^|/)src/(?P<set>[^/]+)/(?:java|scala|kotlin|groovy)/")
NOISE = re.compile(r'"""[\s\S]*?"""|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|/\*[\s\S]*?\*/|//[^\n]*')
TEST_MARKER = re.compile(r"@(?:Test|ParameterizedTest|RepeatedTest|TestFactory|TestTemplate)\b"
                         r"|\bextends\s+(?:[\w.]+\.)?(?:Specification|Any\w*Spec|\w*(?:Flat|Fun|Word|Free|Feature|Prop)Spec(?:Like)?)\b")
ASSERTION = re.compile(r"\b(?:assert\w*|verify|fail)\s*\(|\bassert\s+[^\s(=]")
PACKAGE = re.compile(r"^\s*package\s+([\w.]+)", re.M)
IMPORT = re.compile(r"^\s*import\s+(?:static\s+)?([\w.]+?)(?:\.([*_])|\.\{([^}]*)\})?\s*;?\s*$", re.M)
IDENT = re.compile(r"\b[A-Za-z_]\w*\b")


@dataclass
class Source:
    path: str
    name: str            # class name taken from the file name
    package: str
    module: str          # path before src/, "" at the root, None outside the src/<set>/<lang> layout
    src_set: str | None
    imports: set = field(default_factory=set)     # (package, Name)
    wildcards: set = field(default_factory=set)   # packages imported with * or _
    mentions: set = field(default_factory=set)    # identifiers used in code

    @property
    def target(self):
        m = TEST_NAME.match(self.name)
        return (m.group("pre") or m.group("suf")) if m else None


def strip_noise(text):
    """Code without comments and string contents, so a name in a comment is not a reference."""
    return NOISE.sub(lambda m: " " if m.group()[0] == "/" else '""', text)


def parse(path, text):
    code = strip_noise(text)
    name = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    m = SRC_SET.search(path)
    pkg = PACKAGE.search(code)
    src = Source(path, name, pkg.group(1) if pkg else "",
                 (path[:m.start()].lstrip("/") if m else None), m.group("set") if m else None)
    for base, star, group in IMPORT.findall(code):
        if star:
            src.wildcards.add(base)
        elif group:
            src.imports.update((base, n.strip().split("=>")[0].strip()) for n in group.split(","))
        else:
            pkg_part, _, cls = base.rpartition(".")
            src.imports.add((pkg_part, cls))
    src.mentions = set(IDENT.findall(IMPORT.sub("", code)))
    return src, code


def is_test(src, code):
    if src.src_set == "main" or not src.target:
        return False
    if re.search(rf"\babstract\s+class\s+{re.escape(src.name)}\b", code):
        return False
    return bool(TEST_MARKER.search(code) or ASSERTION.search(code))


def is_production(src):
    if src.src_set is not None:
        return src.src_set == "main"
    return not ({"test", "tests"} & set(src.path.lower().split("/")[:-1]))


def rejection(src, code):
    """Why a test-looking file is not counted as a test, or None if it is not test-looking."""
    named = bool(src.target)
    has_tests = bool(TEST_MARKER.search(code) or ASSERTION.search(code))
    if src.src_set == "main":
        return "named like a test but in src/main, so production code" if named and has_tests else None
    if named and re.search(rf"\babstract\s+class\s+{re.escape(src.name)}\b", code):
        return "abstract test base, not a test"
    if named and not has_tests:
        return "no test annotation or assertion in code"
    if not named and has_tests and not is_production(src):
        return "has tests, but its name matches no test rule"
    return None


def classify(files, other_paths=()):
    """Split {path: text} into tests and production code, and list test-looking files that were rejected."""
    tests, prods, rejected = [], [], []
    for path, text in files.items():
        src, code = parse(path, text)
        if is_test(src, code):
            tests.append(src)
            continue
        if is_production(src):
            prods.append(src)
        reason = rejection(src, code)
        if reason:
            rejected.append((path, reason))
    for path in other_paths:
        stem = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        if TEST_NAME.match(stem) and not path.endswith(JVM):
            rejected.append((path, "named like a test but not a JVM source file"))
    return tests, prods, rejected

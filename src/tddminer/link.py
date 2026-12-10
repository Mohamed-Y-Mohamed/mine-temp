"""Link each test to the one production class it tests, using the best rule that holds.

L1  same module, same package, the test's name minus Test/Tests/IT/Suite (or a Test prefix)
L2  the test imports or mentions the class, and its name starts with the class name
L3  the test's target name matches exactly one production class in the repo
"""
from collections import defaultdict


def _referenced(test, prod):
    if (prod.package, prod.name) in test.imports:
        return True
    in_scope = prod.package in test.wildcards or prod.package == test.package
    return in_scope and prod.name in test.mentions


def link(tests, prods):
    """(links, unlinked): links are (test, prod, level); unlinked are (test, reason)."""
    by_name = defaultdict(list)
    for p in prods:
        by_name[p.name].append(p)
    links, unlinked = [], []
    for t in tests:
        target = t.target
        l1 = [p for p in by_name[target]
              if t.module is not None and p.module == t.module and p.package == t.package]
        if len(l1) == 1:
            links.append((t, l1[0], "L1"))
            continue
        l2 = [p for p in prods if target.startswith(p.name) and _referenced(t, p)]
        if l2:
            best = max(len(p.name) for p in l2)
            l2 = [p for p in l2 if len(p.name) == best]
            if len(l2) > 1:
                l2 = [p for p in l2 if p.module == t.module] or l2
            if len(l2) == 1:
                links.append((t, l2[0], "L2"))
                continue
        if len(by_name[target]) == 1:
            links.append((t, by_name[target][0], "L3"))
        else:
            unlinked.append((t, f"{len(by_name[target])} classes named {target}, none in the same package"
                             if by_name[target] else f"no production class {target} found"))
    return links, unlinked

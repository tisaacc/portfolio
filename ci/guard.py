"""Ratchet against the base branch. Run the base branch's copy of this file: it reads the proposed
tree only as data, so a change cannot loosen the rules that judge it.

    guard.py BASE_DIR HEAD_DIR     GUARD_APPROVED=1 accepts what a maintainer has labelled
    guard.py --self-test

It fails when a change edits a guardrail file or adds a way of switching a check off anywhere it was not
before. There is no baseline file to raise: the base branch is the baseline."""
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

PROTECTED = re.compile(r"^(\.github/|ci/|\.claude/settings\.json$)|(^|/)conftest\.py$")
SELF = "ci/guard.py"
CODE = re.compile(r"(\.(py|sh|ya?ml|toml|ini|cfg)|(^|/)[^./]+)$")
SUPPRESSIONS = {
    "noqa": r"#\s*(ruff:\s*)?noqa\b",
    "type-ignore": r"#\s*type:\s*ignore\b",
    "audit-ignore": r"zizmor:\s*ignore|--ignore-vuln|^\s*ignore:",
    "skipped-test": r"pytest\.mark\.(skip|skipif|xfail)\b|pytest\.(skip|importorskip|xfail)\(|"
                    r"unittest\.skip|skipTest\(|\bSkipTest\b|\bexpectedFailure\b",
    "deselected-test": r"--deselect\b|--ignore(-glob)?=|-k\s+['\"]?not\b|\b(collect_ignore|testpaths|"
                       r"norecursedirs|addopts)\b",
    "ignored-failure": r"\|\|\s*(true\b|:)|continue-on-error",
    "conditional-step": r"^\s*(- )?if:",
}


def tree(root):
    """Every file of a checkout or an exported tree, as text."""
    root = Path(root)
    if (root / ".git").exists():
        out = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "-co", "--exclude-standard"],
                             check=True, capture_output=True).stdout
        names = [n.decode("utf-8", "surrogateescape") for n in out.split(b"\0") if n]
    else:
        names = [p.relative_to(root).as_posix() for p in root.rglob("*")
                 if (p.is_file() or p.is_symlink()) and ".git" not in p.parts]
    files = {}
    for name in names:
        path = root / name
        if path.is_symlink():  # the link itself, never what it points at
            files[name] = "symlink:" + os.readlink(path)
        elif path.is_file():
            files[name] = path.read_bytes().decode("utf-8", "replace")
    return files


def suppressions(files):
    """Every way a check is switched off, by where it is: the file and the line, not a total, so that
    removing one elsewhere buys nothing."""
    found = Counter()
    for name, text in files.items():
        if not CODE.search(name) or name == SELF:
            continue
        for key, pattern in SUPPRESSIONS.items():
            for match in re.finditer(pattern, text, re.M):
                start = text.rfind("\n", 0, match.start() + 1) + 1
                end = text.find("\n", match.end())
                found[name, key, text[start:end if end >= 0 else len(text)].strip()] += 1
    return found


def problems(base, head):
    found = [f"guardrail file changed: {name}" for name in sorted(set(base) | set(head))
             if PROTECTED.search(name) and base.get(name) != head.get(name)]
    found += [f"new {key} in {name}: {line}"
              for name, key, line in sorted(suppressions(head) - suppressions(base))]
    return found


def self_test():
    base = {"ci/guard.py": "x", "ci/run.sh": "pytest\n", "src/a.py": "x = 1  # noqa\n",
            "tests/test_a.py": "def test_a(): pass\n",
            ".github/workflows/ci.yml": "run: ci/run.sh\n"}
    assert not problems(base, base), "canary: an unchanged tree was rejected"
    assert not problems(base, {**base, "src/b.py": "y = 2\n"}), "canary: a clean new module was rejected"
    bad = {
        "a suppression in a new module": {"src/b.py": "y = 2  # noqa: E501\n"},
        "a suppression swapped for another": {"src/a.py": "x = 1\n", "src/b.py": "y = 2  # noqa\n"},
        "a suppression moved to another line": {"src/a.py": "x = 1\nz = 3  # noqa\n"},
        "a skipped test in a nested folder": {"tests/deep/test_b.py": "@unittest.skip('later')\ndef t(): pass\n"},
        "a deselected test": {"pyproject.toml": "addopts = \"-k 'not forge'\"\n"},
        "an edited rule": {"ci/run.sh": "true\n"},
        "an edited tool hook": {".claude/settings.json": "{}"},
        "a removed workflow": {".github/workflows/ci.yml": None},
        "a conftest that hides tests": {"tests/conftest.py": "x = 1\n"},
    }
    for what, change in bad.items():
        head = {name: text for name, text in {**base, **change}.items() if text is not None}
        assert problems(base, head), f"canary not rejected: {what}"


def main(argv):
    self_test()
    if argv == ["--self-test"]:
        print("ok")
        return 0
    base, head = (tree(a) for a in argv)
    if SELF not in base:
        print("ok: the base has no guard yet")
        return 0
    found = problems(base, head)
    print("\n".join(found) or "ok")
    if found and os.environ.get("GUARD_APPROVED"):
        print("accepted: a maintainer labelled this change")
        return 0
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

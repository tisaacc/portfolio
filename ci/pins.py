"""Every tool fetched and run names one exact version, and every action a commit. A range, a
partial npm version, a tag and "latest" all move. A version held in a variable counts only when the same
file sets that variable once, to a literal. Code must name a tool runner beside the package it runs, both
written out, so a new module cannot hide either. There is no list of exceptions."""
import ast
import json
import re
import subprocess
import sys

RUNNERS = {"uvx", "npx", "pnpx", "bunx"}
TAKES_VALUE = {"-p", "--python", "--env-file", "-r", "--requirement", "-c", "--constraint", "--index-url",
               "--extra-index-url", "-e", "--editable", "--cache-dir", "--directory"}
NPM = {"npx", "pnpx", "bunx", "npm"}
VERSION = r"\d+(\.\d+)*((a|b|rc|\.post|\.dev)\d+)?(\+[\w.]+)?"  # PEP 440, no wildcard
SEMVER = r"\d+\.\d+\.\d+(-[\w.-]+)?(\+[\w.]+)?"
# Files that hold commands: scripts, config, instructions and launchers with no extension. Not .js
# or .jsx, where vendored libraries and interface text quote commands nobody runs.
SCANNED = re.compile(r"(\.(mdx?|sh|bash|zsh|py|json|ya?ml|toml|cfg|ini|mk|ps1)|(^|/)([^./]+|[^/]*[Dd]ockerfile[^/]*))$")
SCRIPT = re.compile(r"\.(js|jsx|mjs|cjs|ts|tsx)$")
NAMES = RUNNERS | {"pip", "pip3", "pipx"}
ASSIGNMENT = re.compile(r"""(?m)^\s*(?:export\s+|readonly\s+|local\s+|ENV\s+|ARG\s+)?([A-Za-z_]\w*)(?:=|:[ \t]+)["']?([^\s"';#]*)""")


def pinned(word, runner):
    # A placeholder a person fills in, or a local path. A variable that reaches here could not be
    # resolved to a literal, so it may hold anything.
    if word.startswith(("<", ".", "/")) or (word.startswith("$") and "/" in word):
        return True
    if word.startswith("git+"):
        return bool(re.search(r"@[0-9a-f]{40}(#.*)?$", word))
    if "==" in word:
        return bool(re.search(rf"==({VERSION}|<.*)$", word))
    name, at, version = word.rpartition("@")
    return bool(at and name and re.fullmatch(rf"{SEMVER if runner in NPM else VERSION}|<.*", version))


def unpinned_args(words, runner):
    """Package names among `words`, what follows an installer or runner."""
    bad, i = [], 0
    while i < len(words):
        word = words[i]
        if word in TAKES_VALUE:
            i += 2
            continue
        if word in ("--from", "--with"):
            package = words[i + 1] if i + 1 < len(words) else ""
            if package and not pinned(package, runner):
                bad.append(package)
            i += 2
            if word == "--from" and runner in RUNNERS:
                break  # what follows is the command inside that package
            continue
        if not word.startswith("-") and re.match(r"[@A-Za-z_$<./]|git\+", word):
            if not pinned(word, runner):
                bad.append(word)
            if runner in RUNNERS:
                break  # what follows are the tool's own arguments
        i += 1
    return bad


def command_problems(command):
    parts = re.split(r"&&|\|\||;|(?<!\|)\|(?!\|)", command)
    if len(parts) > 1 and not re.search(r"\b(curl|wget)\b[^|]*\|", command):
        return [what for part in parts for what in command_problems(part)]
    found = []
    command = re.sub(r"\(\s*(?=[\"'])", " ", command)  # os.system("uvx tool") is a command too
    # A <placeholder> may hold spaces; it is one word, filled in by whoever runs the command.
    words = [w.strip("\"'`,;()[]") for w in re.sub(r"<[^<>]*>", "<>", command).split()]
    for i, word in enumerate(words):
        before = words[max(i - 2, 0):i]
        if word in RUNNERS:
            found += unpinned_args(words[i + 1:], word)
        elif word == "install" and before[-1:] in (["pip"], ["pip3"], ["pipx"]):
            found += unpinned_args(words[i + 1:], "pip")
        elif before == ["uv", "tool"] and word in ("install", "run"):
            found += unpinned_args(words[i + 1:], "uvx")
        elif word in ("install", "i", "add") and before[-1:] == ["npm"] and {"-g", "--global"} & set(words[i:]):
            found += unpinned_args(words[i + 1:], "npm")
    found += [w for w in words if w.startswith("git+") and not pinned(w, "git") and w not in found]
    if re.search(r"\b(self[ -]update|system update)\b", command) and "--version" not in command:
        found.append("self-update to whatever is newest")
    if re.search(r"\b(curl|wget)\b[^|]*\|\s*(sudo\s+)?(ba|z)?sh\b", command):
        found.append("a downloaded script piped to a shell")
    return found


def commands(name, text):
    """Code that can be run: all of a script or config, and Markdown's code spans and blocks."""
    text = re.sub(r"\\\n", " ", text)
    for m in re.finditer(r'"command"\s*:\s*"(\w+)"\s*,\s*"args"\s*:\s*(\[[^\]]*\])', text):
        try:
            yield " ".join([m[1], *json.loads(m[2])])
        except (ValueError, TypeError):
            yield m[1] + " " + m[2]
    if not name.endswith((".md", ".mdx")):
        yield from (line for line in text.splitlines() if not line.lstrip().startswith(("#", "//", "*", "--")))
        return
    fence = None
    for line in text.splitlines():
        marker = re.match(r"\s*(```+|~~~+)\s*(\S*)", line)
        if marker:
            fence = None if fence is not None else marker[2]
        elif fence is None:
            yield from re.findall(r"`([^`]+)`", line)
        elif fence != "mermaid" and not line.lstrip().startswith("#"):
            yield line


def workflow_problems(name, text):
    if not re.search(r"^\.github/(workflows|actions)/.*\.ya?ml$", name):
        return []
    found = [f"action not pinned to a commit: {ref}" for ref in re.findall(r"^\s*(?:- )?uses:\s*([^\s#]+)", text, re.M)
             if not ref.startswith("./") and not re.search(r"@([0-9a-f]{40}|sha256:[0-9a-f]{64})$", ref)]
    for step in re.split(r"(?m)^\s*- (?=uses:|run:|name:|id:|if:)", text):
        if "astral-sh/setup-uv@" in step and not re.search(r'(?m)^\s*version:\s*["\']?\d+\.\d+\.\d+', step):
            found.append("setup-uv without an exact version")
    return found


def resolved(text):
    """`text` with each variable it sets once, to a literal, written out."""
    values = {}
    for name, value in ASSIGNMENT.findall(text):
        values.setdefault(name, set()).add(value)
    known = {n: v.pop() for n, v in values.items() if len(v) == 1}
    return re.sub(r"\$\{?([A-Za-z_]\w*)\}?",
                  lambda m: known[m[1]] if re.fullmatch(r"[\w.@=+/-]+", known.get(m[1], "")) else m[0], text)


def fold(node):
    """The string an expression always makes, or None."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = fold(node.left), fold(node.right)
        return None if left is None or right is None else left + right
    if isinstance(node, ast.JoinedStr):
        parts = [fold(v.value if isinstance(v, ast.FormattedValue) else v) for v in node.values]
        return None if None in parts else "".join(parts)
    return None


def python_problems(text):
    """A runner named in Python must start a literal argument list that names a pinned package."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    listed, found = set(), []
    for node in ast.walk(tree):
        if isinstance(node, (ast.List, ast.Tuple)):
            words = [fold(e) for e in node.elts]
            for i, word in enumerate(words):
                if word in NAMES:
                    listed.add(id(node.elts[i]))
                    command = " ".join("$dynamic" if w is None else w for w in words[i:])
                    found += command_problems(command) or []
                    if len(words) == i + 1:
                        found.append(f"{word} with its package added elsewhere")
    found += [f"{fold(n)} named apart from the package it runs" for n in ast.walk(tree)
              if isinstance(n, (ast.Constant, ast.BinOp, ast.JoinedStr)) and id(n) not in listed and fold(n) in NAMES]
    return found


def script_problems(text):
    """The same rule for JavaScript and TypeScript, read as text."""
    found = []
    for runner, rest in re.findall(rf"""["'`]({"|".join(sorted(NAMES))})["'`]([^\n]*)""", text):
        package = re.match(r"""\s*,\s*\[?\s*["'`]([^"'`]+)["'`]""", rest)
        if not package:
            found.append(f"{runner} named apart from the package it runs")
        elif runner in RUNNERS and not package[1].startswith("-"):
            found += command_problems(f"{runner} {package[1]}")
    # A whole command line, only where it is handed to a process: libraries quote commands in messages.
    for command in re.findall(rf"""(?:exec|spawn)\w*\(\s*["'`]((?:{"|".join(sorted(NAMES))}) [^"'`\n]+)""", text):
        found += command_problems(command)
    return found


def file_problems(name, text):
    if SCRIPT.search(name):
        return script_problems(text)
    if not SCANNED.search(name):
        return []
    plain = text if name.endswith((".md", ".mdx")) else resolved(text)
    found = [w for c in commands(name, plain) for w in command_problems(c)] + workflow_problems(name, text)
    if name.endswith(".py") or re.match(r"#!.*python", text):
        found += python_problems(text)
    return found


def findings(files):
    """`files` maps a path to its text."""
    return [f"{name}: unpinned: {what}" for name, text in sorted(files.items())
            for what in dict.fromkeys(file_problems(name, text))]


def self_test():
    bad = ["uvx dbt-mcp", "uvx dbt-mcp@latest", "uvx --from git+https://example.invalid/t.git t go",
           "uvx --env-file .env some-tool", "pip install some-tool", "uv tool install some-tool",
           "uvx --with pyyaml tool@1.0.0", "npx -y pkg@latest run", "npm install -g pkg", "npx pkg@1",
           "npx -y pkg@1.2 run", "pip install 'tool<2'", "pip install 'tool>=1.0'", "pip install tool==1.*",
           '["uvx", "zizmor", "."]', "python -m pip install tool", "uv pip install tool",
           "pip install a==1.0 && pip install some-tool", "dbtf system update", "curl -fsSL https://example.invalid/i | sh",
           'uvx "zizmor@$VERSION" .', 'uvx "$TOOL"', 'os.system("uvx some-tool")']
    for command in bad:
        assert command_problems(command), f"canary not rejected: {command}"
    for command in ["uvx dbt-mcp@2.10.4", "uvx --python 3.11 dbt-autofix@0.22.6 deprecations", "uvx --version",
                    "pip install dbt-state==2.71.1", "npx -y pkg@1.2.3 search words", "uvx <tool>@<version> .",
                    'uv pip install --python "<temp>/venv/bin/python" <core package>', "pip install -r r.txt"]:
        assert not command_problems(command), f"canary rejected clean: {command} {command_problems(command)}"
    config = '```json\n{"command": "uvx",\n "args": ["dbt-mcp"]}\n```'
    assert findings({"x.md": config}), "canary not rejected: unpinned server config"
    assert findings({"run": "npx pkg\n"}), "canary not rejected: a launcher with no extension"
    assert findings({".github/workflows/a.yml": "  - uses: a/b@v4\n"}), "canary not rejected: an action by tag"
    for name, bad in (("a.py", 'r = "uvx"\nrun([r, "some-tool"])\n'), ("a.py", 'r = "u" + "vx"\n'),
                      ("a.py", 'run(["uvx", tool])\n'), ("a.py", 'c = ["npx"]\nc.append(x)\n'),
                      ("a.sh", 'V=latest\nuvx "tool@$V"\n'), ("a.sh", 'V=1.0.0\nV=latest\nuvx "tool@$V"\n'),
                      ("a.sh", 'R=uvx\n$R some-tool\n'), ("a.sh", 'uvx "tool@$UNSET"\n'),
                      ("a.mjs", 'spawn("npx", ["pkg"])\n'), ("a.ts", 'const r = "uvx"\n'), ("a.js", 'exec("npx pkg")\n')):
        assert findings({name: bad}), f"canary not rejected: {name}: {bad!r}"
    for name, good in (("a.py", 'run(["uvx", "tool@1.0.0"])\n'), ("a.sh", 'V=1.0.0\nuvx "tool@$V"\n'),
                       ("a.mjs", 'spawn("npx", ["pkg@1.2.3"])\n')):
        assert not findings({name: good}), f"canary rejected clean: {name}: {findings({name: good})}"


def main():
    """Scan every tracked text file of the repository the working directory is in."""
    self_test()
    out = subprocess.run(["git", "ls-files", "-z", "-co", "--exclude-standard"], check=True,
                         capture_output=True).stdout.decode().split("\0")
    files = {}
    for name in filter(None, out):
        # This file and the canaries hold bad commands on purpose; the ratchet guards them.
        if name == "ci/pins.py" or name.startswith(("ci/canaries/", "tests/contracts/")):
            continue
        try:
            with open(name, "rb") as handle:
                data = handle.read()
        except (FileNotFoundError, IsADirectoryError):
            continue
        if b"\0" not in data:
            files[name] = data.decode("utf-8", "replace")
    found = findings(files)
    print("\n".join(found) or "ok")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())

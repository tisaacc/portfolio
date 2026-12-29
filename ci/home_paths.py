"""No tracked file names a folder in someone's home: it publishes the account name and the path
exists on one machine only. Notebooks are scanned as stored, outputs included. A path assembled from
pieces still shows: Python is also read after joining constant strings, and shell (scripts, workflows,
notebook `!` lines) after writing in the variables the same file sets."""
import ast
import json
import re
import subprocess
import sys

HOME_PATH = re.compile(r"(?:(?<![\w.-])/(?:Users|home)/|\b[A-Za-z]:(?:\\{1,2}|/)Users(?:\\{1,2}|/))[\w.-]+")
SHELL = re.compile(r"\.(sh|bash|zsh|ya?ml)$")
# NAME=value, NAME+=value, and a YAML `NAME: value`.
ASSIGNMENT = re.compile(r"""(?<![\w$-])([A-Za-z_]\w*)(\+?=|:[ \t]+)((?:"[^"\n]*"|'[^'\n]*'|[^\s"';&|()])*)""")
VARIABLE = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))")


def unquoted(word):
    return word.replace('"', "").replace("'", "")


def fold(node, names):
    """The string an expression always makes, or None."""
    if isinstance(node, ast.Name):
        return names.get(node.id)
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Div)):
        left, right = fold(node.left, names), fold(node.right, names)
        if left is None or right is None:
            return None
        return left + ("/" if isinstance(node.op, ast.Div) else "") + right
    if isinstance(node, ast.JoinedStr):
        parts = [fold(v.value if isinstance(v, ast.FormattedValue) else v, names) for v in node.values]
        return None if None in parts else "".join(parts)
    if isinstance(node, ast.Call) and node.args:
        called = ast.unparse(node.func)
        parts = [fold(a, names) for a in node.args]
        if None not in parts and called.split(".")[-1] in ("join", "Path", "PurePath", "joinpath"):
            return "/".join(parts)
    return None


def assembled(source):
    """-> lines of expressions that build a home path out of pieces."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    names = {}
    for node in ast.walk(tree):  # outer statements come first, so a name can build on an earlier one
        if isinstance(node, ast.Assign) and (value := fold(node.value, names)) is not None:
            names.update({t.id: value for t in node.targets if isinstance(t, ast.Name)})
    return [n.lineno for n in ast.walk(tree)
            if isinstance(n, (ast.Constant, ast.BinOp, ast.JoinedStr, ast.Call))
            and HOME_PATH.search(fold(n, names) or "")]


def expanded(source):
    """-> lines of shell that name a home folder once variables are written in and quotes removed."""
    # shortcut: command substitutions and variables set in another file are not followed; run the
    # scripts instead if paths are ever built that way.
    values, lines = {}, []
    for number, line in enumerate(source.splitlines(), 1):
        for command in re.split(r";|&&|\|\|", line):
            written = VARIABLE.sub(lambda m: values.get(m[1] or m[2], m[0]), command)
            if HOME_PATH.search(unquoted(written)):
                lines.append(number)
            for key, operator, value in ASSIGNMENT.findall(written):
                values[key] = (values.get(key, "") if operator == "+=" else "") + unquoted(value)
    return lines


def found(name, text):
    """-> what is wrong in one file."""
    lines = [f"{name}:{text.count(chr(10), 0, m.start()) + 1}" for m in HOME_PATH.finditer(text)]
    if name.endswith(".py"):
        lines += [f"{name}:{n}" for n in assembled(text)]
    if SHELL.search(name) or re.match(r"#!.*\b(ba|z)?sh\b", text):
        lines += [f"{name}:{n}" for n in expanded(text)]
    if name.endswith(".ipynb"):
        for number, cell in enumerate(json.loads(text).get("cells", []), 1):
            if cell.get("cell_type") == "code":
                source = "".join(cell["source"]) if isinstance(cell["source"], list) else cell["source"]
                magic = re.match(r"%%(ba|z)?sh\b", source)
                shell = source if magic else "\n".join(re.findall(r"(?m)^\s*!(.*)$", source))
                lines += [f"{name}: cell {number}" for _ in expanded(shell)[:1]]
                source = re.sub(r"(?m)^(\s*)[%!].*$", r"\1pass", source)  # notebook magics are not Python
                lines += [f"{name}: cell {number}" for _ in assembled(source)[:1]]
    return [f"{where}: absolute home-folder path" for where in dict.fromkeys(lines)]


def self_test():
    # Split so that this file does not match itself.
    for name, bad in (("a.py", "read_csv('/Us" "ers/someone/d.csv')"), ("a.txt", "/ho" "me/someone/x"),
                      ("a.txt", "C:\\\\Us" "ers\\\\someone\\\\x"), ("a.txt", "D:/Us" "ers/someone/x"),
                      ("a.py", "open('/Us' + 'ers/someone/d.csv')"),
                      ("a.py", "open(os.path.join('/ho' + 'me', 'someone', 'x'))"),
                      ("a.py", "root = '/Us' + 'ers'\nwho = 'someone'\nopen(os.path.join(root, who, 'x'))"),
                      ("n.ipynb", json.dumps({"cells": [{"cell_type": "code", "source": [
                          "%matplotlib inline\n", "read_csv('/Us' 'ers/someone/d.csv')"]}]})),
                      ("a.sh", "root=/Us" "ers\nwho=someone\ncat \"$root/$who/d.csv\""),
                      ("a.sh", "a=/Us; b=${a}ers; cat $b/someone/d.csv"),
                      ("a.sh", "p=/ho" "me\np+=/someone\ncat $p"),
                      ("a.yml", "env:\n  ROOT: /Us" "ers\nrun: cat $ROOT/someone/d.csv"),
                      ("n.ipynb", json.dumps({"cells": [{"cell_type": "code", "source": [
                          "%%bash\n", "r=/Us" "ers\n", "cat $r/someone/d.csv"]}]})),
                      ("n.ipynb", json.dumps({"cells": [{"cell_type": "code", "source": [
                          "!cat /Us''ers/someone/d.csv"]}]}))):
        assert found(name, bad), f"canary not rejected: {bad}"
    for name, good in (("a.py", "read_csv('movies.csv')  # https://example.com/home/page"),
                       ("a.sh", 'root=/tmp\nwho=someone\ncat "$root/$who" "$HOME/d.csv"')):
        assert not found(name, good), f"canary rejected clean: {good}"


def main():
    self_test()
    names = subprocess.run(["git", "ls-files", "-z", "-co", "--exclude-standard"], check=True,
                           capture_output=True).stdout.split(b"\0")
    problems = []
    for name in filter(None, names):
        if name == b"ci/home_paths.py":  # its canaries are home paths; the ratchet guards it
            continue
        try:
            with open(name, "rb") as handle:
                text = handle.read().decode("utf-8", "replace")
        except (FileNotFoundError, IsADirectoryError):
            continue
        problems += found(name.decode(), text)
    print("\n".join(problems) or "ok")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

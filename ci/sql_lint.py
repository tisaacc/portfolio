"""Static rules for the SQL Server scripts. No server, licence or data is needed.

    sql_lint.py RULE      RULE is one of:
      kinds            every tracked file is of a kind something checks
      dropped-column   no statement drops or names a column the script already dropped
      new-column       no statement names a column before the script adds it, or in the batch that adds
                       it (SQL Server error 207)
      split-trimmed    every part cut at a delimiter is trimmed before it is stored
      batch-start      a WITH follows a `;`, and CREATE VIEW and its like open their batch"""
import re
import subprocess
import sys

# Suffixes a script may have; the scripts here end in "in SQL" and have none.
SQL = re.compile(r"(\.(t?sql|psql)| in SQL)$", re.I)
OTHER = re.compile(r"(^ci/|^\.github/|(^|/)\.gitignore$|\.(py|ipynb|md|ya?ml|sh|json|toml)$)")
TOKEN = re.compile(r"(--[^\n]*)|(/\*.*?\*/)|('(?:[^']|'')*')|(\[[^\]]*\]|\"[^\"]*\")|([#@]{0,2}\w+)|(\n)|(\S)", re.S)
STARTS = {"select", "update", "alter", "insert", "delete", "create", "drop", "with", "declare", "exec", "merge"}


def batches(text):
    """-> [[statement]] where a statement is a list of lower-cased tokens. A statement starts at `;` or
    at a line that begins with a statement keyword; a batch ends at GO."""
    result, batch, words, fresh = [], [], [], True
    for comment, block, string, quoted, word, newline, other in TOKEN.findall(text):
        if comment or block:
            continue
        if newline:
            fresh = True
            continue
        token = string or (quoted[1:-1].lower() if quoted else (word or other).lower())
        # A DROP or ADD on its own line belongs to the ALTER TABLE above it.
        boundary = fresh and word.lower() in STARTS and not (word.lower() == "drop" and words[:2] == ["alter", "table"]
                                                             and not {"add", "drop"} & set(words))
        # The SELECT on its own line under INSERT INTO is what gets stored.
        boundary = boundary and not (word.lower() == "select" and words[:1] == ["insert"]
                                     and not {"select", "values"} & set(words))
        fresh = False
        if token == "go":
            batch.append(words)
            result.append(batch)
            batch, words = [], []
        elif token == ";" or boundary:
            batch.append(words)
            words = [] if token == ";" else [token]
        else:
            words.append(token)
    result.append([*batch, words])
    return [[s for s in batch if s] for batch in result]


def altered(statement):
    """-> (table, "add" or "drop", columns) for an ALTER TABLE statement, else None."""
    if statement[:2] != ["alter", "table"]:
        return None
    for at, word in enumerate(statement):
        if word in ("add", "drop"):
            table = statement[at - 1]
            rest = statement[at + 1:]
            if word == "drop":
                if rest[:1] != ["column"]:
                    return None
                rest = rest[1:]
                if rest[:2] == ["if", "exists"]:
                    rest = rest[2:]
                return table, "drop", [w for w in rest if w != ","]
            if rest[:1] == ["constraint"]:
                return None
            columns, depth, first = [], 0, True
            for token in rest:
                depth += {"(": 1, ")": -1}.get(token, 0)
                if first and token != "column":
                    columns.append(token)
                    first = False
                if token == "," and not depth:
                    first = True
            return table, "add", columns
    return None


def dropped_column(text):
    found, gone = [], set()
    for statement in (s for batch in batches(text) for s in batch):
        change = altered(statement)
        if change:
            table, kind, columns = change
            for column in columns:
                if kind == "add":
                    gone.discard((table, column))
                elif (table, column) in gone:
                    found.append(f"{column} is dropped from {table} twice")
                else:
                    gone.add((table, column))
        else:
            found += [f"{column} is named after it was dropped from {table}"
                      for table, column in sorted(gone) if table in statement and column in statement]
    return found


def new_column(text):
    """A column the script adds is not there before its ALTER TABLE, nor visible to the rest of that
    batch. Within the batch any use of the name counts: a CTE reads it without naming the table."""
    found, earlier, dropped = [], [], set()
    for batch in batches(text):
        added = set()
        for statement in batch:
            change = altered(statement)
            if change and change[1] == "add":
                table = change[0]
                for column in change[2]:
                    if (table, column) not in dropped and any(table in s and column in s for s in earlier):
                        found.append(f"{column} is named before it is added to {table}")
                    added.add(column)
            else:
                found += [f"{column} is named in the batch that adds it; put GO after the ALTER TABLE"
                          for column in sorted(added) if column in statement]
                if change:
                    dropped |= {(change[0], column) for column in change[2]}
            earlier.append(statement)
    return found


def split_trimmed(text):
    """PARSENAME(REPLACE(x, ',', '.'), n) and SUBSTRING(x, CHARINDEX(..) + 1, ..) keep the space that
    follows a delimiter. Which PARSENAME part comes first depends on the data, so every part is trimmed."""
    found = []
    for statement in (s for batch in batches(text) for s in batch if s[0] in ("update", "insert")):
        stack = []
        for at, token in enumerate(statement):
            if token == "(":
                stack.append((statement[at - 1], at))
            elif token == ")" and stack:
                name, start = stack.pop()
                inside = statement[start + 1:at]
                cut = name == "parsename" or name == "substring" and "charindex" in inside and "+" in inside
                if cut and not any(outer in ("trim", "ltrim") for outer, _ in stack):
                    found.append(f"a part cut at a delimiter is stored untrimmed: {name} ( {' '.join(inside)} )")
    return found


def opens_cte(rest):
    """Whether the tokens after WITH read `name [(columns)] AS (`, which a table hint does not."""
    after = rest[1:]
    if after[:1] == ["("]:
        after = after[after.index(")") + 1:] if ")" in after else []
    return after[:2] == ["as", "("]


def batch_start(text):
    """SQL Server refuses to compile a WITH after an unterminated statement, and a CREATE VIEW,
    PROCEDURE, FUNCTION, TRIGGER or SCHEMA that is not the first statement of its batch."""
    words = [string or (quoted[1:-1] if quoted else word or other).lower()
             for comment, block, string, quoted, word, newline, other in TOKEN.findall(text)
             if not (comment or block or newline)]
    found = []
    for at, word in enumerate(words):
        before, rest = words[at - 1] if at else "go", words[at + 1:]
        if word == "with" and before not in (";", "go", "as") and opens_cte(rest):
            found.append(f"WITH {rest[0]} follows a statement with no `;`")
        elif word in ("create", "alter") and before != "or":
            kind = rest[2:3] if rest[:2] == ["or", "alter"] else rest[:1]
            if before != "go" and kind and kind[0] in ("view", "procedure", "proc", "function", "trigger", "schema"):
                found.append(f"{word.upper()} {kind[0].upper()} does not open its batch; put GO before it")
    return found


RULES = {"dropped-column": dropped_column, "new-column": new_column, "split-trimmed": split_trimmed,
         "batch-start": batch_start}

# (rule, a script it must reject, the same script put right)
ADD = "alter table t add c int\n"
CANARIES = [
    ("dropped-column", "alter table t drop column a, b\nalter table t drop column b\n",
     "alter table t drop column a, b\n"),
    ("dropped-column", "alter table db.dbo.t\nDROP COLUMN a\n\nalter table t\nDROP COLUMN a\n", "alter table t\nDROP COLUMN a\n"),
    ("dropped-column", "alter table db.dbo.t drop column a\nupdate t\nset a = 1\n",
     "alter table db.dbo.t drop column a\nalter table t add a int\nGO\nupdate t\nset a = 1\n"),
    ("new-column", ADD + "update t\nset c = 1\n", ADD + "GO\nupdate t\nset c = 1\n"),
    ("new-column", "alter table t add b int, c int; update t set c = 1;", "alter table t add b int, c int\nGO\nupdate t set c = 1"),
    ("new-column", ADD + ";with x as (\n select * from t\n)\nselect c from x\n",
     ADD + "GO\n;with x as (\n select * from t\n)\nselect c from x\n"),
    ("new-column", "select c from t\n" + ADD, "select d from t\n" + ADD),
    # Only the second part is stored, so no higher part number gives the cut away.
    ("split-trimmed", "update t set b = parsename(replace(x, ',', '.'), 1)",
     "update t set b = ltrim(parsename(replace(x, ',', '.'), 1))"),
    ("split-trimmed", "insert into u (b)\nselect parsename(replace(x, ',', '.'), 1) from t",
     "insert into u (b)\nselect trim(parsename(replace(x, ',', '.'), 1)) from t"),
    ("split-trimmed", "update t set b = substring(x, charindex(',', x) + 1, len(x))",
     "update t set b = trim(substring(x, charindex(',', x) + 1, len(x)))"),
    ("batch-start", "select 1\nwith x (a) as (select 1) select a from x", "select 1\n;with x (a) as (select 1) select a from x"),
    ("batch-start", "select 1\ncreate view v as select 1 a", "select 1\nGO\ncreate or alter view v as select 1 a"),
]


def self_test():
    for rule, bad, good in CANARIES:
        assert RULES[rule](bad), f"canary not rejected by {rule}: {bad!r}"
        assert not RULES[rule](good), f"canary rejected clean by {rule}: {good!r}"
    assert not SQL.search("data.csv") and not OTHER.search("data.csv"), "canary: an unknown kind was accepted"
    assert all(SQL.search(n) for n in ("q.sql", "a/q.tsql", "Cleaning in SQL")), "canary: a script was not seen"


def main(argv):
    self_test()
    if len(argv) != 1 or argv[0] not in ("kinds", *RULES):
        raise SystemExit(__doc__)
    names = subprocess.run(["git", "ls-files", "-z", "-co", "--exclude-standard"], check=True,
                           capture_output=True).stdout.decode().split("\0")
    found = []
    for name in filter(None, names):
        if argv[0] == "kinds":
            if not (SQL.search(name) or OTHER.search(name)):
                found.append(f"{name}: nothing checks this kind of file; teach ci/sql_lint.py what it is")
        elif SQL.search(name):
            with open(name, encoding="utf-8-sig", errors="replace") as handle:
                found += [f"{name}: {what}" for what in RULES[argv[0]](handle.read())]
    print("\n".join(found) or "ok")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

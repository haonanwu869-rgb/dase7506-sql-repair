"""Use observed row counts and column permutations to allocate public checks."""

from collections import Counter
from itertools import permutations
import re

from sqlglot import exp

from .repair_sql import bare, canonical


def row_domain(tree):
    """SQL domain for row-preserving projections with no grouping or alias dependencies."""
    if (
        not isinstance(tree, exp.Select)
        or tree.find(exp.Subquery)
        or tree.args.get("with")
        or tree.args.get("group")
        or tree.args.get("having")
        or tree.args.get("qualify")
        or any(not isinstance(bare(e), (exp.Column, exp.Star)) for e in tree.expressions)
    ):
        return None
    aliases = {e.alias.lower() for e in tree.expressions if e.alias}
    for key in ("where", "limit", "offset"):
        clause = tree.args.get(key)
        if clause and any(
            not c.table and c.name.lower() in aliases for c in clause.find_all(exp.Column)
        ):
            return None
    args = [tree.args.get("from"), *tree.args.get("joins", []), tree.args.get("where")]
    # Limit and offset interact with DISTINCT before SQLite counts final rows.
    if tree.args.get("limit") or tree.args.get("offset"):
        return None
    return tuple(canonical(a) if a is not None else "" for a in args)


def reordered(tree, feedback, example, ordered):
    if (
        not isinstance(tree, exp.Select)
        or not 2 <= len(tree.expressions) <= 5
        or feedback["row_count"] != example["row_count"]
        or not example["row_count"]
        or feedback["truncated"]
        or example["truncated"]
        or feedback["matches_example"]
        or len(feedback["columns"]) != len(example["columns"])
        or len(feedback["columns"]) != len(tree.expressions)
    ):
        return None
    rows, target = feedback["rows"], list(map(tuple, example["rows"]))
    for perm in permutations(range(len(tree.expressions))):
        values = [tuple(r[i] for i in perm) for r in rows]
        if (values == target) if ordered else (Counter(values) == Counter(target)):
            q = tree.copy()
            q.set("expressions", [tree.expressions[i].copy() for i in perm])
            return q
    return None


class Counts:
    def __init__(self, target):
        self.target = target
        self.known_plain = {}
        self.lower = {}
        self.domains = {}
        self.invalid_cols = set()
        self.invalid_shapes = {}

    def references(self, key, tree):
        if key not in self.invalid_shapes:
            refs = set()
            if (
                isinstance(tree, exp.Select)
                and not tree.find(exp.Subquery)
                and not tree.args.get("with")
                and len(list(tree.find_all(exp.Select))) == 1
            ):
                scope = tuple(
                    sorted(
                        (t.name.lower(), t.alias_or_name.lower()) for t in tree.find_all(exp.Table)
                    )
                )
                aliases = {x.alias.casefold() for x in tree.expressions if x.alias}
                refs = {
                    (scope, (c.table + "." if c.table else "") + c.name.casefold())
                    for c in tree.find_all(exp.Column)
                    if not c.is_star
                    and not c.this.args.get("quoted")
                    and (c.table or c.name.casefold() not in aliases)
                }
                refs = {(s, r.lower()) for s, r in refs}
            self.invalid_shapes[key] = refs
        return self.invalid_shapes[key]

    def domain(self, key, tree):
        if key not in self.domains:
            self.domains[key] = row_domain(tree)
        return self.domains[key]

    def record(self, key, tree, feedback):
        if not feedback["ok"]:
            detail = (feedback.get("error") or {}).get("message", "")
            bad = re.match(r"(?:no such column|ambiguous column name):\s*([\w.]+)$", detail, re.I)
            if bad:
                self.invalid_cols.update(
                    (s, r) for s, r in self.references(key, tree) if r == bad[1].lower()
                )
            return
        domain = self.domain(key, tree)
        if domain is None:
            return
        n = feedback["row_count"]
        self.lower[domain] = max(self.lower.get(domain, 0), n)
        if not tree.args.get("distinct"):
            self.known_plain[domain] = n

    def impossible(self, key, tree):
        if self.invalid_cols and self.invalid_cols & self.references(key, tree):
            return True
        domain = self.domain(key, tree)
        if domain is None:
            return False
        raw = self.known_plain.get(domain)
        if tree.args.get("distinct"):
            return raw is not None and raw < self.target
        return (raw is not None and raw != self.target) or self.lower.get(domain, 0) > self.target

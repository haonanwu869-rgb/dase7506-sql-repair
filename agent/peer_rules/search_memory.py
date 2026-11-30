"""Transfer sampled spellings and avoid redundant checks after repeated public failures."""

from collections import Counter

from sqlglot import exp

from .repair_sql import canonical


def family(tree):
    q = tree.copy()
    for node in list(q.find_all(exp.Collate, exp.Lower, exp.Upper)):
        if isinstance(node, exp.Collate) and node.expression.name.upper() != "NOCASE":
            continue
        if node.find_ancestor(exp.Where, exp.Having) and isinstance(
            node.this, (exp.Column, exp.Literal)
        ):
            node.replace(node.this.copy())
    for node in q.find_all(exp.Literal):
        if node.is_string:
            node.set("this", node.this.casefold())
    return canonical(q)


def transfer_value(tree, catalog, table, column, old, new):
    if old == new:
        return None
    changes = []
    for select in tree.find_all(exp.Select):
        where = select.args.get("where")
        if where is None:
            continue
        scope = catalog.scope(select)
        for p in where.find_all(exp.EQ, exp.NEQ, exp.In):
            if (
                p.find_ancestor(exp.Select) is not select
                or not isinstance(p.this, exp.Column)
                or p.this.name.lower() != column.lower()
            ):
                continue
            owners = [
                t
                for a, t in scope.items()
                if p.this.name.lower() in catalog.columns[t]
                and (not p.this.table or p.this.table.lower() == a.lower())
            ]
            if owners != [table]:
                continue
            values = p.expressions if isinstance(p, exp.In) else [p.expression]
            for val in values:
                if isinstance(val, exp.Literal) and val.is_string and val.this == old:
                    changes.append(val)
    if not changes:
        return None
    # Walk positions are stable under a deep copy. Modify literals in the copy only.
    lookup = {id(v) for v in changes}
    q = tree.copy()
    for a, b in zip(tree.walk(), q.walk()):
        if id(a) in lookup:
            b.replace(exp.Literal.string(new))
    return q


class TrialMemory:
    def __init__(self):
        self.families = {}
        self.failed = Counter()
        self.values = []
        self.applied = set()

    def shape(self, key, tree):
        if key not in self.families:
            self.families[key] = family(tree)
        return self.families[key]

    def record(self, key, tree, result):
        if not result.get("matches_example"):
            self.failed[self.shape(key, tree)] += 1

    def discount(self, key, tree):
        count = self.failed.get(self.shape(key, tree), 0)
        return min(3.25, 0.14 * int(count > 0) + 1.50 * max(0, count - 1))

    def alternatives(self, ranked, catalog):
        for key, item in ranked[:12]:
            for value in self.values:
                if (key, value) in self.applied:
                    continue
                self.applied.add((key, value))
                replacement = transfer_value(item.tree, catalog, *value)
                if replacement is not None:
                    yield item, replacement

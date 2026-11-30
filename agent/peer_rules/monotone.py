"""Use containment between flat WHERE conjunctions to avoid provably futile checks."""

from collections import Counter, defaultdict
from dataclasses import dataclass

from sqlglot import exp
from .repair_sql import bare, canonical, sources
from .semantic_sql import flat_select


@dataclass
class Domain:
    source: str
    predicates: frozenset
    count: bool


def describe(tree):
    if not flat_select(tree) or any(
        tree.args.get(k) for k in ("group", "having", "limit", "offset", "qualify", "with")
    ):
        return None
    if any(
        not isinstance(t, exp.Table) or not isinstance(t.this, exp.Identifier)
        for t in sources(tree)
    ):
        return None
    for join in tree.args.get("joins", ()):
        condition = join.args.get("on")
        if condition is not None and any(
            not isinstance(n, (exp.Column, exp.Identifier, exp.EQ, exp.And, exp.Paren))
            for n in condition.walk()
        ):
            return None
    where = tree.args.get("where")
    terms = []
    if where is not None:
        # SQLite permits a SELECT alias inside WHERE. Its meaning can change
        # across two projections that differ only in their aliases.
        aliases = {e.alias.casefold() for e in tree.expressions if e.alias}
        if any(not c.table and c.name.casefold() in aliases for c in where.find_all(exp.Column)):
            return None
        body = where.this.unnest()
        terms = list(body.flatten()) if isinstance(body, exp.And) else [body]
        # Scope the proof to deterministic predicates on ordinary columns and
        # literals. The official framework handles all other SQL normally.
        accepted = (
            exp.Column,
            exp.Identifier,
            exp.Literal,
            exp.Boolean,
            exp.Null,
            exp.Paren,
            exp.EQ,
            exp.NEQ,
            exp.GT,
            exp.LT,
            exp.GTE,
            exp.LTE,
            exp.Is,
            exp.In,
            exp.Between,
            exp.Like,
            exp.Escape,
            exp.Or,
            exp.And,
            exp.Not,
        )
        if any(not isinstance(n, accepted) for term in terms for n in term.walk()):
            return None
    outputs = [bare(e) for e in tree.expressions]
    count = len(outputs) == 1 and isinstance(outputs[0], exp.Count)
    if count:
        arg = outputs[0].this
        if not isinstance(arg, (exp.Star, exp.Column)) and not (
            isinstance(arg, exp.Distinct)
            and all(isinstance(c, exp.Column) for c in arg.expressions)
        ):
            return None
    elif not all(isinstance(c, exp.Column) and not c.is_star for c in outputs):
        return None
    q = tree.copy()
    q.set("where", None)
    q.set("order", None)
    q.set("expressions", [c.copy() for c in outputs])
    return Domain(canonical(q), frozenset(canonical(p) for p in terms), count)


def scalar(rows):
    if len(rows) == 1 and len(rows[0]) == 1 and type(rows[0][0]) is int:
        return rows[0][0]
    return None


class Containment:
    def __init__(self, example):
        self.target = example
        self.cache = {}
        self.seen = defaultdict(list)

    def describe(self, key, tree):
        if key not in self.cache:
            self.cache[key] = describe(tree)
        return self.cache[key]

    def record(self, key, tree, result):
        if not result.get("ok"):
            return
        fact = self.describe(key, tree)
        if fact is not None:
            self.seen[fact.source].append((fact.predicates, result))

    def excludes(self, key, tree):
        fact = self.describe(key, tree)
        if fact is None:
            return False
        for known, result in self.seen.get(fact.source, ()):
            narrower = fact.predicates >= known
            wider = fact.predicates <= known
            if not narrower and not wider:
                continue
            if fact.count:
                before, goal = scalar(result["rows"]), scalar(self.target["rows"])
                if before is None or goal is None:
                    continue
            else:
                before, goal = result["row_count"], self.target["row_count"]
            if narrower and before < goal or wider and before > goal:
                return True
            if fact.count:
                continue
            before_rows = Counter(map(tuple, result["rows"]))
            target_rows = Counter(map(tuple, self.target["rows"]))
            if narrower and not result["truncated"] and target_rows - before_rows:
                return True
            if wider and not self.target["truncated"] and before_rows - target_rows:
                return True
        return False

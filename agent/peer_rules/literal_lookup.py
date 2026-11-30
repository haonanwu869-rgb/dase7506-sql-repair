"""Ask one targeted question about a real categorical column of the public database."""

from dataclasses import dataclass
import re

from sqlglot import exp

from .query_plan import lex
from .repair_sql import render
from .value_probe import similarity


@dataclass
class Lookup:
    tree: exp.Select
    index: int
    alias: str
    table: str
    column: str
    old: str
    moved: bool
    strength: float


def predicates(tree):
    if not isinstance(tree, exp.Select) or not tree.args.get("where"):
        return []
    return [
        p
        for p in tree.args["where"].find_all(exp.EQ, exp.NEQ)
        if isinstance(p.left, exp.Column)
        and isinstance(p.right, exp.Literal)
        and p.find_ancestor(exp.Select) is tree
    ]


def choose_lookup(tree, catalog, request, allow_move=True):
    scope = catalog.scope(tree)
    candidates = []
    for i, p in enumerate(predicates(tree)):
        old = p.right.this
        if not isinstance(old, str) or not old or len(old) > 100:
            continue
        cols = catalog.options(tree, p.left.name.lower())
        if p.left.table:
            cols = [(a, n) for a, n in cols if a.lower() == p.left.table.lower()]
        if len(cols) != 1:
            continue
        original_alias, original_name = cols[0]
        where = request.text.find(old.casefold())
        context = request.text[max(0, where - 58) : where] if where >= 0 else ""
        near = lex(" ".join(context.split()[-5:]))

        def match(alias, table, col):
            name = lex(col)
            col_name = bool(name & {"name", "title"})
            entity = lex(catalog.names[table]) - {"the", "ref", "data", "detail"}
            specific = name - {"name", "title", "id", "code", "of", "the"}
            score = 0.28 * request.table_match(table)
            if specific:
                score += 1.9 * len(near & specific) / len(specific)
            if col_name and entity and entity <= near:
                score += 1.65 if old and old[0].isalpha() else 0.1
                if re.search(r"\b(called|named|entitled)\s*$", context):
                    score += 0.8
            if col_name and (near & {"named", "called", "entitled", "name"}):
                score += 0.6
            if not (name & {"id", "code"}) and old.isdigit() and not near & name:
                score -= 0.3
            return score

        base = match(original_alias, scope[original_alias], original_name)
        for a, table in scope.items():
            for key, name in catalog.columns[table].items():
                if not re.search("CHAR|TEXT|CLOB", catalog.types[table][key]):
                    continue
                moved = (a.lower(), key) != (original_alias.lower(), original_name.lower())
                difference = match(a, table, name) - base
                if moved and (not allow_move or where < 0 or difference < 1.10 or len(old) < 2):
                    continue
                candidates.append(
                    Lookup(tree, i, a, table, name, old, moved, difference if moved else 0.0)
                )
    return max(candidates, key=lambda c: c.strength, default=None)


def lookup_sql(plan, catalog):
    col = exp.column(plan.column, quoted=True)
    source = exp.Table(this=exp.to_identifier(catalog.names[plan.table], quoted=True))
    text = exp.Lower(this=col.copy())
    target = exp.Literal.string(plan.old.casefold())
    contains = exp.GT(
        this=exp.Anonymous(this="INSTR", expressions=[text.copy(), target.copy()]),
        expression=exp.Literal.number(0),
    )
    priority = (
        exp.case()
        .when(text.copy().eq(target.copy()), exp.Literal.number(0))
        .when(contains, exp.Literal.number(1))
        .else_(exp.Literal.number(2))
    )
    return render(
        exp.select(col.copy())
        .distinct()
        .from_(source)
        .where(col.copy().is_(exp.Null()).not_())
        .order_by(priority, col.copy())
        .limit(8)
    )


def apply_lookup(plan, feedback):
    if not feedback.get("ok"):
        return None
    options = {
        r[0]
        for r in feedback["rows"]
        if len(r) == 1 and isinstance(r[0], str) and 0 < len(r[0]) <= 200
    }
    if not options:
        return None
    if plan.old in options:
        if not plan.moved:
            return None
        value = plan.old
    else:
        choices = sorted(((similarity(plan.old, v, plan.column), v) for v in options), reverse=True)
        if choices[0][0] < 0.86 or (len(choices) > 1 and choices[0][0] - choices[1][0] < 0.06):
            return None
        value = choices[0][1]
    query = plan.tree.copy()
    predicate = predicates(query)[plan.index]
    predicate.set("this", exp.column(plan.column, table=plan.alias, quoted=True))
    predicate.set("expression", exp.Literal.string(value))
    return query

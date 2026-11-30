"""Bounded public-domain lookup for a suspected categorical-predicate mismatch."""

from difflib import SequenceMatcher
import re

from sqlglot import exp

from .repair_sql import render, terms


def locate_predicate(tree, catalog):
    if not isinstance(tree, exp.Select) or not tree.args.get("where"):
        return None
    scope = {a.lower(): t for a, t in catalog.scope(tree).items()}
    for node in tree.args["where"].find_all(exp.EQ, exp.NEQ):
        col, value = node.left, node.right
        if (
            not isinstance(col, exp.Column)
            or not isinstance(value, exp.Literal)
            or node.find_ancestor(exp.Select) is not tree
        ):
            continue
        name = col.name.lower()
        owners = [
            table
            for alias, table in scope.items()
            if name in catalog.columns[table] and (not col.table or col.table.lower() == alias)
        ]
        if len(owners) != 1:
            continue
        table = owners[0]
        if not re.search("CHAR|TEXT|CLOB", catalog.types[table][name]):
            continue
        return table, name, value
    return None


def plan_probe(tree, catalog):
    match = locate_predicate(tree, catalog)
    if match is None:
        return None
    table, name, _ = match
    col = exp.column(catalog.columns[table][name], quoted=True)
    source = exp.Table(this=exp.to_identifier(catalog.names[table], quoted=True))
    query = (
        exp.select(col.copy())
        .distinct()
        .from_(source)
        .where(col.copy().is_(exp.Null()).not_())
        .order_by(col.copy())
        .limit(8)
    )
    return render(query)


def normalized(text):
    return " ".join(re.findall(r"\w+", text.casefold()))


def similarity(old, new, column):
    a, b = normalized(old), normalized(new)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if any(
        a in group and b in group
        for group in (
            {"yes", "true", "y", "1"},
            {"no", "false", "n", "0"},
            {"male", "m"},
            {"female", "f"},
        )
    ):
        return 0.97
    old_terms, new_terms = terms(old), terms(new)
    if old_terms < new_terms and (new_terms - old_terms) <= terms(column):
        return 0.95
    return SequenceMatcher(None, a, b).ratio()


def substitute(tree, catalog, feedback):
    if not feedback.get("ok"):
        return None
    query = tree.copy()
    predicate = locate_predicate(query, catalog)
    if predicate is None:
        return None
    _, column, literal = predicate
    old = literal.this
    options = {
        r[0]
        for r in feedback["rows"]
        if len(r) == 1 and isinstance(r[0], str) and 0 < len(r[0]) <= 200
    }
    if old in options or not options:
        return None
    scored = sorted(((similarity(old, value, column), value) for value in options), reverse=True)
    if scored[0][0] < 0.86 or (len(scored) > 1 and scored[0][0] - scored[1][0] < 0.06):
        return None
    literal.replace(exp.Literal.string(scored[0][1]))
    return query

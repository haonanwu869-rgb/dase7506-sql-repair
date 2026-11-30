"""Check outer ordering, aggregate scope and unnecessary relation edges."""

import re

from sqlglot import exp

from .predicate_edits import tokens
from .repair_sql import LABEL, bare, sources
from .semantic_sql import flat_select


def structural_score(tree, catalog, request, ordered, headers):
    value = 0.0
    # Row order is decided by the outer query. An order in a scalar or membership
    # subquery may choose a row without ordering the returned relation.
    if bool(tree.args.get("order")) != ordered:
        value -= 1.85 if ordered else 1.50
    if not isinstance(tree, exp.Select):
        return value
    if (
        not tree.args.get("group")
        and tree.args.get("where")
        and any(isinstance(bare(e), (exp.Avg, exp.Sum)) for e in tree.expressions)
        and re.search(r"\b(who|that|which|at least one)\b", request.text)
    ):
        if tree.args["where"].find(exp.In, exp.Exists) and not tree.args.get("joins"):
            value += 0.82
    if not flat_select(tree):
        return value
    scope = catalog.scope(tree)
    tables = sources(tree)
    if not scope or len(scope) != len(tables):
        return value
    scope = {a.lower(): t for a, t in scope.items()}

    entity = re.search(r"\b(?:how many|count (?:all |the )?|number of)\s*([a-z_]+)", request.text)
    if entity and any(
        isinstance(bare(e), exp.Count) and bare(e).this.is_star for e in tree.expressions
    ):
        noun = tokens(entity[1])
        exact = {t for t in catalog.names if tokens(catalog.names[t]) == noun}
        if exact:
            value += 0.75 if exact.intersection(scope.values()) else -1.0
    if re.search(
        r"\b(?:most|least|maximum|minimum|highest|lowest|greatest|fewest)\s+(?:number|count)|number of times",
        request.text,
    ):
        order = tree.args.get("order")
        if order:
            if order.find(exp.Count):
                value += 0.65
            elif order.find(exp.Sum):
                value -= 0.90

    for header in headers:
        match = LABEL.fullmatch(header.strip())
        if match and match[3] != "*":
            n = sum(match[3].lower() in catalog.columns[t] for t in scope.values())
            if "." not in header and n > 1:
                value -= 1.25
            elif re.search(r"\bt[2-9]\s*\.", header, re.I) and len(tables) == 1:
                value -= 0.85
    joins = tree.args.get("joins", [])
    if not joins or any(bare(e).is_star for e in tree.expressions):
        return value
    # Mark tables that provide selected, ordered, filtered or grouping values.
    needed = set()
    for part in [
        *tree.expressions,
        *(tree.args.get(k) for k in ("where", "order", "group", "having")),
    ]:
        if part is None:
            continue
        for c in part.find_all(exp.Column):
            if c.table:
                needed.add(c.table.lower())
            else:
                needed.update(a.lower() for a, _ in catalog.options(tree, c.name.lower()))
    adjacent = {a: set() for a in scope}
    for j in joins:
        condition = j.args.get("on")
        if condition is None or j.side or j.kind not in ("", "INNER"):
            return value
        aliases = {c.table.lower() for c in condition.find_all(exp.Column) if c.table}
        if len(aliases) != 2 or not aliases <= scope.keys():
            return value
        a, b = sorted(aliases)
        adjacent[a].add(b)
        adjacent[b].add(a)
    qwords = tokens(request.text)
    ignored = {"in", "to", "of", "the", "for", "by", "and", "ref"}
    for alias, table in scope.items():
        if alias in needed or len(adjacent[alias]) != 1:
            continue
        role = tokens(catalog.names[table]) - ignored
        if not role or role <= qwords:
            continue
        # A child contributes multiplicity, an existence condition, or both.
        # Absence of a corresponding entity in the request weakens this plan.
        value -= 0.92 if not role & qwords else 0.65
    return value

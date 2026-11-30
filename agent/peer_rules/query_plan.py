"""Build small foreign-key plans from the projected entities and grounded filter roles."""

import re
from sqlglot import exp

from .repair_sql import bare, signature, sources, terms
from .relational_edits import find_path, ordering_edits
from .semantic_sql import flat_select, grouping


def lex(name):
    return terms(re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name))


def anchors(seeds, request):
    result = set()
    for tree in seeds:
        if tree is None:
            continue
        for clause in tree.find_all(exp.Where, exp.Having):
            for lit in clause.find_all(exp.Literal):
                value = lit.this.strip(" %_").casefold()
                if len(value) >= 2 and value in request.text:
                    result.add(value)
    return result


def completeness(tree, request, literals):
    """Reward equivalent SQL encodings of explicit conditions, including anti joins."""
    q = request.text
    value = 0.0
    if literals or request.quoted:
        vals = [x.this.strip(" %_").casefold() for x in tree.find_all(exp.Literal)]
        for name in literals | request.quoted:
            if name and not any(
                name == v or (len(v) >= 3 and (v in name or name in v)) for v in vals
            ):
                value -= 1.35
    neg = re.search(r"\b(without|except|never|neither|no|not)\b|n['’]t\b", q) and not re.search(
        r"\b(no|not) (?:more|less|fewer|greater) than", q
    )
    if neg:
        negative = (
            tree.find(exp.Except, exp.Not, exp.NEQ) is not None
            or (any(j.side == "LEFT" for j in tree.find_all(exp.Join)) and tree.find(exp.Null))
            or any(v.this.lower() in {"no", "n", "false", "0"} for v in tree.find_all(exp.Literal))
        )
        if negative:
            value += 1.25
        elif not any(tree.find(t) for t in (exp.LT, exp.GT, exp.LTE, exp.GTE)):
            value -= 3.0
    if "both" in request.tokens and "and" in request.tokens:
        if tree.find(exp.Intersect):
            value += 1.35
        elif not (
            tree.find(exp.Group)
            or tree.find(exp.Subquery)
            or sum(1 for _ in tree.find_all(exp.Join)) >= 2
        ):
            value -= 0.85
    if re.search(r"\bor\b", q) and not (
        tree.find(exp.Or, exp.In, exp.Union, exp.Between) or tree.find(exp.Not)
    ):
        value -= 1.00
    if not tree.find(exp.Where, exp.Having, exp.SetOperation, exp.Join) and re.search(
        r"\b(who|whose|that|which) (?:have|has|are|had|did|do|made|work|were)\b|"
        r"\b(at least|at most|more than|less than|older than|younger than)\b",
        q,
    ):
        value -= 1.4
    return value


def qualified_source(table, catalog):
    return exp.Table(this=exp.to_identifier(catalog.names[table], quoted=True))


def link_tables(tables, catalog):
    root, *rest = tables
    query = exp.select("*").from_(qualified_source(root, catalog))
    connected = {root: catalog.names[root]}
    for dest in rest:
        if dest in connected:
            continue
        path = find_path(connected, dest, catalog)
        if path is None:
            return None
        for src, nxt, left, right in path:
            table = qualified_source(nxt, catalog)
            on = exp.column(left, table=connected[src], quoted=True).eq(
                exp.column(right, table=table.name, quoted=True)
            )
            query.append("joins", exp.Join(this=table, on=on))
            connected[nxt] = table.name
    return query


def mapped(node, catalog, assign):
    query = node.copy()
    for column in list(query.find_all(exp.Column)):
        table = assign(column)
        name = column.name.lower()
        if table is None or name not in catalog.columns[table]:
            return None
        replacement = exp.column(
            catalog.columns[table][name], table=catalog.names[table], quoted=True
        )
        if column is query:
            query = replacement
        else:
            column.replace(replacement)
    return query


def grounded_plans(tree, labels, catalog, request, ordered):
    if (
        not flat_select(tree)
        or not labels
        or any(e is None for e in labels)
        or len(sources(tree)) > 8
        or any(bare(e).is_star for e in tree.expressions)
    ):
        return
    scope = {a.lower(): t for a, t in catalog.scope(tree).items()}
    preference = {}
    for node in tree.expressions:
        for c in node.find_all(exp.Column):
            table = scope.get(c.table.lower())
            if table and c.name.lower() in catalog.columns[table]:
                preference.setdefault(c.name.lower(), table)
    table_mentions = sorted(
        (t for t in catalog.names if request.table_match(t) >= 0.95),
        key=lambda t: (-request.table_match(t), t not in scope.values(), t),
    )
    all_tables = list(catalog.names)

    def owner(col, for_proj=False):
        name = col.name.lower()
        anchor = scope.get(col.table.lower())
        if anchor and name in catalog.columns[anchor]:
            return anchor
        options = [t for t in all_tables if name in catalog.columns[t]]
        if not options:
            return None

        def rank(t):
            return (
                request.table_match(t)
                + (0.64 if t in scope.values() else 0.0)
                + (0.42 if for_proj and preference.get(name) == t else 0.0)
            )

        return max(options, key=rank)

    outputs = [mapped(e, catalog, lambda c: owner(c, True)) for e in labels]
    if any(e is None for e in outputs):
        return
    required = []

    def require(part):
        for c in part.find_all(exp.Column):
            t = c.table.lower()
            if t not in required:
                required.append(t)

    for e in outputs:
        require(e)
    clauses = {}
    aliases = {e.alias.lower(): bare(e) for e in tree.expressions if e.alias}
    for key in ("where", "group", "having", "order", "limit"):
        original = tree.args.get(key)
        if original is None:
            continue
        part = original.copy()
        for c in list(part.find_all(exp.Column)):
            if not c.table and c.name.lower() in aliases:
                c.replace(aliases[c.name.lower()].copy())
        part = mapped(part, catalog, owner)
        if part is None:
            return
        clauses[key] = part
        require(part)
    if not required:
        required = table_mentions[:1] or list(scope.values())[:1]
    if not required or len(required) > 5:
        return
    extra = [t for t in table_mentions if t not in required][:2]
    options = [required]
    if extra:
        options.append(required + extra)
        if len(extra) == 2:
            options.append(required + extra[:1])
    for chosen in options:
        query = link_tables(chosen, catalog)
        if query is None:
            continue
        query.set("expressions", [o.copy() for o in outputs])
        for key, part in clauses.items():
            query.set(key, part.copy())
        if tree.args.get("distinct"):
            query.set("distinct", exp.Distinct())
        weight = 0.63 if len(chosen) > 1 else 0.82
        yield query, weight
        for g, cost in grouping(query, catalog, request):
            yield g, weight + cost
        for r, cost in ordering_edits(query, request.text, ordered, catalog):
            yield r, weight + cost


def anti_set(tree, labels, catalog, request):
    if (
        not flat_select(tree)
        or not labels
        or any(e is None or e.find(exp.AggFunc) for e in labels)
        or tree.args.get("limit")
        or not tree.args.get("where")
        or not re.search(r"\b(no|not|never|except|without)\b|n['’]t\b", request.text)
    ):
        return None
    where = tree.args["where"].this.unnest()
    parts = list(where.flatten()) if isinstance(where, exp.And) else [where]
    anti = [p for p in parts if isinstance(p, exp.Is) and isinstance(p.right, exp.Null)]
    if not anti or not any(j.side == "LEFT" for j in tree.args.get("joins", ())):
        return None
    left_source = sources(tree)[0]
    if not isinstance(left_source, exp.Table) or left_source.name.lower() not in catalog.names:
        return None
    t = left_source.name.lower()
    dest = [mapped(e, catalog, lambda _: t) for e in labels]
    if any(e is None for e in dest) or [signature(e) for e in tree.expressions] != [
        signature(e) for e in labels
    ]:
        return None
    left = exp.select(*dest).from_(qualified_source(t, catalog))
    right = tree.copy()
    for j in right.args.get("joins", ()):
        if j.side == "LEFT":
            j.set("side", None)
            j.set("kind", None)
    other = [p.copy() for p in parts if p not in anti]
    right.set("where", exp.Where(this=exp.and_(*other)) if other else None)
    for arg in ("order", "group", "having", "distinct"):
        right.set(arg, None)
    return exp.Except(this=left, expression=right, distinct=True)


def semi_aggregate(tree, catalog, request):
    if (
        not flat_select(tree)
        or not tree.args.get("joins")
        or tree.args.get("group")
        or tree.args.get("having")
        or tree.args.get("order")
        or tree.args.get("limit")
        or not re.search(r"\b(who|that|which|having|at least one)\b", request.text)
        or not all(
            isinstance(bare(e), (exp.Avg, exp.Sum, exp.Max, exp.Min)) for e in tree.expressions
        )
    ):
        return None
    scope = {a.lower(): t for a, t in catalog.scope(tree).items()}
    aliases = set()
    for e in tree.expressions:
        for c in e.find_all(exp.Column):
            owners = [a.lower() for a, _ in catalog.options(tree, c.name.lower())]
            if c.table:
                owners = [x for x in owners if x == c.table.lower()]
            if len(owners) != 1:
                return None
            aliases.add(owners[0])
    if len(aliases) != 1:
        return None
    alias = next(iter(aliases))
    t = scope[alias]
    keys = catalog.primary[t]
    if len(keys) != 1:
        return None
    inner = tree.copy()
    inner.set("expressions", [exp.column(keys[0], table=alias, quoted=True)])
    outputs = [mapped(bare(e), catalog, lambda _: t) for e in tree.expressions]
    col = exp.column(keys[0], table=catalog.names[t], quoted=True)
    return exp.select(*outputs).from_(qualified_source(t, catalog)).where(col.isin(query=inner))

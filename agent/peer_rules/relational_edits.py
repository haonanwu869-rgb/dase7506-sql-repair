"""Relational repairs for join paths, missing ordering and exclusions."""

from collections import deque
import re

from sqlglot import exp

from .repair_sql import bare, signature, sources, terms


def join_equality(join):
    predicate = join.args.get("on")
    if (
        join.side
        or join.kind not in ("", "INNER")
        or not isinstance(predicate, exp.EQ)
        or not isinstance(predicate.left, exp.Column)
        or not isinstance(predicate.right, exp.Column)
    ):
        return None
    return predicate


def matches_edge(predicate, aliases, catalog):
    left, right = predicate.left, predicate.right
    a, b = aliases.get(left.table.lower()), aliases.get(right.table.lower())
    if not a or not b:
        return None
    if left.table.lower() == right.table.lower():
        return False
    return any(
        t == b and l.lower() == left.name.lower() and r.lower() == right.name.lower()
        for t, l, r in catalog.edges[a]
    )


def find_path(connected, dest, catalog):
    queue = deque((t, []) for t in connected)
    seen = set(connected)
    while queue:
        table, path = queue.popleft()
        if len(path) >= 4:
            continue
        for nxt, left, right in catalog.edges.get(table, ()):
            if nxt in seen:
                continue
            route = path + [(table, nxt, left, right)]
            if nxt == dest:
                return route
            seen.add(nxt)
            queue.append((nxt, route))
    return None


def rebuild_joins(tree, catalog):
    if not isinstance(tree, exp.Select) or not tree.args.get("joins") or tree.args.get("with"):
        return None
    scope = catalog.scope(tree)
    if len(scope) != len(sources(tree)) or len(set(scope.values())) != len(scope):
        return None
    aliases = {a.lower(): t for a, t in scope.items()}
    joins = tree.args["joins"]
    tests = [join_equality(j) for j in joins]
    if any(x is None for x in tests) or all(matches_edge(x, aliases, catalog) for x in tests):
        return None
    tables = {t.name.lower(): t for t in sources(tree)}
    first = sources(tree)[0]
    connected = {first.name.lower(): first.alias_or_name}
    query = tree.copy()
    query.set("joins", [])
    changed = False
    for join, test in zip(joins, tests):
        dest = join.this.name.lower()
        if dest in connected:
            continue
        if matches_edge(test, aliases, catalog):
            query.append("joins", join.copy())
            connected[dest] = join.this.alias_or_name
            continue
        route = find_path(connected, dest, catalog)
        if not route:
            query.append("joins", join.copy())
            connected[dest] = join.this.alias_or_name
            continue
        for origin, nxt, left, right in route:
            new = (
                tables[nxt].copy()
                if nxt in tables
                else exp.Table(this=exp.to_identifier(catalog.names[nxt], quoted=True))
            )
            if new.alias_or_name.lower() in {x.lower() for x in connected.values()}:
                return None
            on = exp.column(left, table=connected[origin], quoted=True).eq(
                exp.column(right, table=new.alias_or_name, quoted=True)
            )
            query.append("joins", exp.Join(this=new, on=on))
            connected[nxt] = new.alias_or_name
        changed = True
    return query if changed else None


def strip_null_guard(tree):
    if not isinstance(tree, exp.Select) or not tree.args.get("where"):
        return None
    parts = (
        list(tree.args["where"].this.flatten())
        if isinstance(tree.args["where"].this, exp.And)
        else [tree.args["where"].this]
    )
    projected = {c.name.lower() for e in tree.expressions for c in e.find_all(exp.Column)}
    keep = []
    for part in parts:
        arg = part.this if isinstance(part, exp.Not) else None
        if (
            isinstance(arg, exp.Is)
            and isinstance(arg.expression, exp.Null)
            and isinstance(arg.this, exp.Column)
            and arg.this.name.lower() in projected
        ):
            continue
        keep.append(part)
    if len(parts) == len(keep):
        return None
    query = tree.copy()
    query.set("where", exp.Where(this=exp.and_(*[p.copy() for p in keep])) if keep else None)
    return query


LOW = re.compile(r"\b(fewest|least|lowest|smallest|shortest|earliest|youngest|cheapest|minimum)\b")
HIGH = re.compile(r"\b(most|highest|largest|longest|latest|oldest|greatest|maximum|top)\b")
COUNT_RANK = re.compile(
    r"\b(fewest|most common|most frequent|least common|least frequent|most popular)\b"
    r"|\b(most|least|greatest|largest|smallest|highest|lowest|maximum|minimum)\s+(?:total\s+)?(?:number|count)\b"
)


def desired_direction(question):
    if re.search(r"\b(descending|decreasing|reverse alphabetical)\b|high(?:est)? to low", question):
        return True
    if re.search(
        r"\b(ascending|increasing|alphabetical|alphabetically)\b|low(?:est)? to high", question
    ):
        return False
    if LOW.search(question):
        return False
    if HIGH.search(question):
        return True
    return None


def apply_order(query, nodes, descending):
    ordered = [n.copy().desc() if descending else n.copy().asc() for n in nodes]
    query.set("order", exp.Order(expressions=ordered))
    return query


def ordering_edits(tree, question, ordered, catalog):
    if not ordered or not isinstance(tree, exp.Select):
        return
    direction = desired_direction(question)
    order = tree.args.get("order")
    if order:
        if direction is not None or not tree.args.get("limit"):
            desc = bool(direction)
            if any(bool(e.args.get("desc")) != desc for e in order.expressions):
                yield apply_order(tree.copy(), [e.this for e in order.expressions], desc), 0.40
        if (
            not tree.args.get("limit")
            and (LOW.search(question) or HIGH.search(question))
            and not re.search(r"\b(at least|at most)\b", question)
        ):
            yield tree.copy().limit(1), 0.55
    else:
        projected = [bare(e) for e in tree.expressions]
        if not projected or any(x.is_star for x in projected):
            return
        ending = re.split(
            r"\b(?:order(?:ed)? by|sort(?:ed)? by|order of|according to|"
            r"in order of|ranked by)\b",
            question,
        )[-1]
        target = terms(ending)
        choices = []
        for alias, name in catalog.scope(tree).items():
            for col in catalog.columns[name].values():
                vocabulary = terms(col)
                if vocabulary and vocabulary <= target:
                    choices.append((len(vocabulary), len(col), alias, col))
        if choices:
            _, _, alias, col = max(choices)
            key = exp.column(col, table=alias, quoted=True)
        else:
            key = projected[0]
        query = apply_order(tree.copy(), [key], bool(direction))
        if (LOW.search(question) or HIGH.search(question)) and not tree.args.get("limit"):
            query = query.limit(1)
        yield query, 0.65

    dims = [bare(e) for e in tree.expressions if not e.find(exp.AggFunc) and not bare(e).is_star]
    if (
        COUNT_RANK.search(question)
        and 0 < len(dims) <= 2
        and not tree.find(exp.Subquery)
        and not tree.args.get("having")
    ):
        query = tree.copy()
        query.set("distinct", None)
        if not query.args.get("group"):
            query.set("group", exp.Group(expressions=[dim.copy() for dim in dims]))
        count = exp.Count(this=exp.Star())
        yield apply_order(query, [count], not bool(LOW.search(question))).limit(1), 0.32


def remove_unused_join_score(tree, catalog, qterms, question):
    if not isinstance(tree, exp.Select) or not tree.args.get("joins"):
        return 0.0
    scope = catalog.scope(tree)
    if len(scope) != len(sources(tree)):
        return 0.0
    aliases = {a.lower(): t for a, t in scope.items()}
    penalty = 0.0
    for join in tree.args["joins"]:
        eq = join_equality(join)
        if eq is None or matches_edge(eq, aliases, catalog) is not False:
            continue
        a, b = aliases.get(eq.left.table.lower()), aliases.get(eq.right.table.lower())
        if a == b or (a and b and find_path([a], b, catalog)):
            penalty += 1.1
    # A joined table can intentionally restrict the result by existence.
    # Penalize leaf tables without references only on straightforward list queries.
    if (
        tree.find(exp.Subquery)
        or re.search(r"\b(who|that|which|both|each|per|with|without|have|has)\b", question)
        or any(e.find(exp.AggFunc) for e in tree.expressions)
    ):
        return penalty
    considered = [
        *tree.expressions,
        *(tree.args.get(k) for k in ("where", "order", "group", "having")),
    ]
    used = set()
    for part in considered:
        if part is None:
            continue
        for c in part.find_all(exp.Column):
            if c.table:
                used.add(c.table.lower())
            else:
                used.update(a.lower() for a, _ in catalog.options(tree, c.name.lower()))
    for alias, table in scope.items():
        if alias.lower() not in used and not (terms(table) & qterms):
            penalty += 0.52
    return penalty


def exclusion(tree, scan, question):
    if (
        scan is None
        or not isinstance(tree, exp.Select)
        or tree.args.get("group")
        or tree.args.get("limit")
        or tree.args.get("order")
        or tree.find(exp.Subquery)
        or any(e.find(exp.AggFunc) for e in tree.expressions)
        or not tree.args.get("where")
        or not re.search(r"\b(without|except|never|not|no|neither)\b", question)
    ):
        return None
    if [signature(e) for e in tree.expressions] != [signature(e) for e in scan.expressions]:
        return None
    right = tree.copy()
    body = right.args["where"].this.unnest()
    if isinstance(body, exp.NEQ):
        target = exp.EQ(this=body.left.copy(), expression=body.right.copy())
    elif isinstance(body, exp.Not):
        target = body.this.copy()
    elif isinstance(body, (exp.GT, exp.GTE, exp.LT, exp.LTE, exp.EQ)):
        target = body.copy()
    else:
        return None
    right.set("where", exp.Where(this=target))
    return exp.Except(this=scan.copy(), expression=right, distinct=True)

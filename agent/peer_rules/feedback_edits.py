"""Change the filter or relationship responsible for a measured public row deficit."""

from sqlglot import exp

from .monotone import scalar
from .predicate_edits import filter_sources, keep_conditions, tokens
from .relational_edits import join_equality
from .repair_sql import bare
from .semantic_sql import flat_select


def alternate_edges(tree, catalog):
    if not flat_select(tree):
        return
    scope = {a.casefold(): t for a, t in catalog.scope(tree).items()}
    for i, j in enumerate(tree.args.get("joins", ())):
        on = join_equality(j)
        if not on:
            continue
        a, b = on.left.table, on.right.table
        if a.casefold() not in scope or b.casefold() not in scope:
            continue
        other = scope[b.casefold()]
        for dest, left, right in catalog.edges[scope[a.casefold()]]:
            if dest != other or (left.casefold(), right.casefold()) == (
                on.left.name.casefold(),
                on.right.name.casefold(),
            ):
                continue
            q = tree.copy()
            q.args["joins"][i].set(
                "on",
                exp.column(left, table=a, quoted=True).eq(exp.column(right, table=b, quoted=True)),
            )
            yield q


def broaden(tree, catalog, request, feedback, example):
    if not flat_select(tree) or not feedback.get("ok") or not tree.args.get("where"):
        return
    if (
        len(tree.expressions) == 1
        and isinstance(bare(tree.expressions[0]), exp.Count)
        and not tree.args.get("group")
    ):
        old, need = scalar(feedback["rows"]), scalar(example["rows"])
    else:
        old, need = feedback["row_count"], example["row_count"]
    if old is None or need is None or old >= need:
        return
    body = tree.args["where"].this.unnest()
    if not isinstance(body, exp.And):
        return
    parts = list(body.flatten())
    if not 2 <= len(parts) <= 5:
        return
    question = tokens(request.text)

    def grounded(i):
        fields = {w for c in parts[i].find_all(exp.Column) for w in tokens(c.name)}
        values = [v for v in parts[i].find_all(exp.Literal) if request.literal_support(v)]
        return len(question & fields) + len(values)

    for i in sorted(range(len(parts)), key=grounded)[:2]:
        base = keep_conditions(tree, parts, set(range(len(parts))) - {i})
        yield from filter_sources(base, catalog, request)


def ambiguous_match(search, sql):
    """Authorize a second interpretation only when an identifiable discrepancy exists."""
    from .cue_edits import entity_distinct, membership_aggregate, replace_entity, unexplained
    from .predicate_edits import contextual_filters
    from .precision_edits import count_conditions, requested_comparison
    from .repair_sql import LABEL
    from .measure_plans import MeasureIntent

    key = search.key_for_sql.get(sql)
    if key is None:
        return False
    tree = search.candidates[key].tree
    request, catalog = search.request, search.catalog
    if isinstance(tree, exp.SetOperation):
        if isinstance(tree, exp.Intersect) and "both" in request.tokens:
            strings = [v for v in tree.find_all(exp.Literal) if v.is_string]
            return bool(strings) and all(v.this.casefold() in request.text for v in strings)
        return False
    if not isinstance(tree, exp.Select):
        return False
    if search.ordered and not tree.args.get("order"):
        return True
    measure = MeasureIntent(request)
    order = tree.args.get("order")
    if measure.alpha and order:
        for key_expr in order.expressions:
            if isinstance(key_expr.this, exp.Column) and tokens(key_expr.this.name) & {
                "id",
                "code",
                "key",
            }:
                return True
    if measure.compare and measure.compare[2] in {"average", "mean"} and not tree.find(exp.Avg):
        return True
    for p in count_conditions(tree):
        desired = requested_comparison(p.right.this, request)
        if desired is not None and not isinstance(p, desired):
            return True
    if unexplained(tree, request)[1] or membership_aggregate(tree, catalog, request) is not None:
        return True
    if (
        next(contextual_filters(tree, catalog, request), None) is not None
        or next(replace_entity(tree, catalog, request), None) is not None
    ):
        return True
    if search.unanimous_distinct and not tree.args.get("distinct"):
        q = tree.copy().distinct()
        if entity_distinct(q, catalog, search.question, True) > 0:
            return True
    if not flat_select(tree):
        return False
    scope = catalog.scope(tree)
    for header in search.example["columns"]:
        match = LABEL.fullmatch(header.strip())
        if match and match[3] != "*" and "." not in header:
            if sum(match[3].casefold() in catalog.columns[t] for t in scope.values()) > 1:
                return True
    return False

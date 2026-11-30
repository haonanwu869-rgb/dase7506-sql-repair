"""Group counted events by entity identity and keep qualifying groups at row level."""

import re

from sqlglot import exp

from .predicate_edits import tokens
from .query_plan import qualified_source
from .repair_sql import bare
from .semantic_sql import flat_select

RANK = re.compile(r"\b(?:most|fewest|least|greatest|highest|maximum|minimum|largest|smallest)\b")
NEG = re.compile(r"\b(never|without|neither|no|not)\b|n['’]t\b")


def count_order(query):
    order = query.args.get("order")
    if order and order.expressions:
        node = order.expressions[0].this
        if isinstance(node, exp.Column) and not node.table:
            node = next(
                (bare(e) for e in query.expressions if e.alias.lower() == node.name.lower()), node
            )
        return node if isinstance(node, exp.Count) else None
    return None


def target_set(query, catalog):
    owners = set()
    for e in query.expressions:
        col = bare(e)
        if isinstance(col, exp.Count):
            continue
        if not isinstance(col, exp.Column) or col.is_star:
            return set()
        choices = catalog.options(query, col.name.lower())
        if col.table:
            choices = [(a, n) for a, n in choices if a.casefold() == col.table.casefold()]
        if len(choices) != 1:
            return set()
        owners.add(choices[0][0])
    return owners


def explicit_limit(text):
    hit = re.search(
        r"\b(?:top|first|last|names? of|list|show|return|find) (?:the )?(\d{1,3})\b", text
    )
    return int(hit[1]) if hit else None


def limit_score(tree, request):
    if not tree.args.get("order"):
        return 0.0
    number = explicit_limit(request.text)
    if not number:
        return 0.0
    limit = tree.args.get("limit")
    if limit is None or not isinstance(limit.expression, exp.Literal):
        return -1.25
    return 0.55 if limit.expression.this == str(number) else -2.65


def grouping_score(tree, catalog, request):
    if (
        not flat_select(tree)
        or not tree.args.get("group")
        or not tree.args.get("joins")
        or not count_order(tree)
    ):
        return 0.0
    owners = target_set(tree, catalog)
    if len(owners) != 1:
        return 0.0
    alias = next(iter(owners))
    root = catalog.scope(tree)[alias]
    primary = catalog.primary[root]
    if len(primary) != 1:
        return 0.0
    explicit = re.search(r"\b(?:most|least) (?:common|frequent|popular) ([a-z]+)", request.text)
    if explicit:
        noun = tokens(explicit[1])
        eligible = any(
            noun <= tokens(n)
            for t in catalog.scope(tree).values()
            for n in catalog.columns[t].values()
        )
        if eligible:
            return (
                0.90
                if any(noun <= tokens(c.name) for c in tree.args["group"].find_all(exp.Column))
                else -0.90
            )
    for e in tree.expressions:
        c = bare(e)
        if isinstance(c, exp.Column):
            phrase = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", c.name).replace("_", " ").casefold()
            if (
                len(phrase.split()) > 1
                and phrase in request.text
                and not tokens(phrase) & {"name", "title", "id", "detail"}
            ):
                return (
                    0.90
                    if any(
                        g.name.casefold() == c.name.casefold()
                        for g in tree.args["group"].find_all(exp.Column)
                    )
                    else -0.75
                )
    names = {primary[0].casefold()}
    group = tree.args["group"].expressions
    if len(group) != 1 or not isinstance(group[0], exp.Column):
        return 0.0
    col = group[0]
    opts = catalog.options(tree, col.name.lower())
    if col.table:
        opts = [(a, n) for a, n in opts if a.casefold() == col.table.casefold()]
    for a, n in opts:
        t = catalog.scope(tree)[a]
        if (t == root and n.casefold() in names) or any(
            other == root and own.casefold() == n.casefold() and foreign.casefold() in names
            for other, own, foreign in catalog.edges[t]
        ):
            return 1.0
    return 0.0


def fact_counts(labels, seeds, catalog, request, ordered):
    if (
        not ordered
        or not RANK.search(request.text)
        or not labels
        or any(label is None for label in labels)
    ):
        return
    if re.search(r"\bat (?:least|most)\b", request.text):
        return
    ranked = [s for s in seeds if flat_select(s) and count_order(s) and s.args.get("group")]
    if not ranked or any(s.args.get("where") for s in ranked):
        return
    if any(not isinstance(bare(label), (exp.Column, exp.Count)) for label in labels):
        return
    required = {n.name.lower() for label in labels for n in label.find_all(exp.Column)}
    if not required:
        return
    touched = {t.name.lower() for s in seeds for t in s.find_all(exp.Table)}
    options = []
    for t, cols in catalog.columns.items():
        pk = catalog.primary[t]
        if (
            not required <= cols.keys()
            or len(pk) != 1
            or (t not in touched and request.table_match(t) < 0.9)
        ):
            continue
        for child, parent_key, fk in catalog.edges[t]:
            if child == t or parent_key.casefold() != pk[0].casefold():
                continue
            words = (
                tokens(catalog.names[child])
                - tokens(catalog.names[t])
                - {"of", "in", "the", "and", "by"}
            )
            relevance = len(words & tokens(request.text)) / max(1, len(words))
            quality = (
                0.65 * relevance + 0.45 * int(child in touched) + 0.32 * request.table_match(t)
            )
            options.append((quality, t, child, parent_key, fk))
    for quality, t, child, pk, fk in sorted(options, reverse=True)[:6]:
        a, b = catalog.names[t], catalog.names[child]
        entity = exp.column(pk, table=a, quoted=True)
        fact = exp.column(fk, table=b, quoted=True)
        q = (
            exp.select("*")
            .from_(qualified_source(t, catalog))
            .join(qualified_source(child, catalog), on=entity.copy().eq(fact.copy()))
        )
        outputs = []
        for label in labels:
            e = label.copy()
            for col in e.find_all(exp.Column):
                col.set("table", exp.to_identifier(a, quoted=True))
            outputs.append(e)
        q.set("expressions", outputs)
        q.set("group", exp.Group(expressions=[entity]))
        low = bool(re.search(r"\b(fewest|least|smallest|lowest|minimum)\b", request.text))
        limit = ranked[0].args.get("limit")
        number = limit.expression if limit is not None else exp.Literal.number(1)
        if not isinstance(number, exp.Literal) or not number.this.isdigit():
            continue
        specified = explicit_limit(request.text)
        count_limit = specified or int(number.this)
        if not 0 < count_limit <= 10000:
            continue
        count = exp.Count(this=exp.Star())
        yield (
            q.order_by(count.asc() if low else count.desc()).limit(count_limit),
            max(0.24, 1.02 - 0.42 * quality),
        )


def qualifying_groups(tree, request):
    if (
        not flat_select(tree)
        or not tree.args.get("group")
        or not tree.args.get("having")
        or tree.args.get("joins")
    ):
        return None
    if not re.search(
        r"\b(?:all (?:those|the|their)|for each .+?\b(?:what|which|show|list)\b|belong(?:s|ing)? to)\b",
        request.text,
    ):
        return None
    group = tree.args["group"].expressions
    if (
        len(group) != 1
        or not isinstance(group[0], exp.Column)
        or any(e.find(exp.AggFunc) for e in tree.expressions)
    ):
        return None
    if any(
        isinstance(bare(e), exp.Column) and bare(e).name.casefold() == group[0].name.casefold()
        for e in tree.expressions
    ):
        return None
    inner = tree.copy()
    inner.set("expressions", [group[0].copy()])
    inner.set("order", None)
    inner.set("limit", None)
    out = tree.copy()
    out.set("group", None)
    out.set("having", None)
    return out.where(group[0].copy().isin(query=inner))


def negation_score(tree, request):
    neg = NEG.search(request.text)
    if not neg or re.match(r"\s+(more|fewer|less|greater) than", request.text[neg.end() :]):
        return 0.0
    suffix = request.text[neg.end() :]
    values = []
    for lit in tree.find_all(exp.Literal):
        if not lit.is_string:
            continue
        v = lit.this.strip("%").lower()
        if len(v) < 3 or v not in suffix:
            continue
        values.append(lit)
    if not values:
        return 0.0
    inside = outside = 0
    for lit in values:
        child = lit
        while child.parent is not None:
            parent = child.parent
            if isinstance(parent, (exp.Not, exp.NEQ)) or (
                isinstance(parent, exp.Except) and child is parent.expression
            ):
                inside += 1
                break
            child = parent
        else:
            outside += 1
    return (0.85 if inside else 0.0) - (1.10 if outside and not inside else 0.0)

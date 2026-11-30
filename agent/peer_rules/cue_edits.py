"""Recognize entity-level DISTINCT and filters whose evidence belongs to another column."""

import re
from sqlglot import exp
from .predicate_edits import tokens, keep_conditions, filter_sources
from .repair_sql import bare
from .semantic_sql import flat_select

COMPARATOR = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)
NOISE = {"is", "has", "of", "the", "and", "a", "in", "by", "flag", "code", "id", "name"}


def entity_distinct(query, catalog, question, unanimous):
    if (
        not unanimous
        or not flat_select(query)
        or query.args.get("group")
        or query.args.get("limit")
        or not query.args.get("distinct")
    ):
        return 0.0
    cols = [bare(e) for e in query.expressions]
    if not cols or len(cols) > 2 or not all(isinstance(c, exp.Column) for c in cols):
        return 0.0
    q = tokens(question)
    if q & {"each", "every", "per", "row", "occurrence", "frequency"}:
        return 0.0
    if query.args.get("joins") or len(cols) != 1 or "all" not in q:
        return 0.0
    where = query.args.get("where")
    if where and any(
        c.name.casefold() != cols[0].name.casefold() for c in where.find_all(exp.Column)
    ):
        return 0.0
    word = tokens(cols[0].name) - NOISE
    category = bool(
        word
        & {
            "director",
            "directed",
            "publisher",
            "category",
            "type",
            "class",
            "country",
            "city",
            "location",
            "brand",
            "role",
            "status",
        }
    )
    if category:
        return 2.05
    return 0.0


def unexplained(query, request):
    if not flat_select(query) or not query.args.get("where"):
        return [], set()
    root = query.args["where"].this.unnest()
    parts = list(root.flatten()) if isinstance(root, exp.And) else [root]
    q = tokens(request.text)
    joined = [
        tokens(c.name) - NOISE
        for j in query.args.get("joins", [])
        if j.args.get("on")
        for c in j.args["on"].find_all(exp.Column)
    ]
    bad = set()
    for i, part in enumerate(parts):
        p = part.unnest()
        if (
            not isinstance(p, COMPARATOR)
            or not isinstance(p.this, exp.Column)
            or not isinstance(p.expression, (exp.Literal, exp.Boolean))
        ):
            continue
        field = tokens(p.this.name) - NOISE
        value = str(p.expression.this).lower()
        if isinstance(p.expression, exp.Boolean) or value in {"true", "false", "0", "1"}:
            if (
                field
                and (len(parts) > 1 and not (field & q))
                and not re.search(r"\b(?:positive|negative|zero|none|null)\b", request.text)
            ):
                bad.add(i)
            elif (
                isinstance(p.expression, exp.Boolean)
                and len(field) >= 2
                and (
                    bool(
                        (
                            field
                            & {
                                "win",
                                "won",
                                "active",
                                "available",
                                "main",
                                "completed",
                                "confirmed",
                            }
                        )
                        - q
                    )
                )
            ):
                bad.add(i)
        elif (
            len(value) >= 3
            and not (field & q)
            and tokens(value) <= q
            and any(len(role) >= 2 and tokens(value) < role and role <= q for role in joined)
        ):
            bad.add(i)
    return parts, bad


def filtered_plans(tree, catalog, request):
    parts, bad = unexplained(tree, request)
    if bad:
        fixed = keep_conditions(tree, parts, set(range(len(parts))) - bad)
        yield from filter_sources(fixed, catalog, request)


def case_safe(anchor, alternative):
    # Natural-language category labels are routinely capitalized differently.
    # Exclude identifier/code comparisons and require an otherwise identical tree.
    from .search_memory import family

    if not alternative.find(exp.Collate) or family(anchor) != family(alternative):
        return False
    fields = [c.this for c in alternative.find_all(exp.Collate) if isinstance(c.this, exp.Column)]
    ids = {"id", "code", "key", "number", "password"}
    roles = {
        "category",
        "genre",
        "class",
        "type",
        "status",
        "gender",
        "sex",
        "day",
        "time",
        "city",
        "position",
        "country",
        "language",
        "role",
        "colour",
        "color",
    }
    return bool(fields) and all(tokens(c.name) & roles and not tokens(c.name) & ids for c in fields)


def membership_aggregate(tree, catalog, request):
    from .relational_edits import join_equality
    from .repair_sql import sources

    if (
        not flat_select(tree)
        or len(tree.args.get("joins", [])) != 1
        or any(tree.args.get(k) for k in ("where", "group", "order", "limit", "having"))
    ):
        return None
    if not re.search(
        r"\b(who|that|which) (?:have|has|had|took|take|used|use|made|own|belong)", request.text
    ):
        return None
    if not all(isinstance(bare(e), (exp.Avg, exp.Sum)) for e in tree.expressions):
        return None
    pairs = join_equality(tree.args["joins"][0])
    if pairs is None:
        return None
    scope = {a.casefold(): t for a, t in catalog.scope(tree).items()}
    if len(scope) != 2:
        return None
    for parent, child in ((pairs.left, pairs.right), (pairs.right, pairs.left)):
        alias = parent.table.casefold()
        child_alias = child.table.casefold()
        if alias not in scope or child_alias not in scope:
            continue
        root, other = scope[alias], scope[child_alias]
        if [n.casefold() for n in catalog.primary[root]] != [parent.name.casefold()]:
            continue
        if not any(
            t == root
            and l.casefold() == child.name.casefold()
            and r.casefold() == parent.name.casefold()
            for t, l, r in catalog.edges[other]
        ):
            continue
        if not all(
            (
                c.table.casefold() == alias
                or (
                    not c.table
                    and len(catalog.options(tree, c.name.casefold())) == 1
                    and c.name.casefold() in catalog.columns[root]
                )
            )
            for e in tree.expressions
            for c in e.find_all(exp.Column)
        ):
            continue
        by_alias = {t.alias_or_name.casefold(): t for t in sources(tree)}
        q = tree.copy()
        q.set("from", exp.From(this=by_alias[alias].copy()))
        q.set("joins", [])
        inner = exp.select(child.copy()).from_(by_alias[child_alias].copy())
        return q.where(parent.copy().isin(query=inner))
    return None


def replace_entity(tree, catalog, request):
    from .repair_sql import local_columns, sources
    from .relational_edits import rebuild_joins

    if not flat_select(tree) or any(bare(e).is_star for e in tree.expressions):
        return
    qwords = tokens(request.text)
    scope = catalog.scope(tree)
    if not scope or len(scope) != len(sources(tree)):
        return
    named = [
        t
        for t in catalog.names
        if t not in scope.values()
        and tokens(catalog.names[t]) - {"of", "in", "and", "the"} <= qwords
    ]
    for source in sources(tree):
        alias = source.alias_or_name
        original = scope[alias]
        if tokens(catalog.names[original]) <= qwords:
            continue
        cols = {
            c.name.lower()
            for c in local_columns(tree)
            if c.table.casefold() == alias.casefold()
            or (
                not c.table
                and len(catalog.options(tree, c.name.lower())) == 1
                and c.name.lower() in catalog.columns[original]
            )
        }
        if not cols:
            continue
        for t in named:
            if not cols <= catalog.columns[t].keys():
                continue
            q = tree.copy()
            dest = next(s for s in sources(q) if s.alias_or_name == alias)
            if not dest.alias:
                dest.set("alias", exp.TableAlias(this=exp.to_identifier(alias, quoted=True)))
            dest.set("this", exp.to_identifier(catalog.names[t], quoted=True))
            yield q
            linked = rebuild_joins(q, catalog)
            if linked is not None:
                yield linked

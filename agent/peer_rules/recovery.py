"""Budgeted fallback proposals from compatible clauses and explicit question constraints."""

from collections import defaultdict
from copy import copy
import re

from sqlglot import exp

from .query_plan import lex, link_tables, mapped, qualified_source
from .repair_sql import bare
from .semantic_sql import COMPARATORS, GENERIC, flat_select


def marker(question):
    return bool(
        re.search(
            r"\b(both|except|never|without|no|neither|at least|at most)\b|"
            r"\bnot (?:have|in|used|been|participate)|n['’]t\b",
            question,
        )
    )


def proposed_catalog(catalog):
    """Supplement incomplete FK metadata with entity-specific references to declared primary keys."""
    augmented = copy(catalog)
    augmented.edges = {t: list(neighbors) for t, neighbors in catalog.edges.items()}
    added = False
    for entity, keys in catalog.primary.items():
        if len(keys) != 1:
            continue
        pk = keys[0]
        pk_name = pk.casefold()
        stem = lex(catalog.names[entity]) - GENERIC
        if not stem:
            continue
        for foreign, cols in catalog.columns.items():
            if foreign == entity or any(dest == entity for dest, _, _ in catalog.edges[foreign]):
                continue
            candidates = []
            for field in cols.values():
                tokens = lex(field)
                same = field.casefold() == pk_name and pk_name not in {
                    "id",
                    "code",
                    "name",
                    "number",
                    "key",
                    "type",
                }
                qualified = (
                    tokens >= stem
                    and bool(tokens & {"id", "code", "key"})
                    and pk_name in ("id", "code", field.casefold())
                )
                if same or qualified:
                    candidates.append((int(same), field))
            if not candidates:
                continue
            candidates.sort(reverse=True)
            if len(candidates) > 1 and candidates[0][0] == candidates[1][0]:
                continue
            field = candidates[0][1]
            augmented.edges[foreign].append((entity, field, pk))
            augmented.edges[entity].append((foreign, pk, field))
            added = True
    return augmented if added else None


def invalid_join_cost(tree):
    if not flat_select(tree):
        return 0.0
    source = tree.args.get("from")
    if source is None:
        return 0.0
    visible = {source.this.alias_or_name.casefold()}
    cost = 0.0
    for j in tree.args.get("joins", []):
        alias = j.this.alias_or_name.casefold()
        visible.add(alias)
        on = j.args.get("on")
        if on is None:
            continue
        refs = {c.table.casefold() for c in on.find_all(exp.Column) if c.table}
        if refs and (alias not in refs or not refs <= visible):
            cost += 1.4
        for eq in on.find_all(exp.EQ):
            if (
                isinstance(eq.left, exp.Column)
                and isinstance(eq.right, exp.Column)
                and eq.left.table
                and eq.left.table.casefold() == eq.right.table.casefold()
                and eq.left.name.casefold() == eq.right.name.casefold()
            ):
                cost += 3.0
    return min(cost, 5.0)


def crossovers(target, donor, catalog):
    if not flat_select(target) or not flat_select(donor):
        return
    source_scope = {a.lower(): t for a, t in catalog.scope(donor).items()}
    dest_scope = catalog.scope(target)
    aliases = {e.alias.lower(): bare(e) for e in donor.expressions if e.alias}

    def move(clause):
        part = clause.copy()
        for c in list(part.find_all(exp.Column)):
            if not c.table and c.name.lower() in aliases:
                c.replace(aliases[c.name.lower()].copy())
        for col in list(part.find_all(exp.Column)):
            options = catalog.options(target, col.name.lower())
            owner = source_scope.get(col.table.lower())
            same = [p for p in options if dest_scope[p[0]] == owner]
            choices = same or options
            if len(choices) != 1:
                return None
            alias, name = choices[0]
            col.replace(exp.column(name, table=alias, quoted=True))
        return part

    for bundle in (("where",), ("group", "having", "order", "limit"), ("where", "group", "having")):
        if not any(donor.args.get(k) for k in bundle):
            continue
        query = target.copy()
        for k in bundle:
            original = donor.args.get(k)
            node = move(original) if original is not None else None
            if original is not None and node is None:
                break
            query.set(k, node)
        else:
            yield query


def leaf_filters(seeds, catalog, request):
    """Transfer only literal predicates that can be attributed to one real schema column."""
    found = {}
    for seed in seeds:
        for select in seed.find_all(exp.Select):
            scope = {a.lower(): t for a, t in catalog.scope(select).items()}
            where = select.args.get("where")
            if where is None:
                continue
            for pred in where.find_all(
                exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Like, exp.In
            ):
                if pred.find_ancestor(exp.Select) is not select:
                    continue
                col = pred.this
                if not isinstance(col, exp.Column):
                    continue
                owners = [
                    t
                    for a, t in scope.items()
                    if col.name.lower() in catalog.columns[t]
                    and (not col.table or col.table.lower() == a)
                ]
                if len(owners) != 1:
                    continue
                t = owners[0]
                vals = pred.expressions if isinstance(pred, exp.In) else [pred.expression]
                for lit in vals:
                    if not isinstance(lit, exp.Literal) or not request.literal_support(lit):
                        continue
                    cls = exp.EQ if isinstance(pred, (exp.In, exp.NEQ)) else type(pred)
                    name = catalog.columns[t][col.name.lower()]
                    built = cls(
                        this=exp.column(name, table=catalog.names[t], quoted=True),
                        expression=lit.copy(),
                    )
                    found.setdefault((t, name, lit.this.casefold()), built)
    # Extract a numeric predicate only when the question names a schema attribute near the bound.
    for word, num, start, end in request.bounds:
        before = lex(" ".join(request.text[:start].split()[-5:]))
        after = lex(" ".join(request.text[end:].split()[:3]))
        eligible = []
        for t, cols in catalog.columns.items():
            for name in cols.values():
                keys = lex(name) - GENERIC
                if not keys or not keys <= before | after:
                    continue
                weight = (1.65 * len(keys & before) + 0.53 * len(keys & after)) / len(
                    keys
                ) + 0.27 * request.table_match(t)
                eligible.append((weight, t, name))
        for score, t, name in sorted(eligible, reverse=True)[:2]:
            if score < 1.1:
                continue
            built = COMPARATORS[word](
                this=exp.column(name, table=catalog.names[t], quoted=True),
                expression=exp.Literal.number(num),
            )
            found.setdefault((t, name, num), built)
    return found


def synthesize(seeds, labels, catalog, request):
    if not labels or any(x is None for x in labels):
        return
    names = {c.name.lower() for lab in labels for c in lab.find_all(exp.Column)}
    available = [t for t, cols in catalog.columns.items() if names <= cols.keys()]
    touched = {t.name.lower() for s in seeds for t in s.find_all(exp.Table)}
    available.sort(key=lambda t: -(request.table_match(t) + 0.43 * int(t in touched)))
    predicates = leaf_filters(seeds, catalog, request)
    negative = bool(re.search(r"\b(without|never|neither|except|no|not)\b|n['’]t\b", request.text))
    paired = "both" in request.tokens and "and" in request.tokens
    aggregate = any(l.find(exp.AggFunc) for l in labels)
    for root in available[:2]:
        outputs = [mapped(l, catalog, lambda _: root) for l in labels]
        if any(o is None for o in outputs):
            continue
        left = exp.select(*[o.copy() for o in outputs]).from_(qualified_source(root, catalog))
        grouped = defaultdict(list)
        for (t, name, value), pred in predicates.items():
            members = [root] if t == root else [root, t]
            join = link_tables(members, catalog)
            if join is None:
                continue
            join.set("expressions", [o.copy() for o in outputs])
            right = join.where(pred.copy())
            if not negative and not paired:
                yield right, 1.11
            if negative and not aggregate:
                yield exp.Except(this=left.copy(), expression=right.copy(), distinct=True), 0.51
            if isinstance(pred, exp.EQ):
                grouped[t, name].append(right)
        if paired and not aggregate:
            for plans in grouped.values():
                if len(plans) == 2:
                    yield exp.Intersect(this=plans[0], expression=plans[1], distinct=True), 0.25
        if not negative or predicates:
            continue
        for dest, l, r in catalog.edges.get(root, ()):
            if dest == root or (dest not in touched and request.table_match(dest) < 0.8):
                continue
            col = exp.column(l, table=catalog.names[root], quoted=True)
            inner = exp.select(exp.column(r, table=catalog.names[dest], quoted=True)).from_(
                qualified_source(dest, catalog)
            )
            yield left.copy().where(col.isin(query=inner).not_()), 0.67
            if not aggregate:
                join = link_tables([root, dest], catalog)
                if join is not None:
                    join.set("expressions", [o.copy() for o in outputs])
                    yield exp.Except(this=left.copy(), expression=join, distinct=True), 0.70

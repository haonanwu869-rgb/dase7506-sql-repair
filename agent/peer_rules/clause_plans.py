"""Compose named predicates in question order and express missing relationships by key."""

import re

from sqlglot import exp

from .predicate_edits import tokens
from .query_plan import link_tables, mapped, qualified_source
from .recovery import leaf_filters
from .semantic_sql import GENERIC


def conjunctions(labels, seeds, catalog, request):
    if not labels or any(e is None for e in labels) or not re.search(r"\bor\b", request.text):
        return
    # Conditions are taken from grounded predicates, independent of their order
    # in the draft. Parentheses follow the language around the explicit "or".
    conditions = leaf_filters(seeds, catalog, request)
    options = {}
    for (t, n, v), p in conditions.items():
        hit = re.search(r"(?<!\w)" + re.escape(v) + r"(?!\w)", request.text)
        if not hit:
            continue
        options.setdefault(t, []).append((hit.start(), hit.end(), n, p))
    needed = {c.name.lower() for e in labels for c in e.find_all(exp.Column)}
    roots = [t for t, cols in catalog.columns.items() if needed <= cols.keys()]
    for table, spans in options.items():
        spans.sort(key=lambda item: (item[0], item[2]))
        if not 2 <= len(spans) <= 4 or len({s[0] for s in spans}) != len(spans):
            continue
        groups = [[spans[0][3]]]
        for prev, nxt in zip(spans, spans[1:]):
            join = request.text[prev[1] : nxt[0]]
            if re.search(r"\bor\b", join):
                groups.append([])
            elif not re.search(r"\b(?:and|but|with|having|whose)\b", join):
                break
            groups[-1].append(nxt[3])
        else:
            if not 2 <= len(groups) <= 3:
                continue
            ordered = sorted(roots, key=lambda t: -(int(t == table) + request.table_match(t)))
            for root in ordered[:2]:
                plan = link_tables([root, table], catalog)
                if plan is None:
                    continue
                out = [mapped(e, catalog, lambda _, owner=root: owner) for e in labels]
                plan.set("expressions", out)
                terms = [exp.and_(*[p.copy() for p in pieces]) for pieces in groups]
                yield plan.where(exp.or_(*[e.copy() for e in terms])), 0.26
                if not any(e.find(exp.AggFunc) for e in labels):
                    branches = [plan.copy().where(e.copy()) for e in terms]
                    result = branches[0]
                    for branch in branches[1:]:
                        result = exp.Union(this=result, expression=branch, distinct=True)
                    yield result, 0.45


def absent_keys(labels, seeds, catalog, request):
    if not labels or any(e is None or not isinstance(e, exp.Column) for e in labels):
        return
    marker = re.search(r"\b(without|never|no|not)\b|n['’]t\b", request.text)
    if not marker:
        return
    head = tokens(request.text[: marker.start()])
    tail = tokens(request.text[marker.end() :])
    tail_content = tail - GENERIC - {"any", "do", "not", "are", "ever", "in", "or", "be"}
    named = [
        t
        for t in catalog.names
        if tokens(catalog.names[t]) - GENERIC and (tokens(catalog.names[t]) - GENERIC) <= tail
    ]
    roots = [
        t
        for t, cols in catalog.columns.items()
        if len(catalog.primary[t]) == 1
        and all(label.name.lower() in cols for label in labels)
        and (tokens(catalog.names[t]) - GENERIC) & head
    ]
    for root in roots[:3]:
        pk = catalog.primary[root][0]
        source = qualified_source(root, catalog)
        base = exp.select(*[mapped(e, catalog, lambda _, owner=root: owner) for e in labels]).from_(
            source
        )
        for t in named:
            if t == root:
                continue
            related = {
                own
                for dest, own, other in catalog.edges[t]
                if dest == root and other.lower() == pk.lower()
            }
            for col in catalog.columns[t].values():
                words = tokens(col) - GENERIC
                # The morphological stem links action/role pairs (manage/manager,
                # advise/advisor). Name matching is confined to the named relation.
                if any(
                    len(a) >= 5 and any(b.startswith(a[:5]) for b in tail_content if len(b) >= 5)
                    for a in words
                ):
                    related.add(col)
            for col in sorted(related):
                key = exp.column(col, table=catalog.names[t], quoted=True)
                inner = exp.select(key.copy()).from_(qualified_source(t, catalog))
                if len(labels) == 1 and labels[0].name.lower() == pk.lower():
                    yield exp.Except(this=base.copy(), expression=inner.copy(), distinct=True), 0.36
                nonnull = inner.where(key.copy().is_(exp.Null()).not_())
                outer = exp.column(pk, table=catalog.names[root], quoted=True)
                yield base.copy().where(outer.isin(query=nonnull).not_()), 0.52

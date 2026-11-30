"""Composable, schema-grounded repairs for entity queries and grouped counts."""

from collections import Counter
import re

from sqlglot import exp

from .repair_sql import bare, local_columns, project, signature, sources, terms
from .relational_edits import join_equality


NUMBERS = dict(zip("zero one two three four five six seven eight nine ten".split(), range(11)))
N = r"(?:\d+(?:\.\d+)?|zero|one|two|three|four|five|six|seven|eight|nine|ten)"
AMOUNT = re.compile(
    rf"\b(at least|at most|no more than|no fewer than|more than|fewer than|"
    rf"greater than|less than|exactly|over|under)\s+({N})\b",
    re.I,
)
COMPARATORS = {
    "at least": exp.GTE,
    "no fewer than": exp.GTE,
    "at most": exp.LTE,
    "no more than": exp.LTE,
    "more than": exp.GT,
    "greater than": exp.GT,
    "over": exp.GT,
    "fewer than": exp.LT,
    "less than": exp.LT,
    "under": exp.LT,
    "exactly": exp.EQ,
}
GENERIC = {
    "id",
    "name",
    "code",
    "number",
    "record",
    "detail",
    "of",
    "the",
    "in",
    "ref",
    "has",
    "and",
    "with",
    "a",
    "to",
    "by",
}
PRESERVE_EMPTY = re.compile(r"\b(including|without|even (?:if|those)|zero|no |never|not any)")


def numeric(text):
    return str(NUMBERS.get(text.lower(), text))


class Request:
    def __init__(self, question):
        self.text = question.lower()
        self.tokens = terms(question)
        self.numbers = {numeric(x.lower()) for x in re.findall(rf"\b{N}\b", self.text)}
        self.quoted = {s.strip().casefold() for s in re.findall(r"""["']([^"']+)["']""", question)}
        self.bounds = [
            (m[1], numeric(m[2]), m.start(), m.end()) for m in AMOUNT.finditer(self.text)
        ]
        self.unique = bool(re.search(r"\b(unique|different|distinct|variet\w*)\b", self.text))
        self.entity = terms(
            re.split(
                r"\b(?:who|that|whose|where|with|which have|having|for each|"
                r"ordered|sorted|by the|from which)\b",
                self.text,
                maxsplit=1,
            )[0]
        )

    def table_match(self, name):
        specific = terms(name) - GENERIC
        if not specific:
            return 0.0
        matched = specific & self.tokens
        return (len(matched) + 0.6 * len(specific & self.entity)) / len(specific)

    def literal_support(self, literal):
        if isinstance(literal, exp.Boolean):
            return bool(re.search(r"\b(yes|no|true|false|is|are|has|have|did)\b", self.text))
        raw = str(literal.this).strip("% _").casefold()
        if not raw or raw in {"0", "1", "yes", "no", "y", "n", "m", "f", "t"}:
            return True
        if not literal.is_string:
            return raw in self.numbers
        if raw in self.text or raw in self.quoted:
            return True
        tokens = terms(raw)
        if tokens and tokens <= self.tokens:
            return True
        if any(
            len(w) >= 4 and any(t.startswith(w[: max(4, len(w) - 2)]) for t in self.tokens)
            for w in tokens
        ):
            return True
        return False


def visible_projection(select, catalog):
    scope = {a.lower(): t for a, t in catalog.scope(select).items()}
    result = []
    for expr in select.expressions:
        item = bare(expr)
        if not item.is_star:
            result.append(signature(expr))
        elif isinstance(item, exp.Column) and item.table.lower() in scope:
            result.extend(catalog.columns[scope[item.table.lower()]])
        elif (
            isinstance(item, exp.Star)
            and scope
            and not any(j.args.get("using") or j.method for j in select.args.get("joins", ()))
        ):
            for table in scope.values():
                result.extend(catalog.columns[table])
        else:
            result.append("*")
    return result


def flat_select(tree):
    return (
        isinstance(tree, exp.Select)
        and not tree.args.get("with")
        and len(list(tree.find_all(exp.Select))) == 1
    )


def grounding_score(tree, catalog, request):
    """Prefer named entities and predicates supported by the question and active scope."""
    value = 0.0
    if not tree.args.get("with"):
        missing = sum(t.name.lower() not in catalog.names for t in tree.find_all(exp.Table))
        value -= 3.0 * min(2, missing)
    if not isinstance(tree, exp.Select):
        return value
    where = tree.args.get("where")
    if where:
        unsupported = sum(not request.literal_support(v) for v in where.find_all(exp.Literal))
        value -= 0.83 * min(3, unsupported)
    if not flat_select(tree):
        return value
    scope = {a.lower(): t for a, t in catalog.scope(tree).items()}
    if len(scope) != len(sources(tree)):
        return value
    aliases = {x.alias.lower() for x in tree.expressions if x.alias}
    invalid = 0
    for c in local_columns(tree):
        name, a = c.name.lower(), c.table.lower()
        if c.is_star or (not a and name in aliases):
            continue
        if a:
            if a not in scope or name not in catalog.columns[scope[a]]:
                invalid += 1
        else:
            owners = [t for t in scope.values() if name in catalog.columns[t]]
            if len(owners) != 1 and not (not owners and c.this.args.get("quoted")):
                invalid += 1
    value -= 2.9 * min(2, invalid)
    if not scope:
        return value
    value += 0.34 * max(request.table_match(t) for t in scope.values())
    for e in tree.expressions:
        for c in bare(e).find_all(exp.Column):
            owner = scope.get(c.table.lower())
            if owner and len(catalog.options(tree, c.name.lower())) > 1:
                value += 0.28 * request.table_match(owner) / max(1, len(tree.expressions))
    mixed = any(e.find(exp.AggFunc) for e in tree.expressions) and any(
        not e.find(exp.AggFunc) for e in tree.expressions
    )
    if mixed and not tree.args.get("group") and not tree.args.get("limit"):
        value -= 1.5
    if tree.args.get("having"):
        for pred in tree.args["having"].find_all(exp.Binary):
            if isinstance(pred.left, exp.Count) and isinstance(pred.right, exp.Literal):
                for word, number, _, _ in request.bounds:
                    if pred.right.this == number:
                        value += 0.67 if isinstance(pred, COMPARATORS[word]) else -0.85
    return value


def ordinary_joins(tree):
    return (
        flat_select(tree)
        and tree.args.get("joins")
        and all(isinstance(node, exp.Table) for node in sources(tree))
    )


def inner_version(tree, request):
    if not ordinary_joins(tree) or PRESERVE_EMPTY.search(request.text):
        return None
    if not any(join.side == "LEFT" for join in tree.args["joins"]):
        return None
    if tree.args.get("where") and tree.args["where"].find(exp.Null) is not None:
        return None
    query = tree.copy()
    for join in query.args["joins"]:
        if join.side == "LEFT":
            join.set("side", None)
            join.set("kind", None)
    return query


def prune_joins(tree, catalog, request, keep_named):
    """Peel unused leaves of an inner equijoin tree; retain all connector tables."""
    if not ordinary_joins(tree) or any(bare(e).is_star for e in tree.expressions):
        return None
    scope = {a.lower(): t for a, t in catalog.scope(tree).items()}
    tables = {t.alias_or_name.lower(): t for t in sources(tree)}
    if len(scope) != len(sources(tree)):
        return None
    edges = []
    for j in tree.args["joins"]:
        p = join_equality(j)
        if p is None:
            return None
        a, b = p.left.table.lower(), p.right.table.lower()
        if a == b or a not in scope or b not in scope:
            return None
        edges.append((a, b, p))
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
    if keep_named:
        needed.update(a for a, t in scope.items() if request.table_match(t) >= 0.95)
    if not needed:
        needed.add(max(scope, key=lambda a: request.table_match(scope[a])))
    alive = set(scope)
    while len(alive) > 1:
        degree = Counter(x for a, b, _ in edges if a in alive and b in alive for x in (a, b))
        dead = next((a for a in scope if a in alive and a not in needed and degree[a] == 1), None)
        if dead is None:
            break
        alive.remove(dead)
    if len(alive) == len(scope):
        return None
    query = tree.copy()
    first = next(a for a in scope if a in alive)
    query.set("from", exp.From(this=tables[first].copy()))
    query.set("joins", [])
    linked = {first}
    while linked != alive:
        edge = next(
            ((a, b, p) for a, b, p in edges if {a, b} <= alive and (a in linked) != (b in linked)),
            None,
        )
        if edge is None:
            return None
        a, b, p = edge
        new = b if a in linked else a
        linked.add(new)
        query.append("joins", exp.Join(this=tables[new].copy(), on=p.copy()))
    return query


def count_rows(tree, request):
    if not isinstance(tree, exp.Select) or request.unique:
        return None
    query = tree.copy()
    changed = False
    for clause in ("having", "order"):
        expr = query.args.get(clause)
        if expr is None:
            continue
        for count in expr.find_all(exp.Count):
            if not isinstance(count.this, exp.Star):
                count.set("this", exp.Star())
                changed = True
    return query if changed else None


def grouping(tree, catalog, request):
    if not flat_select(tree):
        return
    dims = [
        bare(e) for e in tree.expressions if isinstance(bare(e), exp.Column) and not bare(e).is_star
    ]
    if not dims:
        return
    group = tree.args.get("group")
    count_projection = any(isinstance(bare(e), exp.Count) for e in tree.expressions)
    if group or (count_projection and ("each" in request.tokens or "per" in request.tokens)):
        q = tree.copy()
        q.set("group", exp.Group(expressions=[d.copy() for d in dims]))
        yield q, 0.50
        for dim in dims[:1]:
            owners = catalog.options(tree, dim.name.lower())
            if dim.table:
                owners = [(a, c) for a, c in owners if a.lower() == dim.table.lower()]
            if len(owners) == 1:
                a = owners[0][0]
                table = catalog.scope(tree)[a]
                keys = catalog.primary[table]
                if keys:
                    q = tree.copy()
                    q.set(
                        "group",
                        exp.Group(expressions=[exp.column(k, table=a, quoted=True) for k in keys]),
                    )
                    yield q, 0.48
    for word, number, start, finish in request.bounds:
        after = request.text[finish:].lstrip()
        rel = request.text[max(0, start - 55) : start]
        count_context = tree.args.get("having") or re.search(
            r"\b(have|has|had|with|in|attend\w*|"
            r"attract\w*|participat\w*|appear\w*|start\w*|end\w*|occur\w*|won|built|"
            r"hold\w*|number of|count of)\s*(?:at|in)?\s*$",
            rel,
        )
        if not count_context or (not after and not tree.args.get("having")):
            continue
        q = tree.copy()
        if not group:
            q.set("group", exp.Group(expressions=[d.copy() for d in dims]))
        q.set("distinct", None)
        condition = COMPARATORS[word](
            this=exp.Count(this=exp.Star()), expression=exp.Literal.number(number)
        )
        q.set("having", exp.Having(this=condition))
        yield q, 0.45


def remove_unsupported_filters(tree, request):
    if not flat_select(tree) or not tree.args.get("where"):
        return
    root = tree.args["where"].this.unnest()
    parts = list(root.flatten()) if isinstance(root, exp.And) else [root]
    for i, part in enumerate(parts):
        values = list(part.find_all(exp.Literal))
        unsupported = any(not request.literal_support(lit) for lit in values)
        boolean_flag = bool(part.find(exp.Boolean))
        if not unsupported and not boolean_flag:
            continue
        q = tree.copy()
        others = [p.copy() for j, p in enumerate(parts) if i != j]
        q.set("where", exp.Where(this=exp.and_(*others)) if others else None)
        yield q


def scalar_extrema(tree, request):
    query = tree.copy()
    changed = False
    for comparison in list(query.find_all(exp.GT, exp.GTE, exp.LT, exp.LTE)):
        right = comparison.right
        all_rows = isinstance(right, exp.All)
        if isinstance(right, (exp.Any, exp.All)):
            sub = right.this.unnest()
        elif isinstance(right, exp.Subquery) and re.search(r"\b(all|every|any)\b", request.text):
            sub = right.unnest()
            all_rows = bool(re.search(r"\b(all|every)\b", request.text))
        else:
            continue
        if (
            not isinstance(sub, exp.Select)
            or len(sub.expressions) != 1
            or sub.args.get("group")
            or not isinstance(bare(sub.expressions[0]), exp.Column)
        ):
            continue
        is_greater = isinstance(comparison, (exp.GT, exp.GTE))
        agg = exp.Max if is_greater == all_rows else exp.Min
        s = sub.copy()
        s.set("expressions", [agg(this=bare(sub.expressions[0]).copy())])
        comparison.set("expression", s.subquery())
        changed = True
    return query if changed else None


def alternative_bindings(tree, catalog, request):
    if not flat_select(tree):
        return
    for i, e in enumerate(tree.expressions):
        body = bare(e)
        if not isinstance(body, exp.Column) or body.is_star:
            continue
        options = catalog.options(tree, body.name.lower())
        if len(options) < 2:
            continue
        for alias, name in options:
            if alias.lower() == body.table.lower():
                continue
            q = tree.copy()
            copy = q.expressions[i]
            if isinstance(copy, exp.Alias):
                copy.set("this", exp.column(name, table=alias, quoted=True))
            else:
                q.expressions[i].replace(exp.column(name, table=alias, quoted=True))
            yield q, 0.60


def scans(tree, labels, catalog, request):
    """Build from a real relation and transplant only clauses valid in its scope."""
    if not labels or any(l is None for l in labels):
        return
    needed = {c.name.lower() for e in labels for c in e.find_all(exp.Column)}
    scope = catalog.scope(tree)
    pos = {t: i for i, t in enumerate(scope.values())}
    choices = [
        t
        for t in catalog.names
        if needed <= catalog.columns[t].keys()
        and (needed or t in pos or request.table_match(t) >= 0.75)
    ]

    def quality(t):
        mention = request.table_match(t)
        return (mention + (0.36 if t in pos else 0.0), -pos.get(t, 20))

    choices.sort(key=quality, reverse=True)
    base_scans = {}
    for index, table in enumerate(choices[:3]):
        source = exp.Table(this=exp.to_identifier(catalog.names[table], quoted=True))
        scan = project(exp.select("*").from_(source), labels, catalog, request.tokens)
        if scan is None:
            continue
        base_scans[table] = scan
        relation_cost = max(0.60, 1.80 - 0.43 * request.table_match(table) + 0.14 * index)
        yield scan, relation_cost
        for grouped, penalty in grouping(scan, catalog, request):
            yield grouped, relation_cost - 0.34 + penalty
        if not isinstance(tree, exp.Select):
            continue
        q = scan.copy()
        moved = False
        for key in ("where", "group", "having", "order", "limit"):
            part = tree.args.get(key)
            if part is None or part.find(exp.Select):
                continue
            part = part.copy()
            columns = list(part.find_all(exp.Column))
            if not all(c.name.lower() in catalog.columns[table] for c in columns):
                continue
            for c in columns:
                c.set("table", None)
            q.set(key, part)
            moved = True
        if moved:
            yield q, relation_cost - 0.42
            for grouped, penalty in grouping(q, catalog, request):
                yield grouped, relation_cost + penalty
    named = [t for t in base_scans if request.table_match(t) >= 1.0 and terms(t) & request.entity]
    if (
        len(named) == 2
        and "and" in request.tokens
        and "both" not in request.tokens
        and not any(l.find(exp.AggFunc) for l in labels)
    ):
        yield (
            exp.Union(
                this=base_scans[named[0]].copy(),
                expression=base_scans[named[1]].copy(),
                distinct=True,
            ),
            1.05,
        )

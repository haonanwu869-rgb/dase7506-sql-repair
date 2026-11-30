"""Build scalar comparisons, grouping dimensions and ordering from question and schema."""

import re

from sqlglot import exp

from .predicate_edits import tokens
from .query_plan import qualified_source
from .repair_sql import bare, project
from .semantic_sql import flat_select

LOW = r"lowest|youngest|smallest|cheapest|shortest|earliest|minimum|least recent"
HIGH = r"highest|oldest|largest|greatest|longest|latest|most recent(?:ly)?|maximum"
COMPARATIVE = re.compile(
    r"\b(older|younger|higher|lower|greater|less|larger|smaller|more|fewer|longer|shorter|"
    r"taller|heavier|lighter|cheaper|more expensive|before|after|above|below)\b"
    r"(?:\s+\w+){0,3}?\s+(?:(?:than|tahn)\s+)?(?:the\s+)?(average|mean|any|every|all)\b"
)
GENERIC = {
    "a",
    "an",
    "of",
    "in",
    "by",
    "the",
    "for",
    "its",
    "their",
    "as",
    "order",
    "value",
    "number",
    "total",
    "id",
    "key",
    "code",
}
ASCENDING = {
    "younger",
    "lower",
    "less",
    "smaller",
    "fewer",
    "shorter",
    "lighter",
    "cheaper",
    "before",
    "below",
}
ROLE = {"job", "occupation", "profession", "position", "role", "type", "category", "title"}


def column_ref(alias, name):
    return exp.column(name, table=alias, quoted=True)


def related(word):
    if word in {"older", "younger", "oldest", "youngest"}:
        return {"age"}
    if word in {"cheaper", "cheapest", "more expensive"}:
        return {"price", "cost", "rate"}
    if word in {
        "earliest",
        "latest",
        "most recent",
        "most recently",
        "least recent",
        "before",
        "after",
    }:
        return {"date", "year", "time"}
    if word in {"longer", "shorter", "longest", "shortest"}:
        return {"length", "duration"}
    if word in {"heavier", "lighter"}:
        return {"weight"}
    if word == "taller":
        return {"height"}
    return set()


def support(name, near, specific):
    words = tokens(name)
    if words & {"id", "code", "key"} and not words & specific and not near & {"id", "code", "key"}:
        return -2
    metric = words - GENERIC
    if not metric:
        metric = words
    exact = metric & near
    result = 1.25 * len(exact) / max(1, len(metric)) + 0.38 * len(exact)
    result += 1.45 if words & specific else 0
    return result


class MeasureIntent:
    def __init__(self, request):
        text = request.text
        self.text = text
        self.compare = COMPARATIVE.search(text)
        self.extreme = re.search(rf"\b({HIGH}|{LOW})\b", text)
        self.alpha = re.search(
            r"\balphabetical(?:ly)?\s+(?:order(?:ed)?\s+)?(?:of|by)\s+(?:(?:their|the|its)\s+)?([a-z_]+)",
            text,
        )
        self.dimension = re.search(
            r"\b(?:for each|per|group(?:ed)? by)\s+(?:the\s+)?([a-z_]+)", text
        )
        self.avg = re.search(
            r"\b(?:average|mean|avg)\s+(?:of\s+)?(?:the\s+)?([a-z_]+(?:\s+[a-z_]+)?)", text
        )
        self.count_rank = bool(
            re.search(
                r"\b(?:number of|count of|most common|most frequent|most popular|fewest|how often)\b",
                text,
            )
        )
        self.near = set()
        self.specific = set()
        event = self.compare or self.extreme
        if event:
            self.near = tokens(
                " ".join(text[: event.start()].split()[-3:] + text[event.end() :].split()[:5])
            )
            self.specific = related(event[1])
        self.active = bool(self.compare or self.extreme or self.alpha or self.dimension or self.avg)

    def score(self, tree):
        if not isinstance(tree, exp.Select):
            return 0.0
        value = 0.0
        if self.alpha and tree.args.get("order"):
            k = tree.args["order"].expressions[0].this
            if isinstance(k, exp.Column):
                names = tokens(k.name)
                if names & {"id", "code", "key"} and not tokens(self.alpha[1]) & {
                    "id",
                    "code",
                    "key",
                }:
                    value -= 1.50
                elif names & tokens(self.alpha[1]):
                    value += 0.80
        if self.compare and self.compare[2] in {"average", "mean"}:
            if (
                tree.args.get("where")
                and tree.args["where"].find(exp.Avg)
                and tree.args["where"].find(exp.Subquery)
            ):
                value += 1.1
        if self.extreme and not self.count_rank and not self.compare:
            order = tree.args.get("order")
            if (
                order
                and tree.args.get("limit")
                and order.expressions
                and isinstance(order.expressions[0].this, exp.Column)
            ):
                col = order.expressions[0].this
                fit = support(col.name, self.near, self.specific)
                if fit > 0:
                    value += min(0.67, 0.27 * fit)
            elif tree.args.get("where") and tree.args["where"].find(exp.Min, exp.Max):
                value += 0.38
        if self.avg:
            words = tokens(self.avg[1]) - GENERIC
            for agg in tree.find_all(exp.Avg):
                col = agg.find(exp.Column)
                if words and col and tokens(col.name) & words:
                    value += 0.45
                    break
        return value


def measure_options(table, catalog, intent):
    ranked = []
    for col in catalog.columns[table].values():
        score = support(col, intent.near, intent.specific)
        if score >= 1.25:
            ranked.append((score, col))
    return sorted(ranked, key=lambda x: (-x[0], x[1]))[:3]


def aggregate_edits(seed, catalog, intent):
    if not flat_select(seed):
        return
    scope = catalog.scope(seed)
    if not scope:
        return
    variants = [(seed, 0.0)]
    if intent.avg:
        wanted = tokens(intent.avg[1]) - {"of", "for", "the", "by", "in", "is"}
        for aq in seed.find_all(exp.Avg):
            col = aq.find(exp.Column)
            if col is None:
                continue
            owners = catalog.options(seed, col.name.lower())
            if col.table:
                owners = [(a, n) for a, n in owners if a.casefold() == col.table.casefold()]
            if len(owners) != 1:
                continue
            a, _ = owners[0]
            old_fit = len(tokens(col.name) & wanted)
            alternatives = sorted(
                (len(tokens(n) & wanted), n)
                for n in catalog.columns[scope[a]].values()
                if len(tokens(n) & wanted) > old_fit and not tokens(n) & {"id", "code"}
            )
            for _, new in alternatives[-2:]:
                q = seed.copy()
                for ag in q.find_all(exp.Avg):
                    c = ag.find(exp.Column)
                    if c is not None and c.name.casefold() == col.name.casefold():
                        c.replace(column_ref(a, new))
                yield q, 0.28
                variants.append((q, 0.28))
            break
    if not intent.dimension or not seed.args.get("group"):
        return
    wanted = tokens(intent.dimension[1])
    choices = []
    for a, t in scope.items():
        for n in catalog.columns[t].values():
            words = tokens(n)
            if wanted <= words:
                choices.append((int(words == wanted) + int("id" in words), a, n))
    for _, a, n in sorted(choices, reverse=True)[:3]:
        for query, cost in variants:
            q = query.copy()
            col = column_ref(a, n)
            q.set("group", exp.Group(expressions=[col]))
            yield q, 0.33 + cost
            original = query.args["group"].expressions
            if original and all(
                col.name.casefold() != c.name.casefold()
                for v in original
                for c in v.find_all(exp.Column)
            ):
                q = q.copy()
                q.set("group", exp.Group(expressions=[e.copy() for e in original] + [col.copy()]))
                yield q, 0.49 + cost


def alpha_edits(seed, catalog, intent):
    if not intent.alpha or not flat_select(seed):
        return
    scope = catalog.scope(seed)
    if not scope:
        return
    target = tokens(intent.alpha[1])
    if target & {"id", "code", "number"}:
        return
    choices = []
    for t, cols in catalog.columns.items():
        t_words = tokens(catalog.names[t])
        for n in cols.values():
            if not re.search("TEXT|CHAR|CLOB", catalog.types[t][n.lower()]):
                continue
            words = tokens(n)
            if words & {"id", "key", "code"} or not (
                target <= words or (target <= t_words and words & {"detail", "name", "title"})
            ):
                continue
            fit = (
                1.0 * int(target <= words)
                + 0.75 * int(target == t_words)
                + 0.25 * int(t in scope.values())
            )
            choices.append((fit, t, n))
    for _, table, col in sorted(choices, reverse=True)[:3]:
        q = seed.copy()
        if table not in scope.values() and not catalog.connect(q, col.lower(), tokens(intent.text)):
            continue
        owners = [a for a, t in catalog.scope(q).items() if t == table]
        if len(owners) != 1:
            continue
        desc = bool(re.search(r"\b(reverse|descending)\b", intent.text))
        ordered = column_ref(owners[0], col)
        q.set("order", exp.Order(expressions=[ordered.desc() if desc else ordered.asc()]))
        yield q, 0.22


def scalar_equivalent(seed, ordered, intent):
    if (
        ordered
        or not intent.extreme
        or not flat_select(seed)
        or not seed.args.get("limit")
        or seed.args.get("group")
    ):
        return None
    order = seed.args.get("order")
    if (
        not order
        or len(order.expressions) != 1
        or not isinstance(order.expressions[0].this, exp.Column)
    ):
        return None
    lim = seed.args["limit"].expression
    if not isinstance(lim, exp.Literal) or lim.this != "1" or seed.args.get("offset"):
        return None
    element = order.expressions[0]
    metric = element.this
    aliases = {e.alias.lower() for e in seed.expressions if e.alias}
    if not metric.table and metric.name.lower() in aliases:
        return None
    inner = seed.copy()
    outer = seed.copy()
    for q in (inner, outer):
        q.set("order", None)
        q.set("limit", None)
    inner.set("distinct", None)
    inner.set(
        "expressions", [(exp.Max if element.args.get("desc") else exp.Min)(this=metric.copy())]
    )
    return outer.where(metric.copy().eq(inner.subquery()))


def scalar_plans(labels, seeds, catalog, request, intent, ordered):
    if not labels or any(e is None for e in labels) or not (intent.compare or intent.extreme):
        return
    if intent.count_rank and not intent.compare:
        return
    required = {c.name.lower() for e in labels for c in e.find_all(exp.Column)}
    touched = {t.name.lower() for q in seeds for t in q.find_all(exp.Table)}
    roots = [
        t
        for t, cols in catalog.columns.items()
        if required <= cols.keys() and (t in touched or request.table_match(t) >= 0.85)
    ]
    choices = []
    for t in roots:
        for metric_score, col in measure_options(t, catalog, intent):
            score = metric_score + 0.51 * request.table_match(t) + 0.35 * int(t in touched)
            choices.append((score, t, col))
    for score, t, col in sorted(choices, reverse=True)[:5]:
        base = project(
            exp.select("*").from_(qualified_source(t, catalog)), labels, catalog, request.tokens
        )
        if base is None:
            continue
        key = column_ref(catalog.names[t], col)
        cost = max(0.26, 1.12 - 0.19 * score)
        if intent.compare:
            relation, quantifier = intent.compare.groups()
            small = relation in ASCENDING
            operator = exp.LT if small else exp.GT
            if quantifier in {"average", "mean"}:
                functions = [(exp.Avg, None)]
            else:
                tail = re.match(
                    r"\s+(?:other\s+)?([a-z][a-z-]*)\b", request.text[intent.compare.end() :]
                )
                if not tail:
                    continue
                literal = tail[1]
                if literal in {"of", "the", "other", "reported", "that", "those", "who", "which"}:
                    continue
                agg = exp.Min if (small == (quantifier in {"all", "every"})) else exp.Max
                roles = [
                    n
                    for n in catalog.columns[t].values()
                    if tokens(n) & ROLE and not tokens(n) & {"id", "code"}
                ]
                functions = [
                    (
                        agg,
                        exp.Lower(this=exp.column(n, table="measure_source", quoted=True)).eq(
                            exp.Literal.string(literal)
                        ),
                    )
                    for n in roles[:3]
                ]
            dims = [bare(e).copy() for e in base.expressions if isinstance(bare(e), exp.Column)]
            for func, condition in functions:
                source = qualified_source(t, catalog).as_("measure_source", table=True)
                inner = exp.select(func(this=column_ref("measure_source", col))).from_(source)
                if condition is not None:
                    inner = inner.where(condition)
                outer = base.copy()
                if dims and any(e.find(exp.AggFunc) for e in labels):
                    outer.set("group", exp.Group(expressions=[d.copy() for d in dims]))
                yield outer.where(operator(this=key.copy(), expression=inner.subquery())), cost
                if intent.dimension and dims:
                    same = inner.copy()
                    for d in dims:
                        same = same.where(column_ref("measure_source", d.name).eq(d.copy()))
                    yield (
                        outer.where(operator(this=key.copy(), expression=same.subquery())),
                        cost + 0.25,
                    )
        elif ordered:
            high = not re.fullmatch(LOW, intent.extreme[1])
            yield (
                base.copy().order_by(key.copy().desc() if high else key.copy().asc()).limit(1),
                cost,
            )
            yield (
                base.copy().order_by(key.copy().asc() if high else key.copy().desc()).limit(1),
                cost + 1.05,
            )
        elif not any(e.find(exp.AggFunc) for e in labels):
            agg = exp.Min if re.fullmatch(LOW, intent.extreme[1]) else exp.Max
            inner = exp.select(agg(this=key.copy())).from_(qualified_source(t, catalog))
            yield base.copy().where(key.copy().eq(inner.subquery())), cost

"""Ground string filters in the entity named by a question and in observed value formats."""

from collections import Counter
import re

from sqlglot import exp

from .repair_sql import sources
from .semantic_sql import flat_select, prune_joins
from .relational_edits import rebuild_joins
from .literal_lookup import predicates


def tokens(text):
    words = re.findall(r"[a-z0-9]+", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text).lower())

    def singular(w):
        if w.endswith("ies") and len(w) > 4:
            return w[:-3] + "y"
        if w.endswith(("sses", "ches", "shes", "xes", "zes")):
            return w[:-2]
        if w.endswith("s") and not w.endswith(("ss", "us", "is")) and len(w) > 3:
            return w[:-1]
        return w

    return {singular(w) for w in words}


def naming_context(question, literal):
    found = re.search(r"(?<!\w)" + re.escape(literal) + r"(?!\w)", question)
    if not found:
        return set(), set()
    prefix = question[: found.start()].rstrip(" '\"")
    prefix = re.sub(r"\b(?:called|named|entitled|known as)$", "", prefix).rstrip()
    after = tokens(" ".join(question[found.end() :].split()[:1]))
    near = re.split(r"\b(?:from|of|in|to|at|with|whose|on|that|for|have|is|are|and|the)\b", prefix)[
        -1
    ]
    return tokens(" ".join(near.split()[-3:])), after


def has_letters(value):
    return (
        isinstance(value, exp.Literal) and value.is_string and re.search("[a-z]", value.this, re.I)
    )


def nocase_query(tree):
    # Only explicit textual literals get a collation. Numeric and column-to-column
    # comparisons keep the original SQLite type affinity and collation.
    if not any(has_letters(v) for v in tree.find_all(exp.Literal)):
        return None
    q = tree.copy()
    changed = False
    for p in q.find_all(exp.EQ, exp.NEQ, exp.In):
        if not p.find_ancestor(exp.Where) or not isinstance(p.this, exp.Column):
            continue
        if isinstance(p, exp.In):
            if (
                p.args.get("query")
                or not p.expressions
                or not all(has_letters(v) for v in p.expressions)
            ):
                continue
        elif not has_letters(p.expression):
            continue
        p.set("this", exp.Collate(this=p.this.copy(), expression=exp.Var(this="NOCASE")))
        changed = True
    return q if changed else None


def text_condition(part):
    p = part.unnest()
    if not isinstance(p, (exp.EQ, exp.NEQ, exp.Like)) or not isinstance(p.this, exp.Column):
        return None
    if not has_letters(p.expression):
        return None
    return p


def filter_sources(query, catalog, request):
    """Remove inner leaf joins made unnecessary by the changed filters."""
    rebuilt = rebuild_joins(query, catalog)
    for q in [query, *([rebuilt] if rebuilt is not None else [])]:
        yield q
        pruned = prune_joins(q, catalog, request, False)
        if pruned is not None:
            yield pruned


def keep_conditions(query, parts, keep):
    q = query.copy()
    selected = [p.copy() for i, p in enumerate(parts) if i in keep]
    q.set("where", exp.Where(this=exp.and_(*selected)) if selected else None)
    return q


def description_strength(table, column, context, qtokens):
    table_words, words = tokens(table), tokens(column)
    # ResName, Department_Name and similar entity labels can all describe a
    # named instance. A qualifier such as "type" needs separate support.
    label = bool(words & {"name", "title", "description", "detail", "label"})
    modifiers = table_words - {"of", "the", "ref", "data", "detail"}
    active = modifiers & context
    if not label or not modifiers or not active:
        return 0.0
    weight = len(active) / len(modifiers)
    unmatched = (modifiers | (words & {"type", "category", "status"})) - qtokens
    return 2.0 * weight - 0.85 * len(unmatched) + (0.40 if words & {"name", "title"} else 0)


def contextual_filters(tree, catalog, request):
    if not flat_select(tree) or not tree.args.get("where"):
        return
    where = tree.args["where"].this.unnest()
    parts = list(where.flatten()) if isinstance(where, exp.And) else [where]
    qtokens = tokens(request.text)
    eligible = {}
    literals = {}
    for i, part in enumerate(parts):
        p = text_condition(part)
        if p is None:
            continue
        eligible[i] = p
        literals[i] = p.expression.this.strip("%").casefold()
    if not eligible:
        return
    scope = catalog.scope(tree)
    if len(scope) != len(sources(tree)):
        return
    all_rows = set(range(len(parts)))
    redundant = set()
    # An unmentioned multiword value where only a stopword or generic schema
    # word occurs in the request is poor evidence for an extra conjunct.
    stop = {"of", "the", "type", "a", "an", "and", "in", "or", "to", "for"}
    for i, lit in literals.items():
        words = tokens(lit)
        if len(words) > 1 and lit not in request.text and len((words - stop) & qtokens) <= 1:
            if len(words & qtokens) < len(words) or not words - stop:
                redundant.add(i)
    # Requiring one named item in two unrelated columns of an AND is usually
    # a copied filter. Each interpretation remains a separate candidate.
    repeated = Counter(literals.values())
    duplicate_groups = [
        [i for i, value in literals.items() if value == lit]
        for lit, count in repeated.items()
        if count > 1 and len(lit) > 2
    ]
    if redundant:
        for q in filter_sources(
            keep_conditions(tree, parts, all_rows - redundant), catalog, request
        ):
            yield q, 0.34
    for group in duplicate_groups:
        for kept in group[:3]:
            slots = all_rows - redundant - (set(group) - {kept})
            for q in filter_sources(keep_conditions(tree, parts, slots), catalog, request):
                yield q, 0.26

    for i, p in eligible.items():
        literal = literals[i]
        at = request.text.find(literal)
        if (
            at < 0
            or len(literal) < 3
            or literal in {"yes", "true", "false", "none"}
            or not isinstance(p, exp.EQ)
        ):
            continue
        near, after = naming_context(request.text, literal)
        if not near:
            continue
        original = catalog.options(tree, p.this.name.lower())
        if p.this.table:
            original = [(a, n) for a, n in original if a.lower() == p.this.table.lower()]
        if len(original) != 1:
            continue
        a0, n0 = original[0]
        specific = tokens(n0) - {"name", "title", "detail", "description"}
        if specific & (near | after):
            continue
        base = description_strength(scope[a0], n0, near, qtokens)
        alternatives = []
        for a, t in scope.items():
            for col in catalog.columns[t].values():
                if not re.search("TEXT|CHAR|CLOB", catalog.types[t][col.lower()]):
                    continue
                strength = description_strength(t, col, near, qtokens)
                if strength >= 2.0 and strength > base + 1.0:
                    alternatives.append((strength, a, col))
        for _, alias, col in sorted(alternatives, reverse=True)[:2]:
            new_parts = [x.copy() for x in parts]
            text_condition(new_parts[i]).set("this", exp.column(col, table=alias, quoted=True))
            for q in filter_sources(keep_conditions(tree, new_parts, all_rows), catalog, request):
                yield q, 0.20


def evidence_format(plan, feedback, request):
    """A real sample distinguishes a stored minute:second string from a scalar."""
    if not feedback.get("ok") or not feedback.get("rows"):
        return None
    observed = {r[0] for r in feedback["rows"] if len(r) == 1 and r[0] is not None}
    tree = plan.tree.copy()
    p = predicates(tree)[plan.index]
    if not isinstance(p, exp.EQ):
        return None
    col = exp.column(plan.column, table=plan.alias, quoted=True)
    minute = re.search(r"\b(\d{1,2})[ -]*min(?:ute)?s?\b", request.text)
    if (
        minute
        and plan.old == minute[1]
        and all(re.fullmatch(r"\d{1,2}:[0-5]\d", str(v)) for v in observed)
    ):
        p.replace(exp.Like(this=col, expression=exp.Literal.string(f"{int(minute[1])}:%")))
        return tree
    domain = {str(v).casefold() for v in observed}
    if domain in ({"0", "1"}, {"y", "n"}, {"yes", "no"}, {"true", "false"}):
        parts = tokens(re.sub(r"[_-]+", " ", plan.old))
        if parts and parts <= tokens(request.text) and plan.old.casefold() not in domain:
            negative = bool(parts & {"never", "not", "no", "false", "inactive", "disabled"})
            signs = {"0", "n", "no", "false"} if negative else {"1", "y", "yes", "true"}
            p.set("this", col)
            p.set("expression", exp.Literal.string(next(iter(signs & domain))))
            return tree
    return None


def filter_alignment(tree, catalog, request):
    if not isinstance(tree, exp.Select) or not tree.args.get("where") or not flat_select(tree):
        return 0.0
    where = tree.args["where"].this.unnest()
    parts = list(where.flatten()) if isinstance(where, exp.And) else [where]
    scope = catalog.scope(tree)
    repeats = Counter()
    value = 0.0
    for part in parts:
        p = text_condition(part)
        if p is None:
            continue
        raw = p.expression.this.strip("%").lower()
        at = request.text.find(raw)
        if at < 0:
            ws = tokens(raw) - {"a", "the", "of", "to", "in", "and"}
            if len(tokens(raw)) >= 2 and len(ws & request.tokens) <= 1 and not ws <= request.tokens:
                value -= 1.0
            continue
        repeats[raw] += 1
        choices = catalog.options(tree, p.this.name.lower())
        if p.this.table:
            choices = [(a, c) for a, c in choices if a.lower() == p.this.table.lower()]
        if len(choices) == 1:
            alias, col = choices[0]
            near, _ = naming_context(request.text, raw)
            value += 0.48 * description_strength(scope[alias], col, near, tokens(request.text))
    value -= 1.20 * sum(max(0, n - 1) for n in repeats.values())
    return value

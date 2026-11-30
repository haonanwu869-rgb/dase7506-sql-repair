"""Verify a missing categorical modifier against a named relation using one public lookup."""

from dataclasses import dataclass
import re

from sqlglot import exp

from .predicate_edits import tokens
from .query_plan import link_tables, mapped, qualified_source
from .repair_sql import render

CATEGORIES = {
    "type",
    "category",
    "status",
    "class",
    "genre",
    "style",
    "format",
    "role",
    "kind",
    "decor",
    "occupation",
    "profession",
    "position",
    "gender",
    "color",
    "colour",
}
SKIP = {
    "all",
    "their",
    "other",
    "more",
    "many",
    "much",
    "fewer",
    "least",
    "most",
    "each",
    "every",
    "any",
    "one",
    "number",
    "name",
    "which",
    "when",
    "what",
    "who",
    "not",
    "the",
    "highest",
    "lowest",
    "have",
    "that",
    "with",
    "without",
    "from",
    "never",
    "total",
    "show",
    "find",
    "give",
    "list",
    "first",
    "last",
    "same",
    "different",
    "these",
    "those",
    "whose",
    "are",
    "his",
    "has",
    "and",
}
NEG = re.compile(r"\b(?:without|never|except|no|not|neither)\b|n['’]t\b")


@dataclass
class Domain:
    table: str
    field: str
    phrase: str
    negative: bool


def propose(seeds, catalog, request):
    used = {
        x.this.strip("%").casefold() for s in seeds for x in s.find_all(exp.Literal) if x.is_string
    }
    mentioned = {t.name.casefold() for s in seeds for t in s.find_all(exp.Table)}
    words = list(re.finditer(r"[a-z]+", request.text))
    choices = []
    for t in catalog.names:
        names = tokens(catalog.names[t]) - {"ref", "of", "to", "in", "the", "and", "detail", "data"}
        if not names or not names & tokens(request.text):
            continue
        for i, word in enumerate(words):
            if not tokens(word[0]) & names or i == 0:
                continue
            modifier = words[i - 1][0]
            if (
                len(modifier) < 3
                or modifier in SKIP
                or modifier in used
                or tokens(modifier) & names
            ):
                continue
            if not re.fullmatch(r"[ -]+", request.text[words[i - 1].end() : word.start()]):
                continue
            if any(modifier in val.split() for val in used):
                continue
            for field in catalog.columns[t].values():
                field_terms = tokens(field)
                semantic = field_terms & CATEGORIES
                if not semantic or not re.search(
                    "TEXT|CHAR|CLOB", catalog.types[t][field.casefold()]
                ):
                    continue
                quality = 0.80 * int(t in mentioned) + len(names & tokens(request.text)) / len(
                    names
                )
                quality += 0.70 * int(
                    bool(
                        (field_terms - {"type", "status", "code", "category", "id", "name"}) & names
                    )
                )
                quality += 0.60 * int(bool(semantic & tokens(request.text)))
                neg = NEG.search(request.text[: words[i - 1].start()])
                choices.append((quality, t, field, modifier, bool(neg)))
    if not choices:
        return None
    _, table, field, phrase, negative = max(choices)
    return Domain(table, field, phrase, negative)


def query(plan, catalog):
    col = exp.column(plan.field, quoted=True)
    term = exp.Literal.string(plan.phrase)
    folded = exp.Lower(this=col.copy())
    rank = (
        exp.case()
        .when(folded.copy().eq(term.copy()), exp.Literal.number(0))
        .else_(exp.Literal.number(1))
    )
    return render(
        exp.select(col.copy())
        .distinct()
        .from_(qualified_source(plan.table, catalog))
        .where(col.copy().is_(exp.Null()).not_())
        .order_by(rank, col.copy())
        .limit(8)
    )


def repairs(plan, feedback, labels, catalog, request):
    if not feedback.get("ok") or any(e is None for e in labels) or not labels:
        return
    matches = {
        r[0]
        for r in feedback["rows"]
        if len(r) == 1 and isinstance(r[0], str) and r[0].casefold() == plan.phrase
    }
    if len(matches) != 1:
        return
    value = next(iter(matches))
    cond = exp.column(plan.field, table=catalog.names[plan.table], quoted=True).eq(
        exp.Literal.string(value)
    )
    cols = {c.name.casefold() for e in labels for c in e.find_all(exp.Column)}
    roots = [t for t in catalog.names if cols <= catalog.columns[t].keys()]
    roots.sort(key=lambda t: -(request.table_match(t) + 0.18 * int(t == plan.table)))
    for root in roots[:3]:
        paths = link_tables([root, plan.table], catalog)
        if paths is None:
            continue
        outputs = [mapped(e, catalog, lambda _, owner=root: owner) for e in labels]
        paths.set("expressions", outputs)
        selected = paths.where(cond.copy())
        if plan.negative and not any(e.find(exp.AggFunc) for e in labels):
            left = exp.select(*[o.copy() for o in outputs]).from_(qualified_source(root, catalog))
            yield exp.Except(this=left, expression=selected, distinct=True)
        elif not plan.negative:
            yield selected

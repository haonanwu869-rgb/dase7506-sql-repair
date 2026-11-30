"""Check explicit count bounds, pattern direction and ambiguous projected column origins."""

import re

from sqlglot import exp

from .query_plan import lex
from .repair_sql import bare
from .semantic_sql import COMPARATORS, N, numeric


def requested_comparison(amount, request):
    bounds = [COMPARATORS[w] for w, n, _, _ in request.bounds if n == amount]
    if bounds:
        return bounds[0] if all(op == bounds[0] for op in bounds) else None
    if amount not in request.numbers:
        return None
    for match in re.finditer(rf"\b({N})\s+([a-z]+)\b", request.text):
        if numeric(match[1]) != amount:
            continue
        prefix = request.text[max(0, match.start() - 25) : match.start()]
        if not re.search(
            r"\b(top|limit|rank|than|least|most|over|under|between|first|last)\s*$", prefix
        ):
            return exp.EQ
    return None


def count_conditions(tree):
    for clause in tree.find_all(exp.Having):
        for node in clause.find_all(exp.EQ, exp.GTE, exp.LTE, exp.GT, exp.LT):
            if (
                isinstance(node.left, exp.Count)
                and isinstance(node.right, exp.Literal)
                and not node.right.is_string
            ):
                yield node


def details(tree, request):
    edits = []
    for i, p in enumerate(count_conditions(tree)):
        op = requested_comparison(p.right.this, request)
        if op is not None and type(p) != op:
            edits.append((i, op))
    if edits:
        q = tree.copy()
        preds = list(count_conditions(q))
        for i, op in edits:
            p = preds[i]
            p.replace(op(this=p.left.copy(), expression=p.right.copy()))
        yield q, 0.18
    if not isinstance(tree, exp.Select):
        return
    order = tree.args.get("order")
    if (
        order
        and len(order.expressions) > 1
        and not re.search(r"\b(then|followed|tie|secondary)\b", request.text)
    ):
        tail = {
            w for k in order.expressions[1:] for c in k.find_all(exp.Column) for w in lex(c.name)
        }
        if not tail or not tail & request.tokens:
            q = tree.copy()
            q.set("order", exp.Order(expressions=[order.expressions[0].copy()]))
            yield q, 0.65
    if tree.args.get("group") and tree.args.get("having") and len(tree.expressions) > 1:
        for e in tree.expressions[:3]:
            if isinstance(bare(e), exp.Column):
                q = tree.copy()
                q.set("group", exp.Group(expressions=[bare(e).copy()]))
                yield q, 0.58
    where = tree.args.get("where")
    if where is None:
        return
    q = tree.copy()
    starts = re.search(r"\b(start\w*|begin\w*) with\b", request.text)
    ends = re.search(r"\b(end\w*|finish\w*) with\b", request.text)
    contains = re.search(r"\b(contain\w*|substring|include\w* the (?:word|letter))\b", request.text)
    changed = False
    if starts or ends or contains:
        for node in list(q.args["where"].find_all(exp.EQ, exp.Like)):
            if (
                not isinstance(node.left, exp.Column)
                or not isinstance(node.right, exp.Literal)
                or not node.right.is_string
            ):
                continue
            lit = node.right.this.strip("%")
            if not lit or lit.casefold() not in request.text:
                continue
            pattern = lit + "%" if starts else "%" + lit if ends else "%" + lit + "%"
            if not isinstance(node, exp.Like) or node.right.this != pattern:
                node.replace(
                    exp.Like(this=node.left.copy(), expression=exp.Literal.string(pattern))
                )
                changed = True
    if changed:
        yield q, 0.27


def precision_score(tree, catalog, request, headers):
    value = 0.0
    for p in count_conditions(tree):
        op = requested_comparison(p.right.this, request)
        if op is not None:
            value += 0.40 if type(p) == op else -1.4
    if not isinstance(tree, exp.Select) or len(tree.expressions) != len(headers):
        return value
    scope = catalog.scope(tree)
    for e, header in zip(tree.expressions, headers):
        c = bare(e)
        if not isinstance(c, exp.Column) or header.lower() != c.name.lower():
            continue
        options = catalog.options(tree, c.name.lower())
        if len({n for _, n in options}) <= 1:
            continue
        exact = [a for a, n in options if n == header]
        if exact and c.table and c.table in scope:
            value += 0.80 if c.table in exact else -0.80
    return value

"""Conservative public-result implications and episode-local failure diversity.

No result is fabricated: implications only skip an unpromising CHECK. Final
answers still require an actual official check. No database is opened here.
"""
from collections import Counter
from functools import lru_cache
from sqlglot import exp
from repair.edits import parse, emit, core


def row_bag(rows):
    """Use the official scorer's typed, six-decimal numeric equivalence."""
    def cell(v):
        if v is None:
            return ('null',)
        if isinstance(v, (int, float)):
            s = str(v) if isinstance(v, int) else format(round(v, 6), '.6f')
            if '.' in s:
                s = s.rstrip('0').rstrip('.')
            return ('number', '0' if s == '-0' else s)
        return ('text', str(v))
    return Counter(tuple(cell(v) for v in row) for row in rows)


@lru_cache(maxsize=4096)
def domain(sql):
    t = parse(sql)
    if not isinstance(t, exp.Select) or t.find(exp.Subquery, exp.SetOperation, exp.Window):
        return None
    if any(t.args.get(k) for k in ('with', 'group', 'having', 'limit', 'offset', 'qualify', 'into')):
        return None
    outputs = [core(p) for p in t.expressions]
    count = len(outputs) == 1 and isinstance(outputs[0], exp.Count) and isinstance(outputs[0].this, exp.Star)
    if any(isinstance(n, exp.Func) and not (count and n is outputs[0]) for n in t.walk()):
        return None
    if not count and not all(isinstance(p, exp.Column) and not p.is_star for p in outputs):
        return None
    # Do not reason about volatile functions, WHERE aliases, or nonliteral expressions.
    where = t.args.get('where')
    predicates = []
    if where:
        body = where.this.unnest()
        parts = list(body.flatten()) if isinstance(body, exp.And) else [body]
        safe = (exp.Column, exp.Literal, exp.Boolean, exp.Null, exp.Identifier,
                exp.Paren, exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE,
                exp.In, exp.Between, exp.Is, exp.Not, exp.Or, exp.And)
        if any(not isinstance(n, safe) for p in parts for n in p.walk()):
            return None
        aliases = {p.alias.casefold() for p in t.expressions if p.alias}
        if any(not c.table and c.name.casefold() in aliases for c in where.find_all(exp.Column)):
            return None
        predicates = [emit(p) for p in parts]
    q = t.copy()
    q.set('where', None)
    q.set('order', None)
    # Keep exact projection, DISTINCT and JOIN/ON: inequality proofs must share them.
    return emit(q), frozenset(predicates), count


def impossible(sql, obs, checks):
    target = domain(sql)
    if target is None:
        return False
    for e in checks:
        fb = e['observation']
        if not fb.get('ok'):
            continue
        known = domain(e['sql'])
        if known is None or known[0] != target[0]:
            continue
        if target[2]:
            rows, goal = fb['rows'], obs['example']['rows']
            if len(rows) != 1 or len(goal) != 1 or len(rows[0]) != 1 or len(goal[0]) != 1:
                continue
            before, need = rows[0][0], goal[0][0]
            if type(before) not in (int, float) or type(need) not in (int, float):
                continue
        else:
            before, need = fb['row_count'], obs['example']['row_count']
        narrower = target[1] >= known[1]
        wider = target[1] <= known[1]
        if (narrower and before < need) or (wider and before > need):
            return True
        if not target[2]:
            actual = row_bag(fb['rows'])
            wanted = row_bag(obs['example']['rows'])
            if narrower and not fb['truncated'] and wanted - actual:
                return True
            if wider and not obs['example']['truncated'] and actual - wanted:
                return True
    return False


@lru_cache(maxsize=4096)
def family(sql):
    t = parse(sql)
    if t is None:
        return sql
    q = t.copy()
    # These are a heuristic family, NOT a semantic equivalence proof.
    for n in list(q.find_all(exp.Lower, exp.Upper, exp.Collate)):
        if n.find_ancestor(exp.Where, exp.Having) and isinstance(n.this, (exp.Column, exp.Literal)):
            if not isinstance(n, exp.Collate) or n.expression.name.upper() == 'NOCASE':
                n.replace(n.this.copy())
    for n in q.find_all(exp.Literal):
        if n.is_string:
            n.set('this', n.this.casefold())
    return emit(q)


def diversify(post, checks):
    failed = Counter(family(e['sql']) for e in checks if not e['observation'].get('matches_example'))
    passed = {family(e['sql']) for e in checks if e['observation'].get('matches_example')}
    return {s: p / (1 + min(4, max(0, failed[family(s)] - 1)))
            if family(s) not in passed else p for s, p in post.items()}

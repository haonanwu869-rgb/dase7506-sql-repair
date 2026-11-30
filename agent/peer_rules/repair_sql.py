"""Typed, schema-grounded edit proposals for the SQLite repair controller."""

import re
from collections import defaultdict, deque
from difflib import SequenceMatcher

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError


DIALECT = "sqlite"
AGGREGATES = {"count": exp.Count, "max": exp.Max, "min": exp.Min, "avg": exp.Avg, "sum": exp.Sum}
IDENT = r"[A-Za-z_]\w*"
LABEL = re.compile(
    rf"(count|min|max|avg|sum)\s*\(\s*(distinct\s+)?(?:{IDENT}\.)?({IDENT}|\*)\s*\)",
    re.I,
)
BLOCKED = (exp.DDL, exp.DML, exp.Command, exp.Into, exp.Pragma, exp.Transaction)


def read_query(sql):
    if not isinstance(sql, str) or not sql.strip() or len(sql.encode()) > 16_000:
        return None
    try:
        statements = sqlglot.parse(sql, read=DIALECT)
        if len(statements) != 1 or not isinstance(statements[0], (exp.Select, exp.SetOperation)):
            return None
        tree = statements[0]
        if any(isinstance(n, BLOCKED) for n in tree.walk()):
            return None
        return tree
    except (SqlglotError, RecursionError, ValueError):
        return None


def render(tree):
    return tree.sql(dialect=DIALECT, comments=False)


def canonical(tree):
    return tree.sql(dialect=DIALECT, normalize=True, comments=False)


def words(text):
    return set(re.findall(r"[a-z0-9]+", text.lower().replace("_", " ")))


def stem(word):
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    return word[:-1] if word.endswith("s") and len(word) > 3 else word


def terms(text):
    return {stem(w) for w in words(text)}


def bare(node):
    return node.unalias()


def signature(node):
    value = bare(node).copy()
    for col in value.find_all(exp.Column):
        col.set("table", None)
        col.set("db", None)
        col.set("catalog", None)
    for identifier in value.find_all(exp.Identifier):
        identifier.set("quoted", False)
    return canonical(value).lower()


def local_columns(tree):
    for node in tree.find_all(exp.Column):
        if node.find_ancestor(exp.Select) is tree:
            yield node


def sources(tree):
    if not isinstance(tree, exp.Select):
        return []
    source = tree.args.get("from")
    items = [source.this] if source else []
    items.extend(j.this for j in tree.args.get("joins", []))
    return items


class Catalog:
    def __init__(self, schema):
        self.names = {t["name"].lower(): t["name"] for t in schema}
        self.columns = {
            t["name"].lower(): {c["name"].lower(): c["name"] for c in t["columns"]} for t in schema
        }
        self.types = {
            t["name"].lower(): {c["name"].lower(): c["type"].upper() for c in t["columns"]}
            for t in schema
        }
        self.primary = {
            t["name"].lower(): [
                c["name"] for c in sorted(t["columns"], key=lambda x: x.get("pk", 0)) if c.get("pk")
            ]
            for t in schema
        }
        self.all_columns = set().union(*(set(cols) for cols in self.columns.values()))
        self.edges = {table: [] for table in self.names}
        for table in schema:
            left = table["name"].lower()
            for key in table.get("foreign_keys", []):
                right = str(key["table"]).lower()
                if (
                    right in self.names
                    and key["from"]
                    and key["to"]
                    and key["from"].lower() in self.columns[left]
                    and key["to"].lower() in self.columns[right]
                ):
                    self.edges[left].append((right, key["from"], key["to"]))
                    self.edges[right].append((left, key["to"], key["from"]))

    def scope(self, tree):
        return {
            t.alias_or_name: t.name.lower()
            for t in sources(tree)
            if isinstance(t, exp.Table) and t.name.lower() in self.names
        }

    def label(self, text):
        # The public header is data. Construct expressions from schema names and
        # a closed aggregate grammar, without evaluating the text as SQL.
        text = text.strip()
        if text.lower() in self.all_columns:
            return exp.column(text)
        match = LABEL.fullmatch(text)
        if match:
            name, distinct, arg = match.groups()
            if arg == "*":
                if distinct or name.lower() != "count":
                    return None
                inside = exp.Star()
            elif arg.lower() in self.all_columns:
                inside = exp.column(arg)
            else:
                return None
            if distinct:
                inside = exp.Distinct(expressions=[inside])
            return AGGREGATES[name.lower()](this=inside)
        return None

    def options(self, tree, column):
        return [
            (alias, self.columns[table][column])
            for alias, table in self.scope(tree).items()
            if column in self.columns[table]
        ]

    def connect(self, tree, column, question_terms):
        """Attach the shortest declared FK path ending at a table with this column."""
        scope = self.scope(tree)
        if not scope or len(scope) != len(sources(tree)):
            return False
        queue = deque((table, alias, []) for alias, table in scope.items())
        seen = set(scope.values())
        choices = []
        while queue:
            table, first_alias, path = queue.popleft()
            if len(path) >= 3:
                continue
            for nxt, left, right in self.edges.get(table, ()):
                if nxt in seen:
                    continue
                seen.add(nxt)
                route = path + [(nxt, left, right)]
                if column in self.columns[nxt]:
                    choices.append(
                        (len(route), -len(terms(nxt) & question_terms), nxt, first_alias, route)
                    )
                else:
                    queue.append((nxt, first_alias, route))
        if not choices:
            return False
        _, _, _, previous, route = min(choices)
        used = {a.lower() for a in scope}
        for dest, left, right in route:
            name = self.names[dest]
            alias = name
            while alias.lower() in used:
                alias += "_r"
            used.add(alias.lower())
            table = exp.Table(this=exp.to_identifier(name, quoted=True))
            if alias != name:
                table = table.as_(alias, table=True)
            predicate = exp.column(left, table=previous, quoted=True).eq(
                exp.column(right, table=alias, quoted=True)
            )
            tree.append("joins", exp.Join(this=table, on=predicate))
            previous = alias
        return True

    def bind(self, target, query, question_terms):
        value = target.copy()
        for col in list(value.find_all(exp.Column)):
            name = col.name.lower()
            options = self.options(query, name)
            if not options and self.connect(query, name, question_terms):
                options = self.options(query, name)
            if not options:
                return None
            prior = [
                c.table.lower()
                for e in query.expressions
                for c in e.find_all(exp.Column)
                if c.name.lower() == name and c.table
            ]
            alias, real = max(
                options,
                key=lambda x: (
                    x[0].lower() in prior,
                    len(terms(self.scope(query)[x[0]]) & question_terms),
                ),
            )
            replacement = exp.column(real, table=alias, quoted=True)
            if col is value:
                value = replacement
            else:
                col.replace(replacement)
        return value


def project(tree, labels, catalog, qterms):
    if not isinstance(tree, exp.Select) or not labels or any(lab is None for lab in labels):
        return None
    query = tree.copy()
    by_expr = defaultdict(deque)
    for expression in query.expressions:
        by_expr[signature(expression)].append(expression)
    new = []
    for lab in labels:
        existing = by_expr[signature(lab)]
        if existing:
            new.append(existing.popleft().copy())
        else:
            node = catalog.bind(lab, query, qterms)
            if node is None:
                return None
            new.append(node)
    old_alias = {e.alias.lower(): bare(e) for e in query.expressions if e.alias}
    kept = {e.alias.lower() for e in new if e.alias}
    for part in ("group", "order", "having"):
        subtree = query.args.get(part)
        if subtree:
            for col in list(subtree.find_all(exp.Column)):
                name = col.name.lower()
                if not col.table and name in old_alias and name not in kept:
                    col.replace(old_alias[name].copy())
    query.set("expressions", new)
    return query


def repair_names(tree, catalog, qterms):
    if not isinstance(tree, exp.Select) or tree.find(exp.Subquery) or tree.args.get("with"):
        return None
    query = tree.copy()
    changed = False
    aliases = {e.alias.lower() for e in query.expressions if e.alias}
    for col in list(local_columns(query)):
        if col.is_star or (not col.table and col.name.lower() in aliases):
            continue
        scope = catalog.scope(query)
        if len(scope) != len(sources(query)):
            return None
        name, qual = col.name.lower(), col.table.lower()
        options = catalog.options(query, name)
        if any(a.lower() == qual for a, _ in options) or (not qual and len(options) == 1):
            continue
        if not options and catalog.connect(query, name, qterms):
            options = catalog.options(query, name)
        if not options:
            available = [
                (a, real)
                for a, t in scope.items()
                for real in catalog.columns[t].values()
                if not qual or a.lower() == qual
            ]
            sims = sorted(
                ((SequenceMatcher(None, name, c.lower()).ratio(), a, c) for a, c in available),
                reverse=True,
            )
            if sims and sims[0][0] >= 0.77 and (len(sims) == 1 or sims[0][0] - sims[1][0] >= 0.055):
                options = [(sims[0][1], sims[0][2])]
        if not options:
            continue
        alias, real = max(options, key=lambda ac: len(terms(catalog.scope(query)[ac[0]]) & qterms))
        col.replace(exp.column(real, table=alias, quoted=True))
        changed = True
    return query if changed else None


def collapse_joins(tree, catalog, qterms):
    """Offer a single-table interpretation only if it can supply every used column."""
    if (
        not isinstance(tree, exp.Select)
        or len(sources(tree)) < 2
        or tree.find(exp.Subquery)
        or tree.args.get("with")
        or any(e.is_star for e in tree.expressions)
    ):
        return None
    query = tree.copy()
    query.set("joins", None)
    aliases = {e.alias.lower() for e in query.expressions if e.alias}
    columns = [
        c
        for c in local_columns(query)
        if not c.is_star and (c.table or c.name.lower() not in aliases)
    ]
    if not columns:
        return None
    qualified = {c.table.lower() for c in columns if c.table}
    if len(qualified) > 1:
        return None
    choices = [
        (a, t)
        for a, t in catalog.scope(tree).items()
        if all(c.name.lower() in catalog.columns[t] for c in columns)
    ]
    if not choices:
        return None
    alias, table = max(
        choices, key=lambda x: (x[0].lower() in qualified, len(qterms & terms(x[1])))
    )
    query.set(
        "from", exp.From(this=exp.Table(this=exp.to_identifier(catalog.names[table], quoted=True)))
    )
    for col in columns:
        col.set("table", None)
    return query


def toggled_distinct(tree):
    if (
        not isinstance(tree, exp.Select)
        or tree.args.get("group")
        or any(e.find(exp.AggFunc) for e in tree.expressions)
    ):
        return None
    query = tree.copy()
    query.set("distinct", None if tree.args.get("distinct") else exp.Distinct())
    return query


def casefold_filter(tree):
    if not isinstance(tree, exp.Select) or not tree.args.get("where"):
        return None
    query = tree.copy()
    changed = False
    for pred in query.args["where"].find_all(exp.EQ):
        if (
            isinstance(pred.left, exp.Column)
            and isinstance(pred.right, exp.Literal)
            and pred.right.is_string
        ):
            pred.set("this", exp.Lower(this=pred.left.copy()))
            pred.set("expression", exp.Lower(this=pred.right.copy()))
            changed = True
    return query if changed else None


def remove_numeric_casts(tree):
    query = tree.copy()
    changed = False
    for cast in list(query.find_all(exp.Cast)):
        if isinstance(cast.this, exp.Column) and cast.to.this in (
            exp.DataType.Type.INT,
            exp.DataType.Type.BIGINT,
            exp.DataType.Type.DOUBLE,
            exp.DataType.Type.FLOAT,
            exp.DataType.Type.DECIMAL,
        ):
            cast.replace(cast.this.copy())
            changed = True
    return query if changed else None


def intersect_filters(tree, question):
    if (
        not isinstance(tree, exp.Select)
        or not tree.args.get("where")
        or tree.args.get("order")
        or tree.args.get("group")
        or tree.args.get("limit")
        or any(e.find(exp.AggFunc) for e in tree.expressions)
        or "both" not in question
    ):
        return None
    condition = tree.args["where"].this.unnest()
    if (
        isinstance(condition, exp.In)
        and len(condition.expressions) == 2
        and all(isinstance(item, exp.Literal) for item in condition.expressions)
    ):
        predicates = [condition.this.copy().eq(item.copy()) for item in condition.expressions]
    elif isinstance(condition, (exp.Or, exp.And)):
        predicates = [condition.left, condition.right]
    else:
        return None
    parts = [tree.copy(), tree.copy()]
    for side, predicate in zip(parts, predicates):
        side.set("where", exp.Where(this=predicate.copy()))
    return exp.Intersect(this=parts[0], expression=parts[1], distinct=True)


def order_extreme(tree):
    # A scalar extremum filter can return ties. A ranked top-one query cannot.
    if (
        not isinstance(tree, exp.Select)
        or tree.args.get("order")
        or tree.args.get("group")
        or not tree.args.get("where")
        or tree.args.get("limit")
    ):
        return None
    pred = tree.args["where"].this.unnest()
    if not isinstance(pred, exp.EQ) or not isinstance(pred.left, exp.Column):
        return None
    sub = pred.right
    if not isinstance(sub, exp.Subquery) or not isinstance(sub.this, exp.Select):
        return None
    inner = sub.this
    if len(inner.expressions) != 1 or inner.args.get("where") or inner.args.get("group"):
        return None
    agg = bare(inner.expressions[0])
    if not isinstance(agg, (exp.Min, exp.Max)) or not isinstance(agg.this, exp.Column):
        return None
    if agg.this.name.lower() != pred.left.name.lower():
        return None
    query = tree.copy()
    query.set("where", None)
    order = pred.left.copy().desc() if isinstance(agg, exp.Max) else pred.left.copy().asc()
    return query.order_by(order).limit(1)


def simple_scan(tree, labels, catalog, qterms):
    """Projection-only fallback grounded in visible columns and candidate table names."""
    if not labels or any(x is None for x in labels) or not isinstance(tree, exp.Select):
        return None
    needed = {c.name.lower() for lab in labels for c in lab.find_all(exp.Column)}
    if not needed:
        return None
    current = set(catalog.scope(tree).values())
    choices = [t for t, cols in catalog.columns.items() if needed <= cols.keys()]
    if not choices:
        return None
    table = max(choices, key=lambda t: (len(terms(t) & qterms), t in current))
    source = exp.Table(this=exp.to_identifier(catalog.names[table], quoted=True))
    return project(exp.select("*").from_(source), labels, catalog, qterms)

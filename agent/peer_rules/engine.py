"""CPU-only, episode-local SQL repair. The grading runner calls create_agent()."""

from collections import Counter
from dataclasses import dataclass, fields, replace
import json
import re

from sqlglot import exp

from .repair_sql import (
    Catalog,
    bare,
    canonical,
    casefold_filter,
    collapse_joins,
    intersect_filters,
    order_extreme,
    project,
    read_query,
    remove_numeric_casts,
    render,
    repair_names,
    signature,
    simple_scan,
    terms,
    toggled_distinct,
)
from .relational_edits import (
    desired_direction,
    exclusion,
    ordering_edits,
    rebuild_joins,
    remove_unused_join_score,
    strip_null_guard,
)
from .value_probe import plan_probe, substitute
from .intent_prior import attributes, preferences
from .evidence import Counts, reordered
from .literal_lookup import apply_lookup, choose_lookup, lookup_sql, predicates
from .query_plan import anchors, anti_set, completeness, grounded_plans, semi_aggregate
from .recovery import crossovers, invalid_join_cost, marker, proposed_catalog, synthesize
from .predicate_edits import contextual_filters, evidence_format, filter_alignment, nocase_query
from .clause_plans import absent_keys, conjunctions
from .grain_plans import fact_counts, grouping_score, limit_score, negation_score, qualifying_groups
from .search_memory import TrialMemory, transfer_value
from . import domain_search
from .monotone import Containment
from .feedback_edits import broaden, alternate_edges, ambiguous_match
from .cue_edits import (
    case_safe,
    entity_distinct,
    unexplained,
    filtered_plans,
    membership_aggregate,
    replace_entity,
)
from .measure_plans import (
    MeasureIntent,
    aggregate_edits,
    alpha_edits,
    scalar_equivalent,
    scalar_plans,
)
from .relationship_score import structural_score
from .precision_edits import details, precision_score
from .semantic_sql import (
    Request,
    alternative_bindings,
    count_rows,
    grounding_score,
    grouping,
    inner_version,
    prune_joins,
    remove_unsupported_filters,
    scalar_extrema,
    scans,
    visible_projection,
)


@dataclass
class Candidate:
    sql: str
    tree: exp.Expression
    score: float


@dataclass(frozen=True)
class Settings:
    use_hints: bool = True
    use_edits: bool = True
    use_probe: bool = True
    use_semantic: bool = True
    use_evidence: bool = True
    use_targeted: bool = True
    use_rescue: bool = True
    use_precision: bool = True
    use_context: bool = True
    use_structure: bool = True
    use_measures: bool = True
    use_grain: bool = True
    use_memory: bool = True
    use_clauses: bool = True
    use_anchor: bool = True
    protect_match: bool = True
    examine_ambiguity: bool = True
    switch_remaining: int = 4
    use_containment: bool = True
    use_feedback_edits: bool = True
    use_domain: bool = True
    use_cues: bool = True
    prior_scale: float = 0.65


def result_key(tree, catalog):
    # Collapse spelling-only variants locally. Keep separate keys for correlated
    # queries, self joins and unknown sources where alias substitution is unsafe.
    if not isinstance(tree, exp.Select) or tree.find(exp.Subquery) or tree.args.get("with"):
        return canonical(tree)
    query = tree.copy()
    scope = catalog.scope(query)
    tables = list(query.find_all(exp.Table))
    if (
        len(list(query.find_all(exp.Select))) > 1
        or not scope
        or len(scope) != len(tables)
        or len(set(scope.values())) != len(scope)
    ):
        return canonical(tree)
    aliases = {a.lower(): t for a, t in scope.items()}
    output_aliases = {e.alias.lower() for e in query.expressions if e.alias}
    used_aliases = set()
    for col in query.find_all(exp.Column):
        name = col.name.lower()
        if not col.table and name in output_aliases:
            used_aliases.add(name)
            continue
        owners = [t for t in scope.values() if name in catalog.columns[t]]
        if col.table:
            table = aliases.get(col.table.lower())
            if table is None or (not col.is_star and name not in catalog.columns[table]):
                return canonical(tree)
        elif len(owners) == 1:
            table = owners[0]
        else:
            return canonical(tree)
        col.set("table", exp.to_identifier(table))
        col.this.set("quoted", False)
    for table in tables:
        table.set("alias", None)
        table.this.set("quoted", False)
    query.set(
        "expressions",
        [
            bare(e).copy() if e.alias.lower() not in used_aliases else e.copy()
            for e in query.expressions
        ],
    )
    return canonical(query)


def compare_feedback(feedback, example):
    """Tie-break failed, executable attempts when the search space is exhausted."""
    if not feedback.get("ok"):
        return (-1, 0.0, 0, 0)
    denominator = max(1, feedback["row_count"], example["row_count"])
    row_error = abs(feedback["row_count"] - example["row_count"]) / denominator
    observed = Counter(tuple(row) for row in feedback["rows"])
    expected = Counter(tuple(row) for row in example["rows"])
    return (
        len(feedback["columns"]) == len(example["columns"]),
        sum((observed & expected).values()) / max(1, sum(expected.values())),
        -row_error,
        1,
    )


class Search:
    def __init__(self, observation, schema, hints, settings):
        self.question = observation["task"]["question"].lower()
        self.qterms = terms(self.question)
        self.request = Request(observation["task"]["question"])
        self.ordered = observation["ordered"]
        self.example = observation["example"]
        self.catalog = Catalog(schema)
        self.labels = [self.catalog.label(c) for c in self.example["columns"]]
        self.wanted = [signature(e) if e is not None else None for e in self.labels]
        self.distinct_intent = bool(
            re.search(r"\b(distinct|unique|different|variety|varieties)\b", self.question)
        )
        self.candidates = {}
        self.key_for_sql = {}
        self.feedback = {}
        self.counts = Counts(self.example["row_count"])
        self.containment = Containment(self.example) if settings.use_containment else None
        self.use_feedback_edits = settings.use_feedback_edits and settings.use_edits
        self.checked_sql = {}
        self.use_edits = settings.use_edits
        self.use_probe = settings.use_probe
        self.use_semantic = settings.use_semantic and settings.use_edits
        self.use_evidence = settings.use_evidence
        self.prior_scale = settings.prior_scale
        self.probe_parent = None
        self.lookup = None
        self.use_context = settings.use_context and settings.use_edits
        self.use_structure = settings.use_structure
        self.measure = (
            MeasureIntent(self.request) if settings.use_measures and settings.use_edits else None
        )
        self.use_grain = settings.use_grain and settings.use_edits
        self.use_clauses = settings.use_clauses and settings.use_edits
        self.trials = TrialMemory() if settings.use_memory else None
        self.folded = set()
        self.folded_origin = {}
        self.use_targeted = settings.use_targeted
        self.use_rescue = settings.use_rescue and settings.use_edits
        self.rescued = False
        self.use_precision = settings.use_precision and settings.use_edits
        self.proposals_ready = False
        self.original = observation["issue_sql"]
        seeds = []
        original = read_query(self.original)
        hint_trees = [read_query(s) for s in hints]
        self.unanimous_distinct = bool(hint_trees) and all(
            isinstance(h, exp.Select) and h.args.get("distinct") for h in hint_trees
        )
        self.use_cues = settings.use_cues and settings.use_edits
        self.use_domain = settings.use_domain and settings.use_probe
        self.domain_plan = None
        self.domain_pending = False
        self.anchors = anchors([original, *hint_trees], self.request)
        self.log_odds = (
            preferences(self.question, self.example, self.ordered, original, hint_trees)
            if self.prior_scale
            else {}
        )
        if original is not None:
            seeds.append((original, self.original, 2.5))
        groups = {}
        for sql, hint in zip(hints, hint_trees):
            if hint is None:
                continue
            key = canonical(hint)
            if key not in groups:
                groups[key] = [hint, sql, 0]
            groups[key][2] += 1
        for hint, sql, count in groups.values():
            seeds.append((hint, sql, 3.1 + 0.08 * min(4, count)))
        self.seeds = list({canonical(tree): tree for tree, _, _ in seeds}.values())
        for tree, sql, prior in seeds:
            self.add(tree, prior, sql)
        if self.use_edits:
            strongest = {}
            for tree, _, prior in seeds:
                key = canonical(tree)
                if key not in strongest or prior > strongest[key][1]:
                    strongest[key] = (tree, prior)
            for tree, prior in strongest.values():
                self.expand(tree, prior)
            if self.use_semantic:
                self.refine(strongest)

    def relevance(self, tree):
        select = tree
        while isinstance(select, exp.SetOperation):
            select = select.left.unnest()
        if not isinstance(select, exp.Select):
            return -10.0
        projected = (
            visible_projection(select, self.catalog)
            if self.use_semantic
            else [signature(e) for e in select.expressions]
        )
        scope = self.catalog.scope(select)
        if projected == ["*"] and len(scope) == 1:
            projected = list(self.catalog.columns[next(iter(scope.values()))])
        matched = sum(
            have == want for have, want in zip(projected, self.wanted) if want is not None
        )
        known = sum(want is not None for want in self.wanted)
        value = 4.5 * matched / max(1, known)
        value -= 1.5 * min(3, abs(len(self.wanted) - len(projected)))
        order = tree.find(exp.Order) is not None
        if self.ordered != order:
            value -= 1.65 if self.ordered or tree.find(exp.Limit) else 0.35
        distinct = tree.find(exp.Distinct) is not None
        if self.distinct_intent:
            value += 0.95 if distinct or select.args.get("group") else -0.45
        elif select.args.get("distinct"):
            value -= 1.05
        if tree.find(exp.Cast) and not self.qterms.intersection(
            {"cast", "round", "integer", "convert"}
        ):
            value -= 0.57
        if self.ordered and select.args.get("order"):
            intended = desired_direction(self.question)
            first = select.args["order"].expressions[0]
            if intended is not None and bool(first.args.get("desc")) != intended:
                value -= 0.8
        if (
            not self.qterms.intersection({"null", "missing", "known", "available"})
            and strip_null_guard(select) is not None
        ):
            value -= 0.72
        if "both" in self.qterms and tree.find(exp.Intersect):
            value += 1.2
        if re.search(r"\b(except|but not|neither)\b", self.question) and tree.find(exp.Except):
            value += 0.9
        for t in set(scope.values()):
            if terms(t) & self.qterms:
                value += 0.10
        value -= 0.10 * len(select.args.get("joins", ()))
        value -= remove_unused_join_score(select, self.catalog, self.qterms, self.question)
        if self.use_cues:
            value += entity_distinct(
                tree, self.catalog, self.question, self.unanimous_distinct
            ) - 1.32 * len(unexplained(tree, self.request)[1])
        if self.use_grain:
            value += (
                grouping_score(tree, self.catalog, self.request)
                + negation_score(tree, self.request)
                + limit_score(tree, self.request)
            )
        if self.measure and self.measure.active:
            value += self.measure.score(tree)
        if self.use_context:
            value += filter_alignment(tree, self.catalog, self.request)
        if self.use_structure:
            value += structural_score(
                tree, self.catalog, self.request, self.ordered, self.example["columns"]
            )
        if self.log_odds:
            value += self.prior_scale * sum(
                self.log_odds[flag] for flag in sorted(attributes(tree))
            )
        if self.use_semantic:
            value += grounding_score(tree, self.catalog, self.request)
            value += completeness(tree, self.request, self.anchors)
        return value

    def refine(self, seeds):
        roots = {}

        def remember(tree, prior):
            if tree is not None:
                key = canonical(tree)
                if key not in roots or roots[key][1] < prior:
                    roots[key] = (tree, prior)

        for tree, prior in seeds.values():
            remember(tree, prior)
            remember(project(tree, self.labels, self.catalog, self.qterms), prior - 0.22)
            for scan, cost in scans(tree, self.labels, self.catalog, self.request):
                self.add(scan, prior - cost)
            for plan, cost in grounded_plans(
                tree, self.labels, self.catalog, self.request, self.ordered
            ):
                self.add(plan, prior - cost)
        for base, prior in roots.values():
            variants = [(base, prior)]
            inner = inner_version(base, self.request)
            if inner is not None:
                self.add(inner, prior - 0.20)
                variants.append((inner, prior - 0.20))
            for parent, w in variants.copy():
                old = set()
                for keep_named, cost in ((True, 0.25), (False, 0.68)):
                    prune = prune_joins(parent, self.catalog, self.request, keep_named)
                    if prune is not None and canonical(prune) not in old:
                        old.add(canonical(prune))
                        self.add(prune, w - cost)
                        variants.append((prune, w - cost))
            for parent, w in variants:
                self.add(anti_set(parent, self.labels, self.catalog, self.request), w - 0.28)
                self.add(semi_aggregate(parent, self.catalog, self.request), w - 0.45)
                counts = count_rows(parent, self.request)
                self.add(counts, w - 0.22)
                self.add(scalar_extrema(parent, self.request), w - 0.2)
                for drop in remove_unsupported_filters(parent, self.request):
                    self.add(drop, w - 0.32)
                for q, penalty in alternative_bindings(parent, self.catalog, self.request):
                    self.add(q, w - penalty)
                for q, penalty in grouping(
                    counts if counts is not None else parent, self.catalog, self.request
                ):
                    self.add(q, w - penalty)
                if parent is not base:
                    self.add(toggled_distinct(parent), w - 0.65)
                    self.add(casefold_filter(parent), w - 0.90)
                    self.add(intersect_filters(parent, self.question), w - 0.40)

    def add(self, tree, prior, sql=None):
        if tree is None:
            return
        sql = render(tree) if sql is None else sql
        if len(sql.encode()) > 16_000:
            return
        key = result_key(tree, self.catalog)
        self.key_for_sql[sql] = key
        score = prior + self.relevance(tree)
        previous = self.candidates.get(key)
        if previous is None or score > previous.score:
            self.candidates[key] = Candidate(sql, tree, score)

    def expand(self, tree, prior):
        aligned = project(tree, self.labels, self.catalog, self.qterms)
        bases = [(tree, prior)]
        if aligned is not None and canonical(aligned) != canonical(tree):
            self.add(aligned, prior - 0.22)
            bases.append((aligned, prior - 0.22))
        scan = simple_scan(tree, self.labels, self.catalog, self.qterms)
        self.add(scan, prior - 2.3)
        for base, weight in bases:
            if (
                self.use_structure
                and base.args.get("order")
                and not self.ordered
                and not base.args.get("limit")
            ):
                unordered = base.copy()
                unordered.set("order", None)
                self.add(unordered, weight - 0.12)
            linked = rebuild_joins(base, self.catalog)
            self.add(linked, weight - 0.42)
            self.add(repair_names(base, self.catalog, self.qterms), weight - 0.46)
            self.add(toggled_distinct(base), weight - 0.75)
            self.add(intersect_filters(base, self.question), weight - 0.52)
            self.add(order_extreme(base), weight - 0.55)
            self.add(remove_numeric_casts(base), weight - 0.48)
            trimmed = collapse_joins(base, self.catalog, self.qterms)
            self.add(trimmed, weight - 0.70)
            self.add(strip_null_guard(base), weight - 0.35)
            self.add(casefold_filter(base), weight - 1.25)
            self.add(exclusion(base, scan, self.question), weight - 0.75)
            for variant, cost in ordering_edits(base, self.question, self.ordered, self.catalog):
                self.add(variant, weight - cost)
            if trimmed is not None:
                self.add(casefold_filter(trimmed), weight - 1.35)
            if linked is not None:
                self.add(toggled_distinct(linked), weight - 1.17)

    def observe(self, event):
        if event["tool"] == "execute":
            if self.domain_pending:
                self.domain_pending = False
                for q in domain_search.repairs(
                    self.domain_plan, event["observation"], self.labels, self.catalog, self.request
                ):
                    self.add(q, 4.45)
                return
            parent = self.probe_parent
            value = (
                apply_lookup(self.lookup, event["observation"])
                if self.lookup
                else substitute(parent.tree, self.catalog, event["observation"])
            )
            if self.use_context and self.lookup:
                formatted = evidence_format(self.lookup, event["observation"], self.request)
                self.add(formatted, parent.score - self.relevance(parent.tree) + 2.1)
            if value is not None:
                if self.trials is not None and self.lookup is not None:
                    new = predicates(value)[self.lookup.index].expression.this
                    if new != self.lookup.old:
                        self.trials.values.append(
                            (self.lookup.table, self.lookup.column, self.lookup.old, new)
                        )
                prior = parent.score - self.relevance(parent.tree) + 1.25
                self.add(value, prior)
                if self.lookup and self.lookup.moved and self.use_semantic:
                    self.add(prune_joins(value, self.catalog, self.request, True), prior - 0.15)
            return
        sql = event["sql"]
        key = self.key_for_sql.get(sql)
        feedback = event["observation"]
        if key is None or key in self.feedback:
            return
        self.feedback[key] = feedback
        self.checked_sql[key] = sql
        if self.containment:
            self.containment.record(key, self.candidates[key].tree, feedback)
        if self.trials is not None:
            self.trials.record(key, self.candidates[key].tree, feedback)
        if self.use_evidence:
            parent = self.candidates[key]
            self.counts.record(key, parent.tree, feedback)
            if feedback["ok"] and self.use_edits:
                rearranged = reordered(parent.tree, feedback, self.example, self.ordered)
                if rearranged is not None:
                    self.add(rearranged, parent.score - self.relevance(parent.tree) + 1.0)
        if not self.use_edits or feedback.get("matches_example"):
            return
        parent = self.candidates[key]
        prior = parent.score - self.relevance(parent.tree)
        if not feedback["ok"]:
            message = (feedback.get("error") or {}).get("message", "").lower()
            if "no such column" in message or "ambiguous column" in message:
                self.add(repair_names(parent.tree, self.catalog, self.qterms), prior + 0.5)
            return
        if self.use_feedback_edits:
            for q in broaden(parent.tree, self.catalog, self.request, feedback, self.example):
                self.add(q, prior + 0.10)
            for q in alternate_edges(parent.tree, self.catalog):
                self.add(q, prior - 0.29)
        total, target = feedback["row_count"], self.example["row_count"]
        if self.use_context and (total == 0 or isinstance(parent.tree, exp.SetOperation)):
            self.add(nocase_query(parent.tree), prior + 0.14)
        rows = [tuple(r) for r in feedback["rows"]]
        duplicates = len(set(rows)) < len(rows)
        had_distinct = isinstance(parent.tree, exp.Select) and parent.tree.args.get("distinct")
        if (total > target and duplicates and not had_distinct) or (
            total < target and had_distinct
        ):
            self.add(toggled_distinct(parent.tree), prior + 0.75)
        if total == 0 and target > 0:
            self.add(casefold_filter(parent.tree), prior - 0.60)

    def plan_question(self):
        if self.use_cues:
            for seed in self.seeds:
                self.add(membership_aggregate(seed, self.catalog, self.request), 4.05)
                for q in replace_entity(seed, self.catalog, self.request):
                    self.add(q, 3.84)
                    self.add(project(q, self.labels, self.catalog, self.qterms), 3.64)
                for q in filtered_plans(seed, self.catalog, self.request):
                    self.add(q, 3.02)
                    self.add(project(q, self.labels, self.catalog, self.qterms), 2.87)
        if self.use_clauses:
            for generator in (conjunctions, absent_keys):
                for q, cost in generator(self.labels, self.seeds, self.catalog, self.request):
                    self.add(q, 3.1 - cost)
        if self.use_grain:
            for query, cost in fact_counts(
                self.labels, self.seeds, self.catalog, self.request, self.ordered
            ):
                self.add(query, 3.14 - cost)
            for seed in self.seeds:
                query = qualifying_groups(seed, self.request)
                self.add(query, 3.04)
                if query is not None:
                    self.add(project(query, self.labels, self.catalog, self.qterms), 2.84)
        if self.measure and self.measure.active:
            for q, cost in scalar_plans(
                self.labels, self.seeds, self.catalog, self.request, self.measure, self.ordered
            ):
                self.add(q, 3.14 - cost)
            for seed in self.seeds:
                aligned = project(seed, self.labels, self.catalog, self.qterms)
                parent = aligned if aligned is not None else seed
                for q, cost in aggregate_edits(parent, self.catalog, self.measure):
                    self.add(q, 3.12 - cost)
                for q, cost in alpha_edits(parent, self.catalog, self.measure):
                    self.add(q, 3.15 - cost)
                self.add(scalar_equivalent(parent, self.ordered, self.measure), 2.96)
        if self.use_precision or self.use_context:
            for seed in self.seeds:
                if self.use_context:
                    for query, cost in contextual_filters(seed, self.catalog, self.request):
                        self.add(query, 3.12 - cost)
                        self.add(
                            project(query, self.labels, self.catalog, self.qterms), 2.90 - cost
                        )
                if not self.use_precision:
                    continue
                for query, cost in details(seed, self.request):
                    self.add(query, 3.12 - cost)
                    aligned = project(query, self.labels, self.catalog, self.qterms)
                    self.add(aligned, 2.96 - cost)

    def decide(self, remaining):
        if not self.proposals_ready:
            self.plan_question()
            self.proposals_ready = True
        any_match = any(f.get("matches_example") for f in self.feedback.values())
        weak = self.example["row_count"] == 0 or self.example["rows"] in ([[0]], [[None]])
        if (
            self.use_rescue
            and not self.rescued
            and remaining
            and self.seeds
            and (
                (not any_match and (len(self.feedback) >= 2 or remaining <= 3))
                or (weak and marker(self.question) and any_match)
            )
        ):
            self.rescued = True
            for query, cost in synthesize(self.seeds, self.labels, self.catalog, self.request):
                self.add(query, 3.1 - cost)
            if not any_match:
                augmented = proposed_catalog(self.catalog)
                if augmented is not None:
                    for seed in self.seeds:
                        self.add(rebuild_joins(seed, augmented), 2.67)
                        for plan, cost in grounded_plans(
                            seed, self.labels, augmented, self.request, self.ordered
                        ):
                            self.add(plan, 2.93 - cost)
                checked = sorted(
                    ((k, c) for k, c in self.candidates.items() if k in self.feedback),
                    key=lambda pair: (
                        compare_feedback(self.feedback[pair[0]], self.example),
                        pair[1].score,
                    ),
                    reverse=True,
                )
                for _, parent in checked[:2]:
                    for donor in self.seeds:
                        for query in crossovers(parent.tree, donor, self.catalog):
                            self.add(query, 2.15)

        def priority(item):
            value = item.score
            if self.use_evidence:
                value -= invalid_join_cost(item.tree)
            if self.use_precision:
                value += precision_score(
                    item.tree, self.catalog, self.request, self.example["columns"]
                )
            return value

        if self.use_context and weak and self.candidates and len(self.folded) < 5:
            queue = sorted(self.candidates.items(), key=lambda x: -x[1].score)
            for key, candidate in queue[:4]:
                if key in self.folded or candidate.tree.find(exp.Collate):
                    continue
                self.folded.add(key)
                folded = nocase_query(candidate.tree)
                if folded is not None:
                    prior = candidate.score - self.relevance(candidate.tree)
                    self.add(folded, prior + 0.38)
                    self.folded_origin[result_key(folded, self.catalog)] = candidate
        if self.trials is not None and self.trials.values:
            queue = sorted(self.candidates.items(), key=lambda x: -x[1].score)
            for parent, q in self.trials.alternatives(queue, self.catalog):
                self.add(q, parent.score - self.relevance(parent.tree) + 0.78)
        scores = {k: priority(c) for k, c in self.candidates.items()}
        if self.trials is not None and not any_match and self.trials.failed:
            for k, c in self.candidates.items():
                if k not in self.feedback:
                    scores[k] -= self.trials.discount(k, c.tree)
        ranked = sorted(self.candidates.items(), key=lambda pair: -scores[pair[0]])
        matches = [
            (key, item) for key, item in ranked if self.feedback.get(key, {}).get("matches_example")
        ]
        untested = [(key, item) for key, item in ranked if key not in self.feedback]
        if self.use_evidence:
            untested = [
                (key, item) for key, item in untested if not self.counts.impossible(key, item.tree)
            ]
        if self.containment:
            untested = [(k, c) for k, c in untested if not self.containment.excludes(k, c.tree)]
        if matches and (
            not remaining or not untested or scores[matches[0][0]] >= scores[untested[0][0]]
        ):
            if (
                weak
                and self.use_probe
                and self.use_targeted
                and self.probe_parent is None
                and remaining >= 2
            ):
                key, item = matches[0]
                item = self.folded_origin.get(key, item)
                plan = choose_lookup(item.tree, self.catalog, self.request)
                if plan and (plan.moved or self.use_context):
                    self.lookup, self.probe_parent = plan, item
                    return {"tool": "execute", "sql": lookup_sql(plan, self.catalog)}
            return {"tool": "submit", "sql": self.checked_sql[matches[0][0]]}
        if (
            self.use_domain
            and not matches
            and 2 <= remaining <= 3
            and self.domain_plan is None
            and self.probe_parent is None
        ):
            self.domain_plan = domain_search.propose(self.seeds, self.catalog, self.request)
            if self.domain_plan:
                self.domain_pending = True
                return {
                    "tool": "execute",
                    "sql": domain_search.query(self.domain_plan, self.catalog),
                }
        if (
            self.use_probe
            and not matches
            and self.probe_parent is None
            and 2 <= remaining <= 3
            and self.example["row_count"]
        ):
            for key, item in ranked:
                result = self.feedback.get(key, {})
                if not result.get("ok"):
                    continue
                sparse = result["rows"] in ([], [[0]], [[None]])
                if not sparse and (
                    not self.use_targeted or result["row_count"] == self.example["row_count"]
                ):
                    continue
                if self.use_targeted:
                    plan = choose_lookup(item.tree, self.catalog, self.request, allow_move=False)
                    if plan:
                        self.lookup, self.probe_parent = plan, item
                        return {"tool": "execute", "sql": lookup_sql(plan, self.catalog)}
                probe = plan_probe(item.tree, self.catalog)
                if probe:
                    self.probe_parent = item
                    return {"tool": "execute", "sql": probe}
        if untested:
            return {"tool": "check" if remaining else "submit", "sql": untested[0][1].sql}
        checked = [(k, c) for k, c in ranked if k in self.feedback]
        if checked:
            _, best = max(
                checked,
                key=lambda p: (compare_feedback(self.feedback[p[0]], self.example), p[1].score),
            )
            return {"tool": "submit", "sql": best.sql}
        if self.catalog.names:
            table = max(self.catalog.names, key=lambda t: len(terms(t) & self.qterms))
            source = exp.Table(this=exp.to_identifier(self.catalog.names[table], quoted=True))
            return {"tool": "submit", "sql": render(exp.select("*").from_(source))}
        return {"tool": "submit", "sql": "SELECT NULL"}



"""Schema-independent SQL structure preferences fitted on the training split."""

from collections import Counter
import functools
import json
from pathlib import Path
import re

from sqlglot import exp

from .repair_sql import stem


# Relative contribution of correlated binary attributes to the candidate score.
IMPORTANCE = {
    "join1": 0.60,
    "join2": 0.48,
    "join3": 0.37,
    "outer": 0.44,
    "where": 0.55,
    "group": 0.70,
    "having": 0.67,
    "distinct": 0.55,
    "count_distinct": 0.38,
    "subquery": 0.43,
    "union": 0.55,
    "intersect": 0.60,
    "except": 0.62,
    "null_test": 0.37,
    "limit": 0.63,
    "order": 0.38,
    "count_in_rank": 0.40,
}


def attributes(tree):
    if tree is None:
        return set()
    root = tree
    while isinstance(root, exp.SetOperation):
        root = root.left.unnest()
    if not isinstance(root, exp.Select):
        return set()
    joins = list(tree.find_all(exp.Join))
    flags = {f"join{i}" for i in (1, 2, 3) if len(joins) >= i}
    for key in ("where", "group", "having", "limit", "order", "distinct"):
        if root.args.get(key):
            flags.add(key)
    for key, cls in (
        ("union", exp.Union),
        ("intersect", exp.Intersect),
        ("except", exp.Except),
        ("subquery", exp.Subquery),
        ("null_test", exp.Null),
    ):
        if tree.find(cls) is not None:
            flags.add(key)
    if any(j.side for j in joins):
        flags.add("outer")
    if any(isinstance(c.this, exp.Distinct) for c in tree.find_all(exp.Count)):
        flags.add("count_distinct")
    if any(
        part is not None and part.find(exp.Count) is not None
        for part in (root.args.get("order"), root.args.get("having"))
    ):
        flags.add("count_in_rank")
    return flags


def text_features(question, example, ordered, original, hints):
    # Literal values and task/database IDs are omitted from the fitted vocabulary.
    q = re.sub(r"'[^']*'|\"[^\"]*\"", " VALUE ", question.lower())
    tokens = ["NUM" if t.isdigit() else stem(t) for t in re.findall(r"[a-z]+|[0-9]+", q.lower())]
    features = {"w/" + t: 1.0 for t in tokens}
    features.update({"b/" + a + " " + b: 1.0 for a, b in zip(tokens, tokens[1:])})
    features["length"] = min(len(tokens) / 18.0, 3.0)
    features["ordered"] = float(ordered)
    cols = example["columns"]
    features["width"] = min(5, len(cols)) / 2.0
    agg_count = 0
    for col in cols:
        agg = re.match(r"\s*(count|min|max|sum|avg)\s*\(", col, re.I)
        if agg:
            features["header/" + agg.group(1).lower()] = 1.0
            agg_count += 1
    features["mixed_projection"] = float(0 < agg_count < len(cols))
    features.update({"draft/" + k: 1.0 for k in attributes(original)})
    if hints:
        features["has_hints"] = 1.0
        votes = Counter(flag for tree in hints for flag in attributes(tree))
        features.update({"hint/" + k: val / len(hints) for k, val in votes.items()})
    return features


@functools.lru_cache(maxsize=1)
def load_weights():
    path = Path(__file__).with_name("structure-weights.json")
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def preferences(question, example, ordered, original, hints):
    model = load_weights()
    values = list(model["intercepts"])
    inputs = text_features(question, example, ordered, original, hints)
    for key, amount in inputs.items():
        weights = model["weights"].get(key)
        if weights:
            for i, weight in enumerate(weights):
                values[i] += weight * amount
    return {
        tag: IMPORTANCE[tag] * min(3.0, max(-3.0, val))
        for tag, val in zip(model["targets"], values)
    }

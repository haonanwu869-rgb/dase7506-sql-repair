"""Final-submit-only joint candidate arbitration; no grading data or task IDs as features."""
import copy
import json
import math
import re
from collections import Counter
from pathlib import Path

from sqlglot import exp
from repair.edits import parse
from repair.relational import Catalog
from repair.search import canonical, values
from repair.sketch import retrieve, sketch_tokens
from repair.judge import input_features, feedback_features, score as judge_score, weights
from repair.verification import consistency
from repair.intent import context, logits, parameters, fidelity

GUARDS = ('invalid', 'unknown_table', 'taut_join', 'order_mismatch', 'duplicate_output')
EXTRA = ('guard', 'consistency', 'intent_fit', 'unified_score', 'q_count_star',
         'q_distinct_count', 'q_count_join', 'q_count_group', 'q_each_group',
         'q_negative_not', 'q_quantity_having', 'q_extreme_limit', 'public_sparse')


def feature_names():
    return sorted(set(weights()['search']) | set(weights()['submit']) | set(EXTRA) | set(GUARDS))


def describe(obs):
    """All features use only the final public observation, identically for every branch."""
    schema = next((e['observation'] for e in obs['history'] if e['tool'] == 'schema'), None)
    if schema is None:
        return []
    cat = Catalog(schema)
    question = obs['task']['question'].lower()
    hints = next((e['observation'] for e in obs['history'] if e['tool'] == 'repair_hint'), [])
    support = Counter(canonical(s) for s in hints)
    neighbors = retrieve(sketch_tokens(question, obs['example']['columns'], cat))
    intent = logits(context(obs, cat), parameters())
    names = feature_names()
    count = bool(re.search(r'\b(count|number|how many|times|frequen\w*|common)\b', question))
    distinct = bool(re.search(r'\b(distinct|different|unique)\b', question))
    each = bool(re.search(r'\b(each|per|every|for all)\b', question))
    negative = bool(re.search(r'\b(no|not|never|without|except|neither)\b', question))
    candidates, seen = [], set()
    for e in obs['history']:
        if e['tool'] != 'check' or e['sql'] in seen:
            continue
        seen.add(e['sql'])
        if not e['observation'].get('ok') or not e['observation'].get('matches_example'):
            continue
        tree = parse(e['sql'])
        if tree is None:
            continue
        raw = values(tree, question, obs['example'], cat, neighbors)
        # Equal treatment: no generation-branch score or source-specific edit bonus.
        raw.update(prior=0., votes=support[canonical(e['sql'])] / max(1, len(hints)),
                   draft=int(canonical(e['sql']) == canonical(obs['issue_sql'])), template_support=0.)
        fx, guard = input_features(e['sql'], raw, obs)
        fx.update(feedback_features(obs, e['observation']))
        coherent = consistency(e['sql'], obs, fx)
        intent_fit = fidelity(tree, intent)
        unified = judge_score(fx, 'submit') + guard + coherent + .65 * intent_fit + .5 * raw['votes']
        fx.update(guard=guard, consistency=coherent, intent_fit=intent_fit, unified_score=unified,
            q_count_star=int(count) * raw['count_star'], q_distinct_count=int(distinct) * raw['count_distinct'],
            q_count_join=int(count) * raw['joins'], q_count_group=int(count) * raw['group_len'],
            q_each_group=int(each) * raw['group_len'], q_negative_not=int(negative and bool(tree.find(exp.Not))),
            q_quantity_having=fx['having_quantity'], q_extreme_limit=fx['agrees_extreme'],
            public_sparse=int(obs['example']['rows'] in ([], [[0]], [[None]])))
        features = {k: float(max(-32., min(32., fx.get(k, 0.)))) for k in names}
        assert all(math.isfinite(v) for v in features.values())
        candidates.append({'sql': e['sql'], 'score': float(unified), 'features': features,
                           'guards': {k: float(fx.get(k, 0.)) for k in GUARDS}})
    return candidates


def allowed(candidate, incumbent):
    return incumbent is None or all(candidate['guards'][k] <= incumbent['guards'][k] for k in GUARDS)


def select(candidates, incumbent_sql, model=None):
    """The incumbent wins ties; never select an unchecked/public-failing candidate."""
    if not candidates:
        return incumbent_sql
    old = next((c for c in candidates if c['sql'] == incumbent_sql), None)
    scores = {c['sql']: c['score'] for c in candidates}
    margin = 0.
    if model is not None:
        assert model['feature_names'] == feature_names()
        margin = model['margin']
        if margin >= 1e9:
            return incumbent_sql
        for c in candidates:
            delta = sum(w * c['features'][k] / scale for k, w, scale in
                        zip(model['feature_names'], model['coef'], model['scale']))
            scores[c['sql']] = c['score'] / 4. + delta
    options = [c for c in candidates if allowed(c, old)]
    if not options:
        return incumbent_sql
    best = max(options, key=lambda c: (scores[c['sql']], c['sql'] == incumbent_sql, c['sql']))
    if old is None or scores[best['sql']] > scores[incumbent_sql] + margin:
        return best['sql']
    return incumbent_sql


class FinalSelector:
    def __init__(self, inner, variant='unified', model=None):
        self.inner, self.variant, self.model = inner, variant, model

    def act(self, obs):
        action = self.inner.act(obs)
        if action['tool'] != 'submit' or self.variant == 'original':
            return action
        candidates = describe(obs)
        return {'tool': 'submit', 'sql': select(candidates, action['sql'], self.model)}


def create_agent(checkpoint=None):
    from mp3_sql.predict import load_factory
    config = json.loads(Path(checkpoint).read_text(encoding='utf-8'))
    inner = load_factory(config['generator_method'])(config['generator_config'])
    model = json.loads(Path(config['model']).read_text(encoding='utf-8')) if config.get('model') else None
    return FinalSelector(inner, config['variant'], model)

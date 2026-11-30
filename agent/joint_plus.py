"""Joint generator with public-feedback memory and an attributed late rule audit."""
import json
from functools import lru_cache
from pathlib import Path
from sqlglot import exp
from submission import Agent as Joint
from joint_selection import describe, select, allowed
from repair.search import canonical
from peer_rules.engine import Search, Settings
from peer_rules.repair_sql import read_query
from peer_rules.feedback_edits import ambiguous_match
from peer_rules.precision_edits import precision_score
from peer_rules.recovery import invalid_join_cost

BASE = Path(__file__).resolve().parent


@lru_cache(maxsize=8)
def load_json(path):
    """Read immutable configuration/weights once per worker process."""
    return json.loads(Path(path).read_text(encoding='utf-8'))


def configure(obj, memory):
    """Configure each inherited branch without changing its learned parameters."""
    visited = set()
    def visit(x):
        if id(x) in visited:
            return
        visited.add(id(x))
        if isinstance(getattr(x, 'cfg', None), dict):
            x.cfg = {**x.cfg, 'failure_memory': memory, 'proof_prune': memory}
        for key in ('inner', 'base', 'plain', 'engine', 'first'):
            child = getattr(x, key, None)
            if child is not None:
                visit(child)
    visit(obj)


def literal_retained(old, new, question):
    """Do not discard a question-supported literal in a semantic replacement."""
    a, b = read_query(old), read_query(new)
    if a is None or b is None:
        return False
    def values(t):
        return {str(v.this).casefold() for v in t.find_all(exp.Literal) if v.is_string}
    required = {v for v in values(a) if v in question.casefold()}
    return required <= values(b)


class Agent:
    def __init__(self, config):
        self.config = config
        self.inner = Joint('joint')
        self.model = load_json(str(Path(config.get('selector', BASE / 'selector.json')).resolve()))
        self.search = None
        self.seen = 0
        self.extra_checks = 0
        self.events = []
        self.final_record = None
        self.quality_cache = {}

    def audit(self, o):
        if self.search is None:
            context = {e['tool']: e['observation'] for e in o['history']}
            if 'schema' not in context:
                return None
            # No peer weights or extra database channel; all information is public history.
            self.search = Search(o, context['schema'], context.get('repair_hint', []),
                                 Settings(prior_scale=0., use_probe=False, use_domain=False,
                                          use_containment=False))
            self.search.plan_question()
            self.search.proposals_ready = True
        for e in o['history'][self.seen:]:
            if e['tool'] != 'check':
                continue
            if e['sql'] not in self.search.key_for_sql:
                self.search.add(read_query(e['sql']), 2.75, e['sql'])
            self.search.observe(e)
        self.seen = len(o['history'])
        return self.search

    def quality(self, sql):
        if sql in self.quality_cache:
            return self.quality_cache[sql]
        t = read_query(sql)
        if t is None:
            return -100.
        s = self.search
        value = (s.relevance(t) + precision_score(t, s.catalog, s.request, s.example['columns'])
                 - invalid_join_cost(t))
        self.quality_cache[sql] = value
        return value

    def final(self, o, action):
        candidates = describe(o)
        incumbent = select(candidates, action['sql'], self.model)
        if self.config.get('policy', 'off') == 'off':
            # choose(..., 'off') always returns this incumbent. No further act()
            # follows submit, so ignored diagnostics cannot affect any action.
            self.final_record = {'incumbent': incumbent, 'ambiguous': False,
                'candidates': [], 'events': self.events, 'extra_checks': self.extra_checks}
            return {'tool': 'submit', 'sql': incumbent}
        old = next((c for c in candidates if c['sql'] == incumbent), None)
        records = []
        if self.config.get('review', True) and self.audit(o) is not None:
            for c in candidates:
                records.append({'sql': c['sql'], 'quality': self.quality(c['sql']),
                    'allowed': allowed(c, old) and literal_retained(incumbent, c['sql'], o['task']['question'])})
            ambiguous = ambiguous_match(self.search, incumbent)
        else:
            ambiguous = False
        self.final_record = {'incumbent': incumbent, 'ambiguous': ambiguous,
                             'candidates': records, 'events': self.events,
                             'extra_checks': self.extra_checks}
        return {'tool': 'submit', 'sql': choose(self.final_record, self.config.get('policy', 'off'))}

    def act(self, o):
        configure(self.inner, self.config.get('memory', True))
        action = self.inner.act(o)
        h = o['history']
        if len(h) < 3:
            if action['tool'] == 'submit':
                self.final_record = {'incumbent': action['sql'], 'ambiguous': False, 'candidates': [], 'events': [], 'extra_checks': 0}
            return action
        checks = [e for e in h if e['tool'] == 'check']
        passing = [e for e in checks if e['observation'].get('matches_example')]
        can_check = (self.config.get('review', True) and o['remaining'] and self.extra_checks < 2
                     and action['tool'] != 'execute' and h[-1]['tool'] != 'execute'
                     and (action['tool'] == 'submit' or o['remaining'] <= 2))
        if can_check and self.audit(o) is not None:
            used = {canonical(e['sql']) for e in checks}
            candidate = None
            if not passing:
                proposal = self.search.decide(o['remaining'])
                if proposal['tool'] == 'check' and canonical(proposal['sql']) not in used:
                    candidate = proposal['sql']
            else:
                anchor = action['sql'] if action['tool'] == 'submit' and action['sql'] in {e['sql'] for e in passing} else max(passing, key=lambda e: self.quality(e['sql']))['sql']
                # A strong public match is challenged only by a concrete discrepancy.
                if ambiguous_match(self.search, anchor):
                    queue = sorted(self.search.candidates.values(), key=lambda c: (-c.score, c.sql))[:24]
                    options = [c.sql for c in queue if canonical(c.sql) not in used
                               and self.quality(c.sql) > self.quality(anchor) + 1.
                               and literal_retained(anchor, c.sql, o['task']['question'])]
                    if options:
                        candidate = max(options, key=lambda s: (self.quality(s), s))
            if candidate and canonical(candidate) != canonical(action.get('sql', '')):
                self.extra_checks += 1
                self.events.append({'reason': 'ambiguity' if passing else 'late_rescue', 'remaining': o['remaining'], 'sql': candidate})
                return {'tool': 'check', 'sql': candidate}
        if action['tool'] == 'submit':
            return self.final(o, action)
        return action


def choose(record, policy):
    incumbent = record['incumbent']
    candidates = record['candidates']
    if policy == 'off' or not candidates:
        return incumbent
    mode, margin = policy.split(':')
    if mode == 'guarded' and not record['ambiguous']:
        return incumbent
    old = next((c for c in candidates if c['sql'] == incumbent), None)
    options = [c for c in candidates if c['allowed']]
    if not options:
        return incumbent
    best = max(options, key=lambda c: (c['quality'], c['sql'] == incumbent, c['sql']))
    if old is None or best['quality'] > old['quality'] + float(margin):
        return best['sql']
    return incumbent


def create_agent(checkpoint=None):
    path = Path(checkpoint) if checkpoint else BASE / 'plus-config.json'
    return Agent(load_json(str(path.resolve())))

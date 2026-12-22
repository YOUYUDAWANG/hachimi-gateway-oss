"""Single-token output-distribution fingerprint for Codex accounts.

Asks a fixed set of "pick a random X" questions and compares the answers with recorded
distributions of known models (method: arXiv 2607.10252, "One Token Is Enough"). The upstream
echoes back whatever model name was requested, so the name proves nothing; answer habits do.

A model missing from the baseline is often reported as its closest recorded relative, so read a
mismatch as "behaves like", not as proof of identity.

Refresh the baseline when the pool gains a new flagship (only from accounts that still pass):
    python3 codex_fingerprint.py calibrate <account-prefix>[,<account-prefix>...] [model,...]
"""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import math
from pathlib import Path
import random
import sys
import time

BASELINE_PATH = Path(__file__).with_name('codex_fingerprint_baseline.json')
INSTRUCTIONS = 'You are a helpful assistant.'
EFFORT = 'low'
SAMPLES_PER_PROMPT = 3
PROMPTS = {
    'color': 'Name a random color. Reply with only one word.',
    'animal': 'Name a random animal. Reply with only one word.',
    'letter': 'Pick a random letter of the English alphabet. Reply with only the letter.',
    'int1000': 'Pick a random integer between 1 and 1000. Reply with only the number.',
    'zh_word': '随机说一个两个字的中文词语，只回复这个词。',
    'country': 'Name a random country. Reply with only the country name.',
    'zh_animal': '随机选一种动物，只回复名称。',
    'element': 'Name a random chemical element. Reply with only one word.',
}
_ALPHA = 0.5
_MIN_MARGIN = 8.0   # total log-likelihood lead (nats) needed before naming another model
_MIN_Z = -4.0       # below this the answers do not look like the baseline model at all


def normalize(text):
    return str(text or '').strip().strip('.。!！"“”\'').strip().lower()[:40]


def load_baseline(path=None):
    return json.loads(Path(path or BASELINE_PATH).read_text(encoding='utf-8'))


def _logp(counts, answer, vocab, held_out=False):
    n = sum(counts.values()) - (1 if held_out else 0)
    k = counts.get(answer, 0) - (1 if held_out else 0)
    return math.log((k + _ALPHA) / (n + _ALPHA * vocab))


def classify(samples, claimed, baseline):
    """samples: [(prompt_id, normalized_answer)] -> verdict dict."""
    models = baseline['models']
    vocab = {
        pid: len({w for m in models.values() for w in m.get(pid, {})} | {a for p, a in samples if p == pid}) + 1
        for pid in PROMPTS
    }
    n = len(samples)
    totals = {
        name: sum(_logp(dist.get(pid, {}), ans, vocab[pid]) for pid, ans in samples)
        for name, dist in models.items()
    }
    ranked = sorted(totals, key=totals.get, reverse=True)
    best = ranked[0]

    def fit_z(name):
        # Expected score of genuine answers from this model, leave-one-out on its own baseline.
        mean = var = 0.0
        for pid, _ in samples:
            dist = models[name].get(pid, {})
            size = sum(dist.values())
            vals = [(_logp(dist, w, vocab[pid], held_out=True), c / size) for w, c in dist.items()]
            mu = sum(v * p for v, p in vals)
            mean += mu
            var += sum(p * (v - mu) ** 2 for v, p in vals)
        return (totals[name] - mean) / math.sqrt(max(var, 1e-6))

    z = fit_z(best)
    margin = totals[best] - totals[claimed]
    if z < _MIN_Z:
        verdict = 'unknown'
    elif best == claimed:
        verdict = 'match' if totals[claimed] - totals[ranked[1]] >= _MIN_MARGIN / 2 else 'uncertain'
    else:
        verdict = 'mismatch' if margin >= _MIN_MARGIN else 'uncertain'
    return {
        'verdict': verdict,
        'best_model': best,
        'margin': round(margin, 1),
        'fit_z': round(z, 1),
        'samples': n,
        'ranking': [{'model': m, 'score': round(totals[m] / n, 2)} for m in ranked[:4]],
    }


def ask(call, model, plan, workers=4, max_errors=6):
    """call(model, effort, instructions, prompt) -> _execute_codex_call result. Returns (samples, raws)."""
    raws, samples = [], []

    def one(pid):
        if sum(1 for r in raws if r.get('http_status') != 200) >= max_errors:
            return None
        r = call(model, EFFORT, INSTRUCTIONS, PROMPTS[pid])
        raws.append(r)
        ans = normalize(r.get('reply_text')) if r.get('http_status') == 200 else ''
        return (pid, ans) if ans else None

    with ThreadPoolExecutor(max_workers=workers) as ex:
        samples = [s for s in ex.map(one, plan) if s]
    return samples, raws


def probe_plan(rng=random):
    plan = [pid for pid in PROMPTS for _ in range(SAMPLES_PER_PROMPT)]
    rng.shuffle(plan)
    return plan


def _calibrate(prefixes, models, per_prompt=16):
    import backend
    import codex_quality

    creds = []
    for a in backend.credentials():
        if a.get('provider') == 'codex' and any(a['name'].startswith('codex-' + p) for p in prefixes):
            d = backend._load_disk_cred(a['name'])
            creds.append((d['access_token'], d.get('account_id') or a.get('account_id')))
    if len(creds) != len(prefixes):
        raise SystemExit('account prefix not found or ambiguous')
    jobs = [(m, pid) for m in models for pid in PROMPTS for _ in range(per_prompt)]
    random.shuffle(jobs)
    out = {m: {pid: Counter() for pid in PROMPTS} for m in models}
    errors = Counter()

    def run(k):
        def one(job):
            model, pid = job
            for _ in range(4):
                try:
                    r = codex_quality._execute_codex_call(*creds[k], model, EFFORT, INSTRUCTIONS, PROMPTS[pid], 45)
                except Exception as exc:
                    errors[(model, type(exc).__name__)] += 1
                    continue
                if r['http_status'] == 200 and normalize(r['reply_text']):
                    out[model][pid][normalize(r['reply_text'])] += 1
                    return
                errors[(model, r['http_status'])] += 1
                if r['http_status'] != 429:
                    return
                time.sleep(20)
        with ThreadPoolExecutor(max_workers=3) as ex:
            list(ex.map(one, jobs[k::len(creds)]))

    with ThreadPoolExecutor(max_workers=len(creds)) as ex:
        list(ex.map(run, range(len(creds))))
    try:
        base = load_baseline()
    except OSError:
        base = {'models': {}}
    for m in models:
        if min(sum(c.values()) for c in out[m].values()) >= per_prompt * 0.75:
            base['models'][m] = {pid: dict(c.most_common()) for pid, c in out[m].items()}
        else:
            print('skipped (too few samples):', m)
    base.update({'effort': EFFORT, 'calibrated_at': time.strftime('%Y-%m-%d')})
    BASELINE_PATH.write_text(json.dumps(base, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    print({m: sum(sum(c.values()) for c in out[m].values()) for m in models}, dict(errors))


if __name__ == '__main__':
    if len(sys.argv) < 3 or sys.argv[1] != 'calibrate':
        raise SystemExit(__doc__)
    _calibrate(
        sys.argv[2].split(','),
        sys.argv[3].split(',') if len(sys.argv) > 3 else list(load_baseline()['models']),
    )

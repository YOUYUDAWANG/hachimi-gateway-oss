"""Back-calculate estimated full USD & token capacity for 5h and weekly quota windows.

Uses real usage_events token consumption + model_prices paired against observed
quota percentage drops from response headers, or from the periodic quota poll when a
provider sends no quota headers (zero extra upstream requests).
"""

from collections import defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import time

from domain import decorate, finite

DATA_DIR = Path(os.environ.get('HGE_DATA_DIR', os.path.expanduser('~/.local/share/hge')))
USAGE_DB_PATH = Path(os.environ.get('HGE_USAGE_DB', str(DATA_DIR / 'usage.sqlite')))


def _load_price_map(con):
    p_map = {}
    try:
        rows = con.execute(
            'SELECT model, prompt_per_1m, completion_per_1m, cache_read_per_1m, cache_per_1m, cache_creation_per_1m '
            'FROM model_prices'
        ).fetchall()
    except sqlite3.Error:
        try:
            rows = con.execute(
                'SELECT model, prompt_per_1m, completion_per_1m, cache_read_per_1m, cache_per_1m '
                'FROM model_prices'
            ).fetchall()
        except sqlite3.Error:
            return p_map
    for r in rows:
        model = r[0]
        if not model:
            continue
        pin = float(r[1] or 0.0)
        pout = float(r[2] or 0.0)
        pcr = float(r[3] or r[4] or 0.0)
        pcw = float(r[5] or 0.0) if len(r) > 5 else 0.0
        if pin > 0 or pout > 0:
            p_map[model] = (pin, pout, pcr, pcw)
    return p_map


def _calc_cost(p_map, model, u_in, c_read, c_write, out_tok):
    rates = p_map.get(model)
    if not rates:
        return None
    pin, pout, pcr, pcw = rates
    return (u_in * pin + c_read * pcr + c_write * pcw + out_tok * pout) / 1_000_000.0


def _confidence_from_delta(total_delta_pct, n_cycles):
    if total_delta_pct >= 30.0 or (total_delta_pct >= 20.0 and n_cycles >= 1):
        return 'high'
    if total_delta_pct >= 10.0:
        return 'medium'
    return 'low'


# Subscription sessions the local CLIs report directly, without passing through HG.
DIRECT_SESSIONS = {
    'codex': "provider = 'chatgpt' AND (agent = 'Codex' OR agent LIKE 'Codex (%)')",
    'claude': "provider IN ('local', 'anthropic', 'claude') AND agent LIKE 'Claude %' AND model LIKE 'claude%'",
}


def _direct_events(accounts, path, cutoff, now):
    """Read subscription sessions only. Email cannot distinguish shared seats."""
    owners = defaultdict(set)
    for account in accounts:
        email = str(account.get('email') or '').strip().casefold()
        if account.get('provider') in DIRECT_SESSIONS and email and account.get('id'):
            owners[(account['provider'], email)].add(account['id'])
    unique = {key: next(iter(ids)) for key, ids in owners.items() if len(ids) == 1}
    if not unique or not path.is_file():
        return {}

    events = defaultdict(list)
    seen = set()
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)) as db:
            for provider in sorted({provider for provider, _ in unique}):
                rows = db.execute(f"""
                    SELECT account, timestamp_ms, COALESCE(NULLIF(served_model, ''), model),
                           input_tokens, cache_read_tokens, cache_write_tokens,
                           output_tokens, total_tokens, request_id, session_id
                    FROM external_usage_events
                    WHERE dedup_reason = '' AND failed = 0 AND origin = 'magpie_session'
                      AND {DIRECT_SESSIONS[provider]}
                      AND timestamp_ms > ? AND timestamp_ms <= ?
                    ORDER BY timestamp_ms
                """, (cutoff, now))
                for email, ts, model, inp, read, write, out, total, request, session in rows:
                    aid = unique.get((provider, str(email or '').strip().casefold()))
                    if not aid or not model:
                        continue
                    counts = tuple(max(0, int(v or 0)) for v in (inp, read, write, out))
                    key = (aid, request) if request else (aid, session, ts, model, counts)
                    if key in seen:
                        continue
                    seen.add(key)
                    events[aid].append((ts, model, *counts, int(total or sum(counts))))
    except (sqlite3.Error, OSError, ValueError, TypeError):
        # Older installations may not have a compatible external ledger.
        return {}
    return events


WINDOWS = ('five_hour', 'weekly')
WEEKLY_ALIASES = ('seven_day', 'seven_day_overage_included')


def _remaining_lookup(quotas, accounts, now):
    owners = {a.get('id'): a for a in accounts}
    providers = {aid: a.get('provider') for aid, a in owners.items()}
    latest = {}
    for q in quotas or ():
        aid, window, scope = q.get('account_id'), q.get('window'), q.get('scope')
        if not aid or q.get('placeholder') or (scope and not (scope == 'codex_main' and providers.get(aid) == 'codex')):
            continue
        norm = 'weekly' if window in WEEKLY_ALIASES else window
        if norm not in WINDOWS:
            continue
        observed = q.get('observed_at')
        # Canonical window wins when aliases have the same observation time.
        priority = (observed if finite(observed) else float('-inf'), window == norm)
        key = (aid, norm)
        if key not in latest or priority >= latest[key][0]:
            latest[key] = priority, q

    result = {}
    for key, (_, q) in latest.items():
        # Recheck against this report's clock, not the caller's cached decoration.
        sample = decorate({**q, 'history': []}, now)
        observed = sample.get('observed_at')
        if (not q.get('stale') and q.get('valid') is not False and not owners.get(key[0], {}).get('requires_sign_in')
                and not sample['stale'] and sample['valid'] and 0 < observed <= now):
            result[key] = sample['remaining']
    return result


def _cycle_rows(readings, now):
    """Return chronological endpoints of recent, unambiguous downward cycles."""
    groups = defaultdict(list)
    for at, remaining, reset, plan in readings:
        if (finite(at) and finite(reset) and 0 < at <= now and at < reset
                and finite(remaining) and 0 <= remaining <= 100):
            # Keep the existing minute bucketing for providers' reset-time jitter.
            groups[round(reset / 60000) * 60000].append((at, remaining, plan))
    recent = sorted(groups.items(), key=lambda item: max(p[0] for p in item[1]), reverse=True)[:6]
    cycles = []
    for reset, points in recent:
        points.sort(key=lambda point: point[0])
        if any((at == prev_at and rem != prev_rem) or rem > prev_rem + 0.5
               for (prev_at, prev_rem, _), (at, rem, _) in zip(points, points[1:])):
            # A rebound invalidates the full interval; extrema aren't consumption.
            continue
        start, first, _ = points[0]
        end, last, plan = points[-1]
        if start < end and first - last >= 5:
            cycles.append((reset, start, end, first, last, plan))
    return cycles


def _polled_cycles(path, account_id, cutoff, now):
    """Use periodic quota polls when no gateway headers exist for the window."""
    if not path.is_file():
        return {}
    readings = defaultdict(list)
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)) as db:
            for at, raw in db.execute(
                'SELECT at, data FROM observations WHERE account_id = ? AND at >= ? AND at <= ? ORDER BY at',
                (account_id, cutoff, now),
            ):
                try:
                    q = json.loads(raw)
                except (ValueError, TypeError):
                    continue
                if not isinstance(q, dict) or q.get('window') not in WINDOWS or q.get('scope') or q.get('placeholder'):
                    continue
                readings[q['window']].append((at, q.get('remaining'), q.get('reset_at'), q.get('plan')))
    except (sqlite3.Error, OSError):
        return {}
    return {win: _cycle_rows(rows, now) for win, rows in readings.items()}


def _event_signature(row):
    return (row[1], *(value or 0 for value in row[2:6]))


def _merge_direct(rows, direct, start, end):
    """Recheck late HG arrivals, matching each gateway row to at most one direct row."""
    if not direct:
        return 0
    local = defaultdict(list)
    candidates = defaultdict(list)
    for row in rows:
        local[_event_signature(row)].append(row[0])
    for i, row in enumerate(direct):
        if start < row[0] <= end:
            candidates[_event_signature(row)].append((row[0], i))
    unmatched = []
    for signature, pairs in candidates.items():
        gateway = sorted(local.get(signature, ()))
        cursor = 0
        for timestamp, i in sorted(pairs):
            while cursor < len(gateway) and gateway[cursor] < timestamp - 60000:
                cursor += 1
            if cursor < len(gateway) and gateway[cursor] <= timestamp + 60000:
                cursor += 1
            else:
                unmatched.append(i)
    rows.extend(direct[i] for i in sorted(unmatched))
    return len(unmatched)


def build_quota_capacity(accounts, quotas=None, usage_db_path=None, now_ms=None, lookback_days=14):
    """Estimate full 100% and remaining USD/token capacity for each account's 5h and weekly windows."""
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    cutoff_ms = now - int(lookback_days) * 86400 * 1000
    recent_ms = now - 4 * 86400 * 1000
    db_path = Path(usage_db_path) if usage_db_path else USAGE_DB_PATH

    oauth_accounts = [a for a in (accounts or []) if a.get('kind') != 'api_key']
    rem_lookup = _remaining_lookup(quotas, oauth_accounts, now)

    out_accounts = {}
    if not db_path.exists() or not oauth_accounts:
        return {
            'generated_at_ms': now,
            'lookback_days': lookback_days,
            'accounts': out_accounts,
            'pool_summary': {},
        }

    con = None
    try:
        con = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True, timeout=2.0)
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if 'hge_header_observations' not in tables or 'usage_events' not in tables:
            return {
                'generated_at_ms': now,
                'lookback_days': lookback_days,
                'accounts': out_accounts,
                'pool_summary': {},
            }

        p_map = _load_price_map(con)
        if not p_map:
            return {
                'generated_at_ms': now,
                'lookback_days': lookback_days,
                'accounts': out_accounts,
                'pool_summary': {},
            }

        ue_cols = {r[1] for r in con.execute('PRAGMA table_info(usage_events)').fetchall()}
        has_norm_in = 'normalized_uncached_input_tokens' in ue_cols
        has_norm_cr = 'normalized_cache_read_tokens' in ue_cols
        has_norm_cw = 'normalized_cache_creation_tokens' in ue_cols
        has_cached = 'cached_tokens' in ue_cols
        has_res_model = 'resolved_model' in ue_cols
        has_auth_file = 'auth_file_snapshot' in ue_cols
        has_auth_idx = 'auth_index' in ue_cols

        model_expr = "COALESCE(NULLIF(resolved_model, ''), model)" if has_res_model else 'model'
        u_in_expr = (
            'COALESCE(normalized_uncached_input_tokens, MAX(0, input_tokens - COALESCE(cached_tokens, 0)))'
            if has_norm_in and has_cached else
            'COALESCE(normalized_uncached_input_tokens, input_tokens)' if has_norm_in else
            'MAX(0, input_tokens - COALESCE(cached_tokens, 0))' if has_cached else 'input_tokens'
        )
        c_read_expr = (
            'COALESCE(normalized_cache_read_tokens, cached_tokens, 0)'
            if has_norm_cr and has_cached else
            'COALESCE(normalized_cache_read_tokens, 0)' if has_norm_cr else
            'COALESCE(cached_tokens, 0)' if has_cached else '0'
        )
        c_write_expr = 'COALESCE(normalized_cache_creation_tokens, 0)' if has_norm_cw else '0'

        direct = _direct_events(oauth_accounts, db_path.with_name('unified_usage.sqlite'), cutoff_ms, now)
        for a in oauth_accounts:
            aid = a.get('id')
            if not aid:
                continue
            file_name = a.get('name') or ''
            auth_idx = str(a.get('auth_index') or '')
            if not file_name and not auth_idx:
                continue

            match_clauses = []
            match_params = []
            if has_auth_file and file_name:
                match_clauses.append('auth_file_snapshot = ?')
                match_params.append(file_name)
            if has_auth_idx and auth_idx:
                match_clauses.append('auth_index = ?')
                match_params.append(auth_idx)
            if not match_clauses:
                continue
            acct_where = '(' + ' OR '.join(match_clauses) + ')'

            acct_windows = {}
            polled = None
            for win in WINDOWS:
                headers = con.execute(
                    """
                    WITH eligible AS (
                        SELECT observed_at, remaining, reset_at, plan,
                               CAST(ROUND(reset_at / 60000.0) * 60000 AS INTEGER) AS bucket
                        FROM hge_header_observations
                        WHERE account_id = ? AND window = ? AND observed_at BETWEEN ? AND ?
                          AND reset_at IS NOT NULL AND COALESCE(scope, '') IN ('', 'main', 'codex_main')
                          AND reset_at > observed_at AND remaining BETWEEN 0 AND 100
                    ), recent AS (
                        SELECT bucket FROM eligible GROUP BY bucket ORDER BY MAX(observed_at) DESC LIMIT 6
                    )
                    SELECT observed_at, remaining, reset_at, plan
                    FROM eligible WHERE bucket IN (SELECT bucket FROM recent)
                    """,
                    (aid, win, cutoff_ms, now),
                ).fetchall()
                if headers:
                    obs_rows = _cycle_rows(headers, now)
                else:
                    if polled is None:
                        polled = _polled_cycles(db_path.with_name('observations.sqlite'), aid, cutoff_ms, now)
                    obs_rows = polled.get(win, [])

                cycles = []
                for reset_bucket, t_min, t_max, first_remaining, last_remaining, plan in obs_rows:
                    delta_pct = first_remaining - last_remaining
                    # Strict interval (t_min, t_max] covers the chronological net drop.
                    ev_rows = con.execute(
                        f"""
                        SELECT timestamp_ms, {model_expr}, {u_in_expr}, {c_read_expr}, {c_write_expr},
                               COALESCE(output_tokens, 0), COALESCE(total_tokens, 0)
                        FROM usage_events
                        WHERE {acct_where} AND failed = 0
                          AND timestamp_ms > ? AND timestamp_ms <= ?
                        """,
                        (*match_params, t_min, t_max),
                    ).fetchall()
                    added = _merge_direct(ev_rows, direct.get(aid), t_min, t_max)
                    if not ev_rows:
                        continue
                    usd_sum = 0.0
                    tok_sum = 0
                    priced_n = 0
                    direct_usd = 0.0
                    for i, (_, mdl, u_in, c_read, c_write, out_tok, tot_tok) in enumerate(ev_rows):
                        tok_sum += int(tot_tok or 0)
                        cost = _calc_cost(p_map, mdl, int(u_in or 0), int(c_read or 0), int(c_write or 0), int(out_tok or 0))
                        if cost is not None:
                            usd_sum += cost
                            if i >= len(ev_rows) - added:
                                direct_usd += cost
                            priced_n += 1
                    priced_ratio = priced_n / len(ev_rows)
                    if usd_sum <= 0.01 or priced_ratio < 0.8:
                        continue
                    frac = delta_pct / 100.0
                    full_usd = usd_sum / frac
                    full_tok = tok_sum / frac
                    cycles.append({
                        'reset_at_ms': int(reset_bucket),
                        't_min_ms': int(t_min),
                        't_max_ms': int(t_max),
                        'plan': plan,
                        'used_from_pct': round(100.0 - first_remaining, 1),
                        'used_to_pct': round(100.0 - last_remaining, 1),
                        'delta_pct': round(delta_pct, 1),
                        'events': len(ev_rows),
                        'direct_events': added,
                        'direct_usd': round(direct_usd, 2),
                        'priced_ratio': round(priced_ratio, 3),
                        'spent_usd': round(usd_sum, 2),
                        'spent_tokens': tok_sum,
                        'full_usd': round(full_usd, 2),
                        'full_tokens': int(round(full_tok)),
                    })

                if not cycles:
                    continue

                # For weekly windows, prefer the currently active cycle alone once it has meaningful
                # consumption (>=15% delta) so a previous week's pricing/rate regime does not skew it.
                latest = cycles[0]
                is_current_active = latest['reset_at_ms'] > now
                if win == 'weekly' and is_current_active and latest['delta_pct'] >= 15.0:
                    active_cycles = [latest]
                elif win == 'five_hour':
                    day_ms = now - 86400 * 1000
                    day_cycles = [c for c in cycles if c['t_max_ms'] >= day_ms]
                    recent_cycles = [c for c in cycles if c['t_max_ms'] >= recent_ms]
                    active_cycles = (day_cycles if day_cycles else recent_cycles if recent_cycles else cycles)[:3]
                else:
                    recent_cycles = [c for c in cycles if c['t_max_ms'] >= recent_ms]
                    active_cycles = (recent_cycles if recent_cycles else cycles)[:3]
                # Delta-weighted average across active cycles (a full 0->100% cycle weighs more than a 10% slice).
                w_sum = sum(c['delta_pct'] for c in active_cycles)
                est_usd = sum(c['full_usd'] * c['delta_pct'] for c in active_cycles) / w_sum
                est_tok = sum(c['full_tokens'] * c['delta_pct'] for c in active_cycles) / w_sum
                rem_pct = rem_lookup.get((aid, win))
                rem_usd = round(est_usd * (rem_pct / 100.0), 2) if rem_pct is not None else None
                rem_tok = int(round(est_tok * (rem_pct / 100.0))) if rem_pct is not None else None

                acct_windows[win] = {
                    'window': win,
                    'full_usd': round(est_usd, 2),
                    'remaining_usd': rem_usd,
                    'remaining_pct': round(rem_pct, 1) if rem_pct is not None else None,
                    'full_tokens': int(round(est_tok)),
                    'remaining_tokens': rem_tok,
                    'confidence': _confidence_from_delta(w_sum, len(active_cycles)),
                    'sample_cycles': len(active_cycles),
                    'sample_delta_pct': round(w_sum, 1),
                    'latest_observed_at_ms': active_cycles[0]['t_max_ms'],
                    'cycles': active_cycles,
                }

            if acct_windows:
                out_accounts[aid] = {
                    'account_id': aid,
                    'provider': a.get('provider'),
                    'enabled': bool(a.get('enabled', not a.get('disabled'))),
                    'windows': acct_windows,
                }
    except sqlite3.Error:
        pass
    finally:
        if con is not None:
            con.close()

    # Full estimates and remaining observations have different coverage.
    eligible = defaultdict(set)
    for account in oauth_accounts:
        if account.get('id') and account.get('enabled', not account.get('disabled')):
            eligible[account.get('provider') or 'unknown'].add(account['id'])
    by_prov = defaultdict(lambda: defaultdict(list))
    for entry in out_accounts.values():
        if entry['enabled']:
            for win, value in entry['windows'].items():
                by_prov[entry['provider'] or 'unknown'][win].append(value)

    pool_summary = {}
    for prov, windows in by_prov.items():
        count = len(eligible[prov])
        summary = {'eligible_accounts': count}
        for win in WINDOWS:
            values = windows.get(win, [])
            known = [w['remaining_usd'] for w in values if w['remaining_usd'] is not None]
            subtotal = round(sum(known), 2) if known else None
            summary.update({
                f'{win}_full_usd': round(sum(w['full_usd'] for w in values), 2),
                f'{win}_accounts': len(values),
                f'{win}_remaining_usd': subtotal if len(known) == count else None,
                f'{win}_known_remaining_usd': subtotal,
                f'{win}_remaining_accounts': len(known),
            })
        pool_summary[prov] = summary

    return {
        'generated_at_ms': now,
        'lookback_days': lookback_days,
        'accounts': out_accounts,
        'pool_summary': pool_summary,
    }

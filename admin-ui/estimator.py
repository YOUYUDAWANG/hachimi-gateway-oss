"""Read-only adapter for cpa-quota-estimator.sqlite. Fails closed/silent without blocking UI."""
import datetime
import json
import math
import os
from pathlib import Path
import sqlite3
import time

import backend


def estimator_db_path():
    override = os.getenv('HGE_ESTIMATOR_DB', '').strip()
    if override:
        return Path(override)
    return backend.HOME / '.cli-proxy-api' / 'data' / 'cpa-quota-estimator.sqlite'


def read_estimator(accounts=None, now_fn=time.time):
    path = estimator_db_path()
    if not path.exists() or not path.is_file():
        return {'available': False}
    try:
        conn = sqlite3.connect('file:' + str(path) + '?mode=ro', uri=True, timeout=0.4)
    except sqlite3.Error:
        return {'available': False}

    try:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA query_only=ON')
        deadline = time.monotonic() + 1.5
        conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 2000)

        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not tables:
            return {'available': False}

        # Map email / filename / stem -> HGE account_id
        identity_map = {}
        label_map = {}
        for a in (accounts or []):
            aid = a.get('id')
            if not aid:
                continue
            label_map[aid] = a.get('label') or a.get('email') or a.get('name') or aid
            for candidate in (a.get('email'), a.get('name'), (a.get('name') or '').removesuffix('.json')):
                if candidate:
                    identity_map[str(candidate).strip().lower()] = aid

        def resolve_aid(raw_acct):
            key = str(raw_acct or '').strip()
            if not key:
                return None
            return identity_map.get(key.lower()) or backend.opaque(key)

        ref_model = 'gpt-6-astra'
        ref_credits = 250.0
        fitted_at = None
        if 'weight_fits' in tables:
            fit_row = conn.execute('SELECT fitted_at, fit_json FROM weight_fits ORDER BY id DESC LIMIT 1').fetchone()
            if fit_row:
                fitted_at = int(fit_row['fitted_at']) * 1000 if fit_row['fitted_at'] and fit_row['fitted_at'] < 1e12 else fit_row['fitted_at']
                try:
                    fit = json.loads(fit_row['fit_json'] or '{}')
                    if isinstance(fit.get('reference_model'), str) and fit['reference_model']:
                        ref_model = fit['reference_model']
                    if backend.number(fit.get('reference_input_credits')) and fit['reference_input_credits'] > 0:
                        ref_credits = float(fit['reference_input_credits'])
                except ValueError:
                    pass

        ref_input_price = 10.0
        if 'model_prices' in tables:
            pr = conn.execute('SELECT input FROM model_prices WHERE model=?', (ref_model,)).fetchone()
            if pr and backend.number(pr['input']) and pr['input'] > 0:
                ref_input_price = float(pr['input'])
        credits_per_usd = ref_credits / ref_input_price
        default_tokens_per_usd = 1_000_000.0 / ref_input_price

        tokens_per_usd_by_acct = {}
        if 'usage_events' in tables:
            cutoff_30d = int(now_fn()) - 30 * 86400
            for r in conn.execute(
                'SELECT account, SUM(total_tokens) AS tok, SUM(cost_usd) AS usd '
                'FROM usage_events WHERE requested_at >= ? AND cost_usd > 0 GROUP BY account',
                (cutoff_30d,),
            ):
                if r['usd'] and r['usd'] > 0.01 and r['tok'] and r['tok'] > 0:
                    tokens_per_usd_by_acct[r['account']] = float(r['tok']) / float(r['usd'])

        per_account = {}
        if 'online_cycle_scales' in tables:
            scale_rows = conn.execute('''
                SELECT account, window, log_scale, precision, updated_at FROM (
                    SELECT s.*, ROW_NUMBER() OVER (
                        PARTITION BY account, window ORDER BY updated_at DESC, cycle_id DESC
                    ) AS rn
                    FROM online_cycle_scales s
                ) WHERE rn = 1
            ''').fetchall()
            for r in scale_rows:
                log_s = r['log_scale']
                prec = r['precision']
                if not backend.number(log_s) or abs(log_s) > 20:
                    continue
                aid = resolve_aid(r['account'])
                if not aid:
                    continue
                full_usd = math.exp(log_s)
                usd_low = usd_high = None
                confidence = 'low'
                if backend.number(prec) and prec > 0:
                    sigma = min(3.0, 1.0 / math.sqrt(prec))
                    usd_low = round(math.exp(log_s - 1.96 * sigma), 2)
                    usd_high = round(math.exp(log_s + 1.96 * sigma), 2)
                    confidence = 'high' if prec >= 25 else 'medium' if prec >= 6 else 'low'
                tok_rate = tokens_per_usd_by_acct.get(r['account'], default_tokens_per_usd)
                win_key = {'main': 'five_hour', 'primary': 'five_hour'}.get(r['window'], r['window'])
                entry = per_account.setdefault(aid, {
                    'account_id': aid,
                    'label': label_map.get(aid) or str(r['account']),
                    'windows': {},
                    'wasted_avg_pct': None,
                    'closed_cycles': 0,
                })
                upd = r['updated_at']
                entry['windows'][win_key] = {
                    'window': win_key,
                    'full_usd': round(full_usd, 2),
                    'usd_low': usd_low,
                    'usd_high': usd_high,
                    'full_credits': round(full_usd * credits_per_usd, 1),
                    'full_tokens': int(round(full_usd * tok_rate)),
                    'confidence': confidence,
                    'updated_at': int(upd * 1000) if backend.number(upd) and upd < 1e12 else upd,
                }

        # Waste stats from closed quota_cycles
        waste_summary = {'closed_cycles': 0, 'avg_peak_used_pct': None, 'avg_wasted_pct': None}
        if 'quota_cycles' in tables:
            cycle_rows = conn.execute('''
                SELECT account, COUNT(*) AS cnt, AVG(peak_used_percent) AS avg_peak
                FROM quota_cycles
                WHERE ended_at > 0 AND close_reason = 'observed_reset'
                GROUP BY account
            ''').fetchall()
            total_cnt = 0
            weighted_peak = 0.0
            for r in cycle_rows:
                cnt = int(r['cnt'] or 0)
                avg_peak = float(r['avg_peak'] or 0.0)
                if cnt <= 0:
                    continue
                total_cnt += cnt
                weighted_peak += cnt * avg_peak
                aid = resolve_aid(r['account'])
                if aid:
                    entry = per_account.setdefault(aid, {
                        'account_id': aid,
                        'label': label_map.get(aid) or str(r['account']),
                        'windows': {},
                        'wasted_avg_pct': None,
                        'closed_cycles': 0,
                    })
                    entry['closed_cycles'] = cnt
                    entry['wasted_avg_pct'] = round(max(0.0, 100.0 - avg_peak), 1)
            if total_cnt > 0:
                overall_peak = weighted_peak / total_cnt
                waste_summary = {
                    'closed_cycles': total_cnt,
                    'avg_peak_used_pct': round(overall_peak, 1),
                    'avg_wasted_pct': round(max(0.0, 100.0 - overall_peak), 1),
                }

        # Image isolation & monthly summaries from usage_events
        image_isolation = {
            'enabled': False, 'main_requests': 0, 'main_cost_usd': 0.0,
            'image_requests': 0, 'image_cost_usd': 0.0, 'image_tokens': 0,
        }
        now_sec = int(now_fn())
        cur_month = datetime.datetime.fromtimestamp(now_sec, datetime.timezone.utc).strftime('%Y-%m')
        monthly = {
            'month': cur_month, 'requests': 0, 'total_tokens': 0,
            'cost_usd': 0.0, 'main_cost_usd': 0.0, 'image_cost_usd': 0.0, 'months': [],
        }
        if 'usage_events' in tables:
            ue_cols = {r[1] for r in conn.execute('PRAGMA table_info(usage_events)')}
            has_scope = 'quota_scope' in ue_cols
            image_isolation['enabled'] = has_scope
            if has_scope:
                for r in conn.execute(
                    'SELECT quota_scope, COUNT(*) AS req, COALESCE(SUM(cost_usd), 0) AS usd, COALESCE(SUM(total_tokens), 0) AS tok '
                    'FROM usage_events WHERE requested_at >= ? GROUP BY quota_scope',
                    (now_sec - 30 * 86400,),
                ):
                    scope = str(r['quota_scope'] or 'main')
                    if scope == 'image':
                        image_isolation['image_requests'] += int(r['req'] or 0)
                        image_isolation['image_cost_usd'] = round(image_isolation['image_cost_usd'] + float(r['usd'] or 0), 4)
                        image_isolation['image_tokens'] += int(r['tok'] or 0)
                    else:
                        image_isolation['main_requests'] += int(r['req'] or 0)
                        image_isolation['main_cost_usd'] = round(image_isolation['main_cost_usd'] + float(r['usd'] or 0), 4)

            scope_expr_img = "CASE WHEN quota_scope='image' THEN cost_usd ELSE 0 END" if has_scope else '0'
            scope_expr_main = "CASE WHEN quota_scope!='image' THEN cost_usd ELSE 0 END" if has_scope else 'cost_usd'
            m_rows = conn.execute(f'''
                SELECT strftime('%Y-%m', datetime(requested_at, 'unixepoch')) AS month,
                       COUNT(*) AS requests,
                       COALESCE(SUM(total_tokens), 0) AS total_tokens,
                       COALESCE(SUM(cost_usd), 0) AS cost_usd,
                       COALESCE(SUM({scope_expr_main}), 0) AS main_cost_usd,
                       COALESCE(SUM({scope_expr_img}), 0) AS image_cost_usd
                FROM usage_events
                WHERE requested_at > 0
                GROUP BY month
                ORDER BY month DESC
                LIMIT 6
            ''').fetchall()
            months_list = []
            for r in m_rows:
                item = {
                    'month': r['month'],
                    'requests': int(r['requests'] or 0),
                    'total_tokens': int(r['total_tokens'] or 0),
                    'cost_usd': round(float(r['cost_usd'] or 0), 4),
                    'main_cost_usd': round(float(r['main_cost_usd'] or 0), 4),
                    'image_cost_usd': round(float(r['image_cost_usd'] or 0), 4),
                }
                months_list.append(item)
                if r['month'] == cur_month:
                    monthly.update({k: v for k, v in item.items() if k != 'months'})
            monthly['months'] = months_list

        return {
            'available': True,
            'updated_at': fitted_at,
            'reference_model': ref_model,
            'reference_input_credits': ref_credits,
            'accounts': per_account,
            'image_isolation': image_isolation,
            'monthly': monthly,
            'waste': waste_summary,
        }
    except Exception:
        return {'available': False}
    finally:
        conn.close()

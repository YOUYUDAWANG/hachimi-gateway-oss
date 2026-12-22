"""Quota freshness and conservative within-cycle forecasts."""
import math


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def decorate(quota, now):
    q = dict(quota)
    remaining = q.get('remaining')
    observed = q.get('observed_at')
    reset = q.get('reset_at')
    q['stale'] = not finite(observed) or now-observed > 3600000 or (finite(reset) and reset <= now)
    q['valid'] = finite(remaining) and 0 <= remaining <= 100
    q['forecast'] = {'status': 'insufficient', 'reason': '同一周期的有效样本不足'}
    if q['stale']:
        q['forecast'] = {'status': 'stale', 'reason': '数据已过期，等待新观测'}
        return q
    if not q['valid']:
        q['forecast'] = {'status': 'unknown', 'reason': '来源未提供有效剩余额度'}
        return q
    # Never extrapolate a provider increase or cross a reset boundary.
    unique = {p.get('at'): p for p in q.get('history', []) if finite(p.get('at')) and finite(p.get('remaining'))
              and 0 <= p['remaining'] <= 100 and p.get('reset_at') == reset and 0 <= now-p['at'] <= 24*3600000}
    points = sorted(unique.values(), key=lambda p: p['at'])
    if len(points) < 4 or points[-1]['at']-points[0]['at'] < 30*60000 or not finite(reset):
        return q
    if any(b['remaining'] > a['remaining'] + 0.5 for a, b in zip(points, points[1:])):
        q['forecast']['reason'] = '额度出现回升，暂不外推'
        return q
    duration = (points[-1]['at']-points[0]['at'])/3600000
    drop = points[0]['remaining']-points[-1]['remaining']
    if drop < 1:
        q['forecast'] = {'status': 'flat', 'reason': '近期变化太小，暂不估算耗尽时间'}
        return q
    rate = drop/duration
    hours_to_reset = (reset-now)/3600000
    hours_left = remaining/rate
    q['forecast'] = {'status': 'estimate', 'rate_per_hour': round(rate, 2),
        'hours_left': round(hours_left, 1), 'remaining_at_reset': max(0, round(remaining-rate*hours_to_reset, 1)),
        'exhausts_before_reset': hours_left < hours_to_reset, 'sample_count': len(points),
        'span_hours': round(duration, 1), 'reason': '按本周期近期平均消耗速度估算，非厂商承诺'}
    return q

#!/usr/bin/env python3
"""Mark ledger rows that Magpie's HTTP and CLI readers both reported for one request.

No row is deleted: the redundant copy gets dedup_reason='source_twin', which every report
already excludes. Default is a dry run; --apply writes, --undo restores.
"""
import argparse
from collections import defaultdict
from pathlib import Path
import sqlite3


def find_twins(db):
    """Return (kept, redundant) event keys for unambiguous one-to-one pairs."""
    groups = defaultdict(lambda: ([], []))
    rows = db.execute(
        """SELECT event_key, timestamp_ms, COALESCE(request_id, ''), device_id, agent, origin, model,
                  COALESCE(session_id, ''), input_tokens, output_tokens, cache_read_tokens, cache_write_tokens
           FROM external_usage_events
           WHERE dedup_reason = '' AND total_tokens > 0 AND origin IN ('magpie_session', 'magpie_gateway')"""
    )
    for key, ts, request, *identity in rows:
        groups[(ts // 1000, *identity)][0 if ts % 1000 == 0 else 1].append((key, request))
    pairs = []
    for whole, precise in groups.values():
        if len(whole) == len(precise) == 1:
            (keep, a), (drop, b) = whole[0], precise[0]
            if not a or not b or a == b:
                pairs.append((keep, drop))
    return pairs


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--db', type=Path, required=True)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument('--apply', action='store_true')
    mode.add_argument('--undo', action='store_true')
    args = ap.parse_args()
    uri = args.db.resolve().as_uri() + ('?mode=rw' if args.apply or args.undo else '?mode=ro')
    db = sqlite3.connect(uri, uri=True, timeout=30)
    if args.undo:
        with db:
            n = db.execute("UPDATE external_usage_events SET dedup_reason='' WHERE dedup_reason='source_twin'").rowcount
        print(f'restored {n}')
        return
    pairs = find_twins(db)
    usd = sum(db.execute('SELECT COALESCE(cost_usd, 0) FROM external_usage_events WHERE event_key=?', (d,)).fetchone()[0]
              for _, d in pairs)
    print(f'pairs {len(pairs)}, double-counted ${usd:.2f}')
    if args.apply:
        with db:
            for keep, drop in pairs:
                db.execute(
                    """UPDATE external_usage_events SET account = COALESCE(NULLIF(account, ''),
                         (SELECT account FROM external_usage_events WHERE event_key = ?)) WHERE event_key = ?""",
                    (drop, keep))
                db.execute("UPDATE external_usage_events SET dedup_reason='source_twin' WHERE event_key=?", (drop,))
        print(f'marked {len(pairs)}')


if __name__ == '__main__':
    main()

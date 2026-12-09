"""Restricted-area index per plot and for the whole site.

The index is derived from a published version's survey polygons. Correction
chains collapse to their effective leaf records so adjacent corrections count
as a single area; exclusion corridors are cut out of the restricted union.
Exact slab arithmetic keeps repeated reads and restored versions bit-for-bit
stable. A field briefing sheet freezes the published values and, when a late
withdrawal reaches a record held for that plot, keeps the briefed value while
marking the plot for re-briefing instead of releasing it on the old area.
"""
from fractions import Fraction
from functools import lru_cache
import json

from ..codec import payload_hash
from ..errors import ServiceError
from . import journal, withdrawals

LOW_LIMIT = Fraction(30, 100)
HIGH_LIMIT = Fraction(60, 100)
BAND_LOW = 'below_30'
BAND_MID = 'between_30_and_60'
BAND_HIGH = 'above_60'
SQUARE_METRE = Fraction(1)
PLACES = 4
# Geometry depends only on immutable published polygon payloads, so identical
# leaf sets reuse exact metrics across reads; the bound caps process memory.
GEOMETRY_CACHE = 4096


def setup(db):
    db.execute('''CREATE TABLE IF NOT EXISTS plot_briefing(
        plot TEXT PRIMARY KEY, version INTEGER NOT NULL,
        incident_sequence INTEGER NOT NULL, signature TEXT NOT NULL,
        restricted_area TEXT NOT NULL, total_area TEXT NOT NULL,
        ratio TEXT NOT NULL, band TEXT NOT NULL, note TEXT NOT NULL,
        briefed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    ) WITHOUT ROWID''')


# --------------------------------------------------------------------------
# Exact polygon union / difference via a vertical slab sweep.
# Survey vertices are integer metres. Horizontal/vertical edges stay on a pure
# integer path; only diagonal crossings construct a Fraction, so repeated
# reads stay both exact and cheap.
# --------------------------------------------------------------------------

def _crossings(ring, x):
    """Y coordinates where the vertical line at x crosses the ring, sorted."""
    points = []
    for (ax, ay), (bx, by) in zip(ring, ring[1:] + ring[:1]):
        if ax == bx:
            continue
        if (ax <= x < bx) or (bx <= x < ax):
            if ay == by:
                points.append(Fraction(ay))
            else:
                points.append(Fraction(ay * (bx - ax) + (by - ay) * (x - ax), bx - ax))
    points.sort()
    return points


def _union_area(add_rings, subtract_rings):
    """Union of add_rings minus union of subtract_rings, exact via winding."""
    rings = (*add_rings, *subtract_rings)
    xs = sorted({x for ring in rings for x, _y in ring})
    if len(xs) < 2:
        return Fraction(0)
    total = Fraction(0)
    for left, right in zip(xs, xs[1:]):
        width = right - left
        if width == 0:
            continue
        mid = (left + right) // 2 if (left + right) % 2 == 0 else Fraction(left + right, 2)
        add_intervals = [_crossings(ring, mid) for ring in add_rings]
        sub_intervals = [_crossings(ring, mid) for ring in subtract_rings]
        cuts = sorted({y for intervals in (*add_intervals, *sub_intervals) for y in intervals})
        for y_low, y_high in zip(cuts, cuts[1:]):
            probe = (y_low + y_high) / 2
            add_depth = sum(1 for crossings in add_intervals
                            if sum(1 for y in crossings if y > probe) % 2)
            sub_depth = sum(1 for crossings in sub_intervals
                            if sum(1 for y in crossings if y > probe) % 2)
            if add_depth > sub_depth:
                total += width * (y_high - y_low)
    return total


def ring_key(rings):
    return tuple(tuple((int(x), int(y)) for x, y in ring) for ring in rings)


@lru_cache(maxsize=GEOMETRY_CACHE)
def _cached_metric(restricted_key, corridor_key):
    add = [list(ring) for ring in restricted_key]
    sub = [list(ring) for ring in corridor_key]
    total = _union_area([*add, *sub], ())
    restricted = max(Fraction(0), _union_area(add, sub))
    return restricted, total


def union_area(add_rings, subtract_rings=()):
    """Public exact union-minus-difference entry point (also used by tests)."""
    add = [[(int(x), int(y)) for x, y in ring] for ring in add_rings]
    sub = [[(int(x), int(y)) for x, y in ring] for ring in subtract_rings]
    return _union_area(add, sub)


# --------------------------------------------------------------------------
# Effective leaves of the correction chain within one published version.
# --------------------------------------------------------------------------

def split_rows(rows, blocked):
    """Collapse corrects-chains to leaf records, dropping blocked evidence.

    Returns (plots, owners) where plots maps plot -> restricted/corridor leaf
    payloads and owners maps every surviving record id -> its plot.
    """
    survey = {row['record']: row for row in rows if row['record'] not in blocked}
    successors = {}
    for record, row in survey.items():
        payload = row['payload']
        if payload['corrects'] is not None and payload['mode'] != 'corridor':
            successors[payload['corrects']] = record
    plots = {}
    owners = {}
    for record, row in survey.items():
        if record in successors:
            continue
        payload = row['payload']
        owners[record] = payload['plot']
        bucket = plots.setdefault(payload['plot'], {'restricted': [], 'corridor': []})
        if payload['mode'] == 'corridor':
            target = payload['corrects']
            # A corridor only exempts a restriction that is still in force.
            if target in survey and target not in successors:
                bucket['corridor'].append(payload)
        else:
            bucket['restricted'].append(payload)
    return plots, owners


def load_version(db, version):
    if version == 0:
        return []
    rows = db.execute('SELECT record,payload FROM published_record WHERE version=?', (version,)).fetchall()
    return [{'record': row['record'], 'payload': json.loads(row['payload'])} for row in rows]


def blocked_records(incidents):
    return {record for record, notes in incidents.items()
            if any(note.effect == 'block' for note in notes)}


def plot_metric(leaves):
    restricted_key = ring_key(item['polygon'] for item in leaves['restricted'])
    corridor_key = ring_key(item['polygon'] for item in leaves['corridor'])
    restricted, total = _cached_metric(restricted_key, corridor_key)
    ratio = restricted / total if total > 0 else Fraction(0)
    return {'restricted_area': restricted, 'total_area': total, 'ratio': ratio}


def band_for(ratio):
    if ratio < LOW_LIMIT:
        return BAND_LOW
    if ratio <= HIGH_LIMIT:
        return BAND_MID
    return BAND_HIGH


def leaf_signature(leaves):
    evidence = sorted(
        (item['mode'], tuple(map(tuple, item['polygon'])), item['corrects'])
        for group in leaves.values() for item in group
    )
    return payload_hash(evidence)


def parent_version(db, version):
    if not version:
        return 0
    event = db.execute('SELECT parent,restored FROM activation_event WHERE version=?', (version,)).fetchone()
    if event is None:
        return 0
    # A restore is materialised from the restored version, so its baseline for
    # deltas is the parent of that restored version, matching its original view.
    if event['restored'] is not None:
        return parent_version(db, event['restored'])
    return event['parent'] if event['parent'] is not None else 0


def build_index(db, version, incidents, *, apply_overlay):
    """Compute per-plot metrics, site totals, deltas against the parent and
    enough provenance to detect stale field briefings.

    Withdrawal overlays only change the live head view. A read pinned to a
    historical version (including a restored release) reproduces exactly what
    that version published.
    """
    blocked = blocked_records(incidents) if apply_overlay else set()
    rows = load_version(db, version)
    plots, owners = split_rows(rows, blocked)
    all_owners = {row['record']: row['payload']['plot'] for row in rows}
    previous = parent_version(db, version)
    prior_plots = {}
    prior = {}
    if previous:
        prior_plots, _ = split_rows(load_version(db, previous), set())
        prior = {name: plot_metric(bucket) for name, bucket in prior_plots.items()}
    entries = []
    site_restricted = Fraction(0)
    site_total = Fraction(0)
    # A plot whose live leaves were all withdrawn still reads back as zero
    # restricted area rather than disappearing from the field index.
    plot_names = sorted(set(plots) | set(all_owners.values()))
    for name in plot_names:
        leaves = plots.get(name, {'restricted': [], 'corridor': []})
        metric = plot_metric(leaves)
        old = prior.get(name)
        delta = metric['restricted_area'] - old['restricted_area'] if old else metric['restricted_area']
        old_band = band_for(old['ratio']) if old else None
        prior_leaves = prior_plots.get(name, {'restricted': [], 'corridor': []})
        # Equal net delta still counts as a change when the underlying evidence
        # moved (adjacent corrections replaced, records withdrawn, corridors cut).
        changed = (old is None or delta != 0 or old_band != band_for(metric['ratio'])
                   or leaf_signature(leaves) != leaf_signature(prior_leaves))
        entries.append({
            'plot': name,
            'restricted_area': metric['restricted_area'],
            'total_area': metric['total_area'],
            'ratio': metric['ratio'],
            'band': band_for(metric['ratio']),
            'delta': delta,
            'changed': changed,
            'signature': leaf_signature(leaves),
            'sub_square_metre': 0 < metric['restricted_area'] < SQUARE_METRE,
        })
        site_restricted += metric['restricted_area']
        site_total += metric['total_area']
    site_ratio = site_restricted / site_total if site_total > 0 else Fraction(0)
    prior_site = sum((item['restricted_area'] for item in prior.values()), Fraction(0))
    site = {
        'restricted_area': site_restricted,
        'total_area': site_total,
        'ratio': site_ratio,
        'band': band_for(site_ratio),
        'delta': site_restricted - prior_site if prior else site_restricted,
        'sub_square_metre': 0 < site_restricted < SQUARE_METRE,
    }
    return {'entries': entries, 'site': site, 'plots': plots, 'owners': owners,
            'all_owners': all_owners, 'blocked': blocked, 'previous': previous}


def decimal(value, places=PLACES):
    # Round half away from zero so tiny (sub-square-metre) values are not lost.
    scale = 10 ** places
    scaled = value * scale
    if scaled >= 0:
        numerator = (scaled.numerator * 2 + scaled.denominator) // (2 * scaled.denominator)
    else:
        numerator = -(((-scaled).numerator * 2 + (-scaled).denominator) // (2 * (-scaled).denominator))
    return f'{float(Fraction(numerator, scale)):.{places}f}'


def present(entry):
    return {
        'plot': entry['plot'],
        'restricted_area_sqm': decimal(entry['restricted_area']),
        'total_area_sqm': decimal(entry['total_area']),
        'restricted_ratio': decimal(entry['ratio']),
        'band': entry['band'],
        'delta_sqm': decimal(entry['delta']),
        'changed': entry['changed'],
        'sub_square_metre': entry['sub_square_metre'],
    }


def present_site(site):
    return {
        'restricted_area_sqm': decimal(site['restricted_area']),
        'total_area_sqm': decimal(site['total_area']),
        'restricted_ratio': decimal(site['ratio']),
        'band': site['band'],
        'delta_sqm': decimal(site['delta']),
        'sub_square_metre': site['sub_square_metre'],
    }


def briefing_view(db, entry, incidents, info):
    row = db.execute('SELECT * FROM plot_briefing WHERE plot=?', (entry['plot'],)).fetchone()
    if row is None:
        return None
    plot = entry['plot']
    late_blocks = sorted(
        record for record in info['all_owners']
        if info['all_owners'][record] == plot
        and any(note.effect == 'block' and note.sequence > row['incident_sequence']
                for note in incidents.get(record, ()))
    )
    stale = (row['signature'] != entry['signature']
             or Fraction(row['restricted_area']) != entry['restricted_area']
             or bool(late_blocks))
    return {
        'briefed_version': row['version'],
        'briefed_incident_sequence': row['incident_sequence'],
        'briefed_restricted_area_sqm': decimal(Fraction(row['restricted_area'])),
        'briefed_band': row['band'],
        'note': row['note'],
        'late_withdrawn_records': late_blocks,
        'rebrief_required': bool(stale),
        'disposition': 'hold_briefed_value_pending_rebrief' if stale else 'current',
    }


def index(db, data):
    from .postings import resolve_version
    head = journal.current(db)
    pinned = data.get('version') is not None
    version = resolve_version(db, data.get('version'))
    watermark = withdrawals.sequence(db)
    incidents = withdrawals.active(db)
    # Only the live head sees the withdrawal overlay; pinned historical reads
    # reproduce the published evidence of that version.
    info = build_index(db, version, incidents, apply_overlay=not pinned)
    plot = data.get('plot')
    if plot is not None:
        plot = journal.identifier(plot, 'plot')
    size = journal.integer(data.get('limit', 100), 1, 2500, 'limit')
    selected = [item for item in info['entries'] if plot is None or item['plot'] == plot]
    if plot is not None and not selected:
        raise ServiceError(404, 'plot_unknown', 'The plot has no effective survey area in this version')
    cursor = data.get('after')
    if cursor is not None:
        journal.identifier(cursor, 'after')
        selected = [item for item in selected if item['plot'] > cursor]
    page = selected[:size]
    views = []
    for entry in page:
        view = present(entry)
        view['briefing'] = briefing_view(db, entry, incidents, info) if not pinned else None
        views.append(view)
    return {
        'version': version,
        'live_version': head,
        'incident_sequence': watermark,
        'previous_version': info['previous'],
        'site': present_site(info['site']),
        'plots': views,
        'next_after': page[-1]['plot'] if len(selected) > len(page) else None,
    }


def record_briefing(db, data):
    from .postings import resolve_version
    plot = journal.identifier(data.get('plot'), 'plot')
    head = journal.current(db)
    version = resolve_version(db, data.get('version'))
    if version != head:
        raise ServiceError(409, 'version_not_live', 'Briefing sheets can only be recorded for the live version')
    note = journal.text(data.get('note', 'field briefing sheet'), 'note', 200)
    incidents = withdrawals.active(db)
    info = build_index(db, version, incidents, apply_overlay=True)
    match = next((item for item in info['entries'] if item['plot'] == plot), None)
    if match is None:
        raise ServiceError(404, 'plot_unknown', 'The plot has no effective survey area in this version')
    watermark = withdrawals.sequence(db)
    db.execute('''INSERT INTO plot_briefing(plot,version,incident_sequence,signature,
        restricted_area,total_area,ratio,band,note) VALUES(?,?,?,?,?,?,?,?,?)
        ON CONFLICT(plot) DO UPDATE SET version=excluded.version,
        incident_sequence=excluded.incident_sequence, signature=excluded.signature,
        restricted_area=excluded.restricted_area, total_area=excluded.total_area,
        ratio=excluded.ratio, band=excluded.band, note=excluded.note,
        briefed_at=CURRENT_TIMESTAMP''',
               (plot, version, watermark, match['signature'], str(match['restricted_area']),
                str(match['total_area']), str(match['ratio']), match['band'], note))
    return {'plot': plot, 'version': version, 'incident_sequence': watermark,
            'briefed_restricted_area_sqm': decimal(match['restricted_area']),
            'briefed_band': match['band'], 'note': note, 'rebrief_required': False}

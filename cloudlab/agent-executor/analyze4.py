"""Consistent QC and descriptive AX summaries. Never exclude a run by its latency.

Legacy input requires --legacy-descriptive; historical valid only proves layout.
An explicit exclusion manifest is auditable and accompanied by sensitivity output.
"""
import argparse
import glob
import json
import math
from pathlib import Path
import statistics

from placement import check_layout


def welch(a, b):
    if min(len(a), len(b)) < 2:
        raise ValueError('Welch requires at least two samples per group')
    va = statistics.variance(a) / len(a)
    vb = statistics.variance(b) / len(b)
    if va + vb == 0:
        raise ValueError('Zero variance: inferential estimate undefined')
    t = (statistics.mean(a) - statistics.mean(b)) / math.sqrt(va + vb)
    df = (va + vb) ** 2 / (va ** 2 / (len(a) - 1) + vb ** 2 / (len(b) - 1))
    return t, betainc(df / 2, .5, df / (df + t * t))


def betainc(a, b, x):
    """Regularised incomplete beta via continued fraction (Numerical Recipes)."""
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    lbeta = math.lgamma(a) + math.lgamma(b) - math.lgamma(a + b)
    front = math.exp(math.log(x) * a + math.log(1 - x) * b - lbeta) / a
    f, c, d = 1.0, 1.0, 0.0
    for i in range(0, 200):
        m = i // 2
        if i == 0:
            num = 1.0
        elif i % 2 == 0:
            num = (m * (b - m) * x) / ((a + 2 * m - 1) * (a + 2 * m))
        else:
            num = -((a + m) * (a + b + m) * x) / ((a + 2 * m) * (a + 2 * m + 1))
        d = 1.0 + num * d
        if abs(d) < 1e-30:
            d = 1e-30
        d = 1.0 / d
        c = 1.0 + num / c
        if abs(c) < 1e-30:
            c = 1e-30
        f *= c * d
    return front * (f - 1.0)



def quality_error(r, legacy=False):
    if not isinstance(r, dict) or r.get('layout') not in ('local', 'split'):
        return 'not an experiment result'
    if r.get('valid') is not True:
        return 'valid is not explicitly true'
    if not isinstance(r.get('rounds'), int) or isinstance(r.get('rounds'), bool) or r['rounds'] < 1:
        return 'invalid rounds'
    w = r.get('wall_ms')
    if isinstance(w, bool) or not isinstance(w, (float, int)) or not math.isfinite(w) or w <= 0:
        return 'invalid wall_ms'
    place = r.get('placement')
    if not isinstance(place, dict) or any(not isinstance(v, dict) for v in place.values()):
        return 'malformed placement evidence'
    valid, reason = check_layout(place, r['layout'])
    if not valid:
        return 'placement: ' + reason
    if len(r['placement']) != 2:
        return 'expected two measured actors'
    if r.get('schema_version') != 2:
        return None if legacy else 'legacy record: use --legacy-descriptive for limited historical summaries'
    if r.get('status') != 'ok' or r.get('error') or r.get('cleanup_ok') is not True:
        return 'experiment/cleanup did not complete'
    agents = r.get('agents', [])
    if not isinstance(agents, list) or len(agents) != 2 or any(not isinstance(a, dict) for a in agents):
        return 'malformed agent results'
    if any(a.get('rounds') != r['rounds'] or a.get('status') != 'ok'
                              or a.get('mode') != r.get('mode') or a.get('error') for a in agents):
        return 'agent result incomplete or mode differs'
    if r.get('placement_after') != r['placement']:
        return 'placement changed or final evidence missing'
    return None


def configuration(r):
    # Different protocols, rounds, model and known network conditions never pool silently.
    keys = ('schema_version', 'rounds', 'mode', 'model', 'latency_ms',
            'transport', 'payload', 'measurement', 'extra_rtt_ms', 'rtt_verified')
    return tuple(json.dumps(r.get(k), sort_keys=True) for k in keys)


def summarize(rows):
    groups = {layout: [r['wall_ms'] for r in rows if r['layout'] == layout]
              for layout in ('local', 'split')}
    out = {}
    for layout, values in groups.items():
        out[layout] = {'n': len(values)}
        if values:
            out[layout].update(mean_ms=statistics.mean(values),
                               sd_ms=statistics.stdev(values) if len(values) > 1 else None)
    if groups['local'] and groups['split']:
        diff = statistics.mean(groups['split']) - statistics.mean(groups['local'])
        out['split_minus_local_ms'] = diff
        out['split_slowdown_percent_relative_to_local'] = 100 * diff / statistics.mean(groups['local'])
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('pattern', help='quoted glob; supports ** recursive patterns')
    ap.add_argument('--legacy-descriptive', action='store_true')
    ap.add_argument('--exclude', type=Path, help='JSON object: input path (relative to manifest) -> independent QC reason')
    ap.add_argument('--welch', action='store_true', help='optional exploratory Welch comparison of QC-passed new records')
    ap.add_argument('--output-json', type=Path)
    a = ap.parse_args(argv)
    exclusions = {}
    if a.exclude:
        raw = json.loads(a.exclude.read_text())
        if not isinstance(raw, dict) or any(not isinstance(v, str) or not v.strip() for v in raw.values()):
            ap.error('exclusion manifest needs a nonempty independent QC reason for every path')
        exclusions = {str((a.exclude.parent / k).resolve()): v for k, v in raw.items()}
    paths = sorted(glob.glob(a.pattern, recursive=True))
    eligible, rejected = [], []
    seen = set()
    for p in paths:
        path = str(Path(p).resolve())
        seen.add(path)
        try:
            r = json.loads(Path(p).read_text())
            reason = quality_error(r, a.legacy_descriptive)
        except (ValueError, TypeError, KeyError) as e:
            reason = 'malformed result: ' + type(e).__name__
        if reason:
            rejected.append({'file': p, 'reason': reason})
        else:
            eligible.append((path, r))
    if set(exclusions) - seen:
        ap.error('exclusion manifest references an input not matched by the glob')
    report = {'matched': len(paths), 'qc_rejected': rejected,
              'explicit_exclusions': exclusions, 'groups': []}
    configs = sorted(set(configuration(r) for _, r in eligible))
    for config in configs:
        full = [(p, r) for p, r in eligible if configuration(r) == config]
        selected = [r for p, r in full if p not in exclusions]
        item = {'configuration': config, 'included_files': [p for p, r in full if p not in exclusions],
                'summary': summarize(selected), 'all_qc_passed_sensitivity': summarize([r for _, r in full])}
        if a.welch:
            if not selected or any(r.get('schema_version') != 2 for r in selected):
                item['welch_unavailable'] = 'legacy evidence supports descriptive output only'
            else:
                try:
                    t, p = welch(*[[r['wall_ms'] for r in selected if r['layout'] == layout]
                                   for layout in ('split', 'local')])
                    item['exploratory_welch'] = {'t': t, 'two_sided_p': p}
                except ValueError as e:
                    item['welch_unavailable'] = str(e)
        report['groups'].append(item)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if a.output_json:
        a.output_json.write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n')
    return 0 if eligible else 1


if __name__ == '__main__':
    raise SystemExit(main())

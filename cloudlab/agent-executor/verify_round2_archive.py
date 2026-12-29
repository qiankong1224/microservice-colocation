"""Recompute second-round published evidence offline in a new directory.

Uses the archived, hash-checked analysis sources. No experimental replay or SSH.
The receipt is written outside the immutable publication and raw data.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tarfile


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify(publication, work):
    publication = publication.absolute()
    work.mkdir(parents=True, exist_ok=False)
    manifest = json.loads((publication / 'manifest.json').read_text())
    for name, digest in manifest.items():
        path = publication / name
        if not path.resolve().is_relative_to(publication.resolve()) or sha(path) != digest:
            raise ValueError('Published manifest mismatch: ' + name)
    for archive, folder in (('raw-complete-campaign.tar.gz', 'raw'),
                            ('frozen-runtime-source.tar.gz', 'source')):
        with tarfile.open(publication / archive) as package:
            package.extractall(work / folder, filter='data')
    root = work / 'raw'
    source = work / 'source'
    frozen = json.loads((publication / 'frozen-source-hashes.json').read_text())
    for name, digest in frozen['files'].items():
        if sha(source / name) != digest:
            raise ValueError('Frozen source mismatch: ' + name)
    pipeline = json.loads((root / 'pipeline.json').read_text())
    if pipeline['status'] != 'completed' or frozen['source_git'] != pipeline['source_git']:
        raise ValueError('Completed campaign and exact source provenance required')
    for name, digest in pipeline['preserved_e1_sha256'].items():
        if sha(root / name) != digest:
            raise ValueError('E1 changed during continuation: ' + name)
    plan = root / 'e4-frozen-repeat-plan.json'
    if sha(plan) != pipeline['e4_repeat_plan_sha256']:
        raise ValueError('Frozen repeat plan mismatch')
    code = source / 'cloudlab/agent-executor'

    def run(name, args):
        process = subprocess.run([sys.executable, str(code / name), *map(str, args)],
                                 text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        (work / (name + '.log')).write_text(process.stdout)
        if process.returncode:
            raise ValueError('Offline recomputation failed: ' + name)

    derived = work / 'recomputed'
    derived.mkdir()
    e1_output = derived / 'e1-control'
    run('e1_control_analyze.py', [root / 'e1-control', '--output', e1_output])
    checks = {}

    def compare(original, regenerated, names):
        hashes = {}
        for name in names:
            if (original / name).read_bytes() != (regenerated / name).read_bytes():
                raise ValueError('Recomputed bytes differ: ' + str(original / name))
            hashes[name] = sha(regenerated / name)
        return hashes

    checks['e1-control'] = compare(root / 'e1-control/analysis', e1_output,
                                   ('runs.csv', 'summary.json', 'paired-api-effect.csv', 'timelines.json'))
    for part in ('e4-pilot', 'e4-repeat'):
        original = root / part
        target = derived / part
        target.mkdir()
        for path in [original / 'raw', original / 'supervisor.json',
                     *original.glob('*-measurement.json'), *original.glob('netem-*')]:
            destination = target / path.name
            if path.is_dir():
                shutil.copytree(path, destination)
            else:
                shutil.copy2(path, destination)
        args = [target]
        if part == 'e4-repeat':
            args += ['--repeat-plan', plan]
        run('e4_analyze.py', args)
        names = ['samples.csv', 'checks.json']
        if part == 'e4-repeat':
            # Derive tables only; no matplotlib or remote runtime required.
            process = subprocess.run([sys.executable, '-c',
                'import sys; from pathlib import Path; '
                'sys.path.insert(0,sys.argv[1]); '
                'from round2_present import e4_summary; e4_summary(Path(sys.argv[2]))',
                str(code), str(target / 'analysis')], text=True, capture_output=True)
            if process.returncode:
                raise ValueError('Offline E4 summary recomputation failed')
            names += ['summary.csv', 'paired-direct.csv']
        checks[part] = compare(original / 'analysis', target / 'analysis', names)
        for name, digest in checks[part].items():
            if sha(publication / part / 'analysis' / name) != digest:
                raise ValueError('Public table differs from original: ' + part + '/' + name)
    for name, digest in checks['e1-control'].items():
        if sha(publication / 'e1-control/analysis' / name) != digest:
            raise ValueError('Public E1 table differs from original: ' + name)
    figure_checks = {}
    for part, table in (('e1-control', 'runs.csv'), ('e4-repeat', 'samples.csv')):
        folder = publication / part / 'figures'
        provenance = json.loads((folder / 'provenance.json').read_text())
        if provenance['source_sha256'] != checks[part][table] or provenance['n_per_cell'] != 3:
            raise ValueError('Figure source provenance mismatch: ' + part)
        for name in ('business', 'traffic'):
            raw = (folder / (name + '.png')).read_bytes()
            if raw[:8] != b'\x89PNG\r\n\x1a\n' or raw[12:16] != b'IHDR':
                raise ValueError('Invalid PNG: ' + part + '/' + name)
            width, height = struct.unpack('>II', raw[16:24])
            if width * 9 != height * 16 or width < 1600:
                raise ValueError('Expected projection-size 16:9 figure')
            figure_checks[part + '/' + name] = {'width': width, 'height': height,
                                               'verified_csv_source': True}
    receipt = {'status': 'passed', 'source_git': frozen['source_git'],
               'publication_manifest_sha256': sha(publication / 'manifest.json'),
               'recomputed_files': checks, 'figures': figure_checks,
               'preserved_e1_unchanged': True,
               'remote_connections': 0, 'experimental_samples_replayed': 0,
               'model_calls': 0}
    (work / 'receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
    return receipt


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('publication', type=Path)
    parser.add_argument('--work', type=Path, required=True)
    options = parser.parse_args()
    print(json.dumps(verify(options.publication, options.work), indent=2))

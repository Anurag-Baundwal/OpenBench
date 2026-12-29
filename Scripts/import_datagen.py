"""Inventory by default. Use --upload only for authorized historical sources."""
import argparse
import json
import lzma
from pathlib import Path
import re
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'Client'))
import datagen_upload as data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folders', nargs='+', type=Path)
    parser.add_argument('--upload', action='store_true')
    args = parser.parse_args()
    bucket = '4pc-engine/sf-4pc-datagen-198-staging'
    if args.upload:
        from huggingface_hub import HfApi
        api = HfApi()
        if not api.bucket_info(bucket).private:
            raise SystemExit('Expected private staging')
    errors = total = 0
    seen, names = set(), {}
    for folder in args.folders:
        if not folder.is_dir():
            print('Unavailable:', folder, file=sys.stderr)
            errors += 1
            continue
        for path in sorted(folder.rglob('198.*.bin*')):
            if not re.fullmatch(r'198\.\d+\.\d+\.bin(?:\.xz)?', path.name):
                continue
            row = dict(source=str(path))
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    archive = path
                    if path.suffix == '.bin':
                        data.inspect_archive(path)
                        archive = Path(tmp) / (path.name + '.xz')
                        archive.write_bytes(lzma.compress(path.read_bytes()))
                    info = data.inspect_archive(archive)
                    row.update(info)
                    if names.setdefault(archive.name, info['raw']) != info['raw']:
                        raise ValueError('Filename conflict')
                    if info['raw'] in seen:
                        row['status'] = 'duplicate'
                    else:
                        row['status'] = data.stage(api, bucket, archive, info) if args.upload else 'valid'
                        seen.add(info['raw'])
                        total += info['positions']
            except Exception as exc:
                row['error'] = type(exc).__name__
                errors += 1
            print(json.dumps(row), flush=True)
    print('Unique archives:', len(seen), 'positions:', total, 'errors:', errors, file=sys.stderr)
    return int(bool(errors))


if __name__ == '__main__':
    sys.exit(main())

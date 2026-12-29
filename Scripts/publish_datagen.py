"""Publish only #198. Receipts use the Hub upload time, never the source mtime."""
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

from huggingface_hub import CommitOperationAdd, HfApi

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'Client'))
import datagen_upload as data

REPO = '4pc-engine/sf-4pc-datagen-198'
BUCKET = REPO + '-staging'
INDEX = 'archives.json'
INCOMING = re.compile(r'incoming/([0-9a-f]{64})/(198\.\d+\.\d+\.bin\.xz)')
DATASET = dict(repo_id=REPO, repo_type='dataset')


def verified(api, expected):
    paths = list(expected)
    found = api.get_paths_info(paths=paths, **DATASET)
    actual = {}
    for file in found:
        if file.lfs:
            actual[file.path] = file.lfs.sha256
        else:
            with tempfile.TemporaryDirectory() as tmp:
                path = api.hf_hub_download(filename=file.path, local_dir=tmp,
                                           force_download=True, **DATASET)
                actual[file.path] = data.sha(Path(path).read_bytes())
    if actual != expected:
        raise ValueError('Published file missing or changed. Keeping staged copies.')


def ready(receipt, source, now):
    return (receipt.uploaded_at is not None and source.uploaded_at is not None
            and source.uploaded_at <= receipt.uploaded_at
            and now - receipt.uploaded_at.timestamp() >= 86400)


def publish(api):
    if not api.bucket_info(BUCKET).private:
        raise ValueError('Expected private staging')
    tree = {entry.path: entry for entry in api.list_bucket_tree(BUCKET, recursive=True)
            if entry.type == 'file'}
    keys = sorted(k for k in tree if INCOMING.fullmatch(k))
    head = api.dataset_info(REPO)
    files = {f.rfilename for f in head.siblings}
    index = {}
    if INDEX in files:
        path = api.hf_hub_download(filename=INDEX, revision=head.sha, **DATASET)
        index = json.loads(Path(path).read_bytes())
    if {k for k in files if k.endswith('.bin.xz')} != set(index):
        raise ValueError('Unexpected dataset files or stale archive index')
    by_raw = {v['raw']: k for k, v in index.items()}
    pending, expired = [], []
    for key in keys:
        receipt = 'verified/' + key
        if receipt not in tree:
            pending.append(key)
        elif ready(tree[receipt], tree[key], time.time()):
            expired.append(key)
        elif tree[key].uploaded_at and tree[receipt].uploaded_at and (
                tree[key].uploaded_at > tree[receipt].uploaded_at):
            pending.append(key)
    errors = duplicates = published = cleaned = positions = 0
    for group, cleanup in [(pending, False), (expired, True)]:
        for start in range(0, len(group), 100):
            batch = group[start:start + 100]
            with tempfile.TemporaryDirectory() as tmp:
                paths = {k: Path(tmp) / ('%d.xz' % i) for i, k in enumerate(batch)}
                api.download_bucket_files(BUCKET, list(paths.items()), raise_on_missing_files=True)
                operations, checked, expected = [], [], {}
                for key, path in paths.items():
                    digest, name = INCOMING.fullmatch(key).groups()
                    try:
                        info = data.inspect_archive(path)
                        if info['digest'] != digest:
                            raise ValueError('Wrong object hash')
                        if name in index and index[name]['raw'] != info['raw']:
                            raise ValueError('Conflicting filename')
                        if info['raw'] not in by_raw:
                            if cleanup:
                                raise ValueError('Missing publication')
                            operations.append(CommitOperationAdd(path_in_repo=name, path_or_fileobj=path))
                            index[name] = info
                            by_raw[info['raw']] = name
                            positions += info['positions']
                            published += 1
                        elif not cleanup:
                            duplicates += 1
                        dest = by_raw[info['raw']]
                        expected[dest] = index[dest]['digest']
                        checked.append(key)
                    except Exception as exc:
                        print('Retaining', name, type(exc).__name__, flush=True)
                        errors += 1
                if operations:
                    operations.append(CommitOperationAdd(path_in_repo=INDEX,
                        path_or_fileobj=json.dumps(index, indent=2, sort_keys=True).encode()))
                    head = api.create_commit(operations=operations, parent_commit=head.sha,
                        commit_message='Publish %d datagen archives for #198' % (len(operations)-1),
                        **DATASET)
                    head = api.dataset_info(REPO, revision=head.oid)
                if not checked:
                    continue
                verified(api, expected)
                if cleanup:
                    current = {x.path: x for x in api.get_bucket_paths_info(BUCKET, checked)}
                    if any(current.get(k) != tree[k] for k in checked):
                        raise ValueError('Bucket changed during cleanup')
                    # A partial delete can leave harmless receipts. Never remove
                    # the receipts first, and verify again on a subsequent retry.
                    api.batch_bucket_files(BUCKET, delete=checked)
                    api.batch_bucket_files(BUCKET, delete=['verified/' + k for k in checked])
                    cleaned += len(checked)
                else:
                    api.batch_bucket_files(BUCKET, add=[
                        (json.dumps({'sha256': k.split('/')[1], 'dataset': REPO,
                                     'revision': head.sha}).encode(), 'verified/' + k)
                        for k in checked])
                print('Verified batch:', len(checked), flush=True)
    print('Published:', published, 'positions:', positions, 'duplicates:', duplicates,
          'removed:', cleaned, 'staged:', len(keys)-cleaned, 'errors:', errors)
    return int(bool(errors))


if __name__ == '__main__':
    token = os.environ.pop('DATAGEN_PUBLISH_TOKEN', None)
    if os.getenv('GITHUB_ACTIONS') and not token:
        raise SystemExit('Missing DATAGEN_PUBLISH_TOKEN')
    sys.exit(publish(HfApi(token=token, endpoint='https://huggingface.co')))

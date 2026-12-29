"""Opt-in staging of finalized 4PC archives. One worker per Client directory."""
import hashlib
import json
import lzma
import os
from pathlib import Path
import random
import re
import struct
import tempfile
import threading
import time
import uuid


def sha(data):
    return hashlib.sha256(data).hexdigest()


def inspect_archive(path):
    """Check XZ integrity, training header, record alignment and result fields."""
    data = path.read_bytes()
    raw = lzma.decompress(data) if path.suffix == '.xz' else data
    magic, count, schema, _ = struct.unpack_from('<8sQQQ', raw)
    width = {b'NNUEDAT2': 188, b'NNUEDAT3': 196}.get(magic)
    if (not width or not count or schema != 0x4650434654303031
            or len(raw) != 32 + count * width
            or max(raw[192::width]) > 3 or set(raw[193::width]) - {0, 1, 255}):
        raise ValueError('Invalid training records')
    return dict(raw=sha(raw), digest=sha(data), positions=count)


def fetch(api, bucket, key, path):
    api.download_bucket_files(bucket, [(key, str(path))], raise_on_missing_files=True)
    return path.read_bytes()


def stage(api, bucket, path, info):
    key = 'incoming/%s/%s' % (info['digest'], path.name)
    if not list(api.get_bucket_paths_info(bucket, [key])):
        api.batch_bucket_files(bucket, add=[(str(path), key)])
    with tempfile.TemporaryDirectory() as tmp:
        if sha(fetch(api, bucket, key, Path(tmp) / 'check')) != info['digest']:
            raise ValueError('Staged bytes differ')
    return key


def preflight(api, bucket):
    if not api.bucket_info(bucket).private:
        raise ValueError('Expected a private staging bucket')
    key = 'probes/' + uuid.uuid4().hex
    api.batch_bucket_files(bucket, add=[(b'OpenBench', key)])
    api.batch_bucket_files(bucket, delete=[key])


class Uploader:
    def __init__(self, api, bucket, folder):
        self.api, self.bucket, self.folder = api, bucket, folder
        folder.mkdir(parents=True, exist_ok=True)
        self.journal = folder / ('.uploads-' + sha(bucket.encode())[:16] + '.json')
        self.pattern = re.compile(re.escape(folder.name) + r'\.\d+\.\d+\.bin\.xz')
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        if self.journal.exists():
            self.state = json.loads(self.journal.read_text())
        else:
            # Existing files have a separate import path. Persist this boundary
            # before joining the queue, even when the directory is empty.
            self.state = {p.name: [self.signature(p), 'historical'] for p in self.files()}
            self.save()
        self.scan()

    def files(self):
        return (p for p in self.folder.glob('*.bin.xz') if self.pattern.fullmatch(p.name))

    @staticmethod
    def signature(path):
        stat = path.stat()
        return [stat.st_size, stat.st_mtime_ns]

    def save(self):
        tmp = self.journal.with_suffix('.tmp')
        tmp.write_text(json.dumps(self.state))
        tmp.replace(self.journal)

    def scan(self):
        with self.lock:
            changed = False
            for path in self.files():
                sig = self.signature(path)
                if self.state.get(path.name, [None])[0] != sig:
                    self.state[path.name] = [sig, None]
                    changed = True
            if changed:
                self.save()
                self.wake.set()
            return [(name, sig) for name, (sig, result) in self.state.items() if not result]

    def gate(self):
        while len(self.scan()) >= 3:
            print('Datagen: paused with three or more pending uploads', flush=True)
            for _ in range(10):
                if Path('openbench.exit').exists():
                    return False
                time.sleep(1)
        return not Path('openbench.exit').exists()

    def send(self, name, sig):
        path = self.folder / name
        info = inspect_archive(path)
        stage(self.api, self.bucket, path, info)
        with self.lock:
            if self.signature(path) == sig:
                self.state[name] = [sig, info['digest']]
                self.save()
                print('Datagen: verified', name, flush=True)

    def run(self):
        delay = 5
        while not self.stop.is_set():
            self.wake.clear()
            failed = False
            try:
                for name, sig in self.scan():
                    if self.stop.is_set():
                        return
                    try:
                        self.send(name, sig)
                    except Exception as exc:
                        failed = True
                        print('Datagen: retrying', name, type(exc).__name__, flush=True)
            except Exception as exc:
                failed = True
                print('Datagen: scan failed', type(exc).__name__, flush=True)
            self.wake.wait(random.uniform(delay, delay * 1.2) if failed else 5)
            delay = min(240, delay * 2) if failed else 5

    def close(self, timeout=90):
        deadline = time.monotonic() + timeout
        self.wake.set()
        while self.scan() and time.monotonic() < deadline and self.thread.is_alive():
            time.sleep(1)
        self.stop.set()
        self.wake.set()
        self.thread.join(timeout=3)
        for name, _ in self.scan():
            print('Datagen: still pending', name)
        if self.thread.is_alive():
            raise SystemExit('Upload still in flight. Restart to reconcile the journal.')


def start(token):
    test = os.getenv('OB_DATAGEN_TEST')
    bucket = os.getenv('OB_DATAGEN_BUCKET')
    if not any((test, bucket, token)):
        return None
    if not (test and test.isdecimal() and bucket and token):
        raise SystemExit('Set OB_DATAGEN_TEST, OB_DATAGEN_BUCKET and OB_DATAGEN_TOKEN together')
    try:
        from huggingface_hub import HfApi
        api = HfApi(token=token, endpoint='https://huggingface.co')
        preflight(api, bucket)
        uploader = Uploader(api, bucket, Path('Datagen') / test)
        uploader.thread.start()
        return uploader
    except Exception as exc:
        raise SystemExit('Datagen preflight failed (%s). Check dependencies, journal and bucket access.'
                         % type(exc).__name__) from None

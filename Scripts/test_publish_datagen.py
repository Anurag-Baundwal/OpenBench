from datetime import datetime, timezone
from pathlib import Path
import tempfile
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import patch

import publish_datagen as pub
from test_datagen_upload import archive


class Hub:
    def __init__(self):
        self.objects, self.files = {}, {}
        self.commits = 0
        self.now = 1000000
        self.corrupt = False

    def add(self, name, content):
        key = 'incoming/%s/%s' % (pub.data.sha(content), name)
        self.objects[key] = (content, self.now)
        return key

    def bucket_info(self, bucket):
        return Obj(private=True)

    def list_bucket_tree(self, bucket, recursive):
        return self.get_bucket_paths_info(bucket, self.objects)

    def get_bucket_paths_info(self, bucket, paths):
        return [Obj(path=k, type='file', uploaded_at=datetime.fromtimestamp(
            self.objects[k][1], timezone.utc)) for k in paths if k in self.objects]

    def dataset_info(self, repo, **kw):
        return Obj(sha=str(self.commits), siblings=[Obj(rfilename=k) for k in self.files])

    def hf_hub_download(self, filename, **kw):
        return self.files[filename]

    def download_bucket_files(self, bucket, files, **kw):
        for k, p in files:
            Path(p).write_bytes(self.objects[k][0])

    def create_commit(self, operations, **kw):
        self.commits += 1
        for op in operations:
            path = self.root / op.path_in_repo
            path.write_bytes(op.path_or_fileobj if isinstance(op.path_or_fileobj, bytes)
                             else Path(op.path_or_fileobj).read_bytes())
            self.files[op.path_in_repo] = path
        return Obj(oid=str(self.commits))

    def get_paths_info(self, paths, **kw):
        return [Obj(path=k, lfs=Obj(sha256='bad' if self.corrupt else
                    pub.data.sha(self.files[k].read_bytes()))) for k in paths]

    def batch_bucket_files(self, bucket, add=(), delete=()):
        for value, k in add:
            self.objects[k] = (value, self.now)
        for k in delete:
            del self.objects[k]


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.api = Hub()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.api.root = Path(tmp.name)
        self.key = self.api.add('198.1.1.bin.xz', archive())

    def publish(self):
        with patch.object(pub.time, 'time', return_value=self.api.now):
            return pub.publish(self.api)

    def test_duplicate_noop_and_retention(self):
        self.api.add('198.2.2.bin.xz', archive())
        self.api.now += 200000
        self.assertEqual(self.publish(), 0)
        self.api.now += 86399
        self.assertEqual(self.publish(), 0)
        self.assertIn(self.key, self.api.objects)
        self.api.now += 1
        self.assertEqual(self.publish(), 0)
        self.assertEqual(self.api.objects, {})
        self.assertEqual(self.api.commits, 1)
        self.assertEqual(len(self.api.files), 2)

    def test_bad_ack_and_recovery(self):
        self.api.corrupt = True
        with self.assertRaises(ValueError):
            self.publish()
        self.assertEqual(len(self.api.objects), 1)
        self.api.corrupt = False
        self.publish()
        self.assertEqual(self.api.commits, 1)
        self.api.now += 86400
        self.api.corrupt = True
        with self.assertRaises(ValueError):
            self.publish()
        self.assertIn(self.key, self.api.objects)

    def test_conflict_and_damaged(self):
        self.publish()
        self.api.add('198.1.1.bin.xz', archive(3))
        self.api.add('198.3.3.bin.xz', b'corrupt')
        self.assertEqual(self.publish(), 1)
        self.assertEqual(self.api.commits, 1)

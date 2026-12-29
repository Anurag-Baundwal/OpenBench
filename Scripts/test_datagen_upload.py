import lzma
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'Client'))
import datagen_upload as data


def archive(n=0):
    return lzma.compress(struct.pack('<8sQQQ', b'NNUEDAT3', 1, 0x4650434654303031, 0)
                         + bytes([n]) + bytes(195))


class UploadTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / '198'
        self.folder.mkdir()
        self.old = self.folder / '198.1.1.bin.xz'
        self.old.write_bytes(archive())
        self.u = data.Uploader(None, 'test', self.folder)

    def test_disabled_and_incomplete(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(data.start(None))
            with self.assertRaises(SystemExit):
                data.start('token')

    def test_history_wrong_test_and_incomplete(self):
        for f in ('197.2.2.bin.xz', '198.2.2.bin', '198.2.2.bin.xz.tmp'):
            (self.folder / f).write_bytes(b'x')
        self.assertEqual(self.u.scan(), [])

    def test_pause_exit_resume_and_restart(self):
        for i in range(3):
            (self.folder / ('198.2.%d.bin.xz' % i)).write_bytes(archive(i))
        self.assertEqual(len(self.u.scan()), 3)
        with patch.object(Path, 'exists', return_value=True):
            self.assertFalse(self.u.gate())
        name, sig = self.u.scan()[0]
        with patch.object(data, 'stage', side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                self.u.send(name, sig)
        self.assertEqual(len(self.u.scan()), 3)
        with patch.object(data, 'stage'):
            self.u.send(name, sig)
        self.assertTrue(self.u.gate())
        restart = data.Uploader(None, 'test', self.folder)
        self.assertEqual(len(restart.scan()), 2)

    def test_ack_lost(self):
        from unittest.mock import Mock
        api = Mock()
        api.get_bucket_paths_info.return_value = [True]
        info = data.inspect_archive(self.old)
        with patch.object(data, 'fetch', return_value=self.old.read_bytes()):
            data.stage(api, 'bucket', self.old, info)
        api.batch_bucket_files.assert_not_called()
        with patch.object(data, 'fetch', return_value=b'bad'):
            with self.assertRaises(ValueError):
                data.stage(api, 'bucket', self.old, info)

    def test_invalid_record(self):
        self.old.write_bytes(lzma.compress(lzma.decompress(archive())[:-1]))
        with self.assertRaises(ValueError):
            data.inspect_archive(self.old)

    def test_final_rename_and_shutdown(self):
        tmp = self.folder / '198.2.1.bin.xz.tmp'
        tmp.write_bytes(archive(1))
        self.assertEqual(self.u.scan(), [])
        with patch.object(data, 'stage') as stage:
            self.u.thread.start()
            tmp.replace(tmp.with_suffix(''))
            self.u.close(timeout=5)
            stage.assert_called_once()
        self.assertFalse(self.u.thread.is_alive())
        self.assertEqual(self.u.scan(), [])

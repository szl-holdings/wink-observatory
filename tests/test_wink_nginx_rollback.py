from hashlib import sha256
from pathlib import Path
import tempfile
import unittest
import warnings
from zipfile import ZipFile

from scripts.wink_nginx_rollback import restore

class SourceRestoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.files={"README.md":b"reviewed","holo/image.svg":b"<svg/>"}
        self.manifest={"files":{k:{"mode":"100644","sha256":sha256(v).hexdigest(),"bytes":len(v)}
                                for k,v in self.files.items()}}

    def archive(self, members):
        path=self.root/"source.zip"
        with warnings.catch_warnings(), ZipFile(path,"w") as z:
            warnings.simplefilter("ignore", UserWarning)
            for name,raw in members:
                z.writestr(name,raw)
        return path

    def test_valid_archive_restores_nested_content_once(self):
        archive=self.archive(self.files.items())
        dest=self.root/"restore"
        restore(archive,dest,self.manifest)
        self.assertEqual((dest/"source/holo/image.svg").read_bytes(),self.files["holo/image.svg"])
        with self.assertRaises(ValueError):
            restore(archive,dest,self.manifest)

    def test_malformed_archives_leave_no_output(self):
        members=list(self.files.items())
        for changed in (members[:-1], members+[members[0]], members+[("../unexpected",b"x")],
                        [members[0],("holo/image.svg",b"<xvx/>")]):
            with self.subTest(members=changed):
                dest=self.root/"restore"
                with self.assertRaises(ValueError):
                    restore(self.archive(changed),dest,self.manifest)
                self.assertFalse(dest.exists())

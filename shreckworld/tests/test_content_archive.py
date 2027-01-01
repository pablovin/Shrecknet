import io
import json
import unittest
import zipfile

from app.services import content_archive as archive


class TestContentArchive(unittest.TestCase):
    def test_roundtrip(self):
        parts = {"blueprints": {"blueprints": [{"name": "Knight"}]}, "rules": {"rules": [{"name": "Roll"}]}}
        self.assertEqual(archive.read(archive.write(parts)), parts)

    def test_no_world_data(self):
        with self.assertRaises(ValueError):
            archive.write({"world": {"name": "Do not transfer"}})

    def test_extra_member_rejected(self):
        data = io.BytesIO(archive.write({"blueprints": {}}))
        with zipfile.ZipFile(data, "a") as z:
            z.writestr("../world.json", "{}")
        with self.assertRaises(ValueError):
            archive.read(data.getvalue())

    def test_digest_mismatch_rejected(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as z:
            z.writestr("manifest.json", json.dumps({"format": archive.FORMAT, "files": {"rules.json": "bad"}}))
            z.writestr("rules.json", "{}")
        with self.assertRaises(ValueError):
            archive.read(data.getvalue())

    def test_wrong_format(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as z:
            z.writestr("manifest.json", '{"format":"other","files":{}}')
        with self.assertRaises(ValueError):
            archive.read(data.getvalue())

    def test_duplicate_json_keys(self):
        with self.assertRaises(ValueError):
            archive._parse(b'{"a":1,"a":2}')


if __name__ == "__main__":
    unittest.main()

import io
import json
import unittest
import zipfile

from app.services import content_archive as archive


class TestContentArchive(unittest.TestCase):
    def test_roundtrip(self):
        parts = {"blueprints": {"blueprints": [{"name": "Knight"}]}, "rules": {"rules": [{"name": "Roll"}]}}
        self.assertEqual(archive.read(archive.write(parts)), parts)

    def test_binary_assets_roundtrip_and_deduplication(self):
        assets = {}
        h = archive.add_asset(assets, b"example document")
        self.assertEqual(h, archive.add_asset(assets, b"example document"))
        self.assertEqual(len(assets), 1)
        parts = {"books": {"file": {"hash": h, "extension": ".pdf"}}}
        self.assertEqual(archive.read_with_assets(archive.write(parts, assets)), (parts, assets))

    def test_tampered_asset_rejected(self):
        assets = {}
        h = archive.add_asset(assets, b"example document")
        data = archive.write({"books": {}}, assets)
        output = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(data)) as original, zipfile.ZipFile(output, "w") as modified:
            path = json.loads(original.read("manifest.json"))["assets"][h]
            for name in original.namelist():
                modified.writestr(name, b"tampered" if name == path else original.read(name))
        with self.assertRaises(ValueError):
            archive.read_with_assets(output.getvalue())

    def test_modular_records_and_index_paths(self):
        pdf = b"original pdf"
        index = b'[{"id":"chunk","embedding_json":"[1,2]"}]'
        image = b"gallery"
        a = {archive.blob_digest(raw): raw for raw in (pdf,index,image)}
        p, i, g = list(a)
        parts = {
            "blueprints":{"blueprints":[{"name":"Knight"},{"name":"Game"}],"relationships":[{"name":"plays in","source":"Knight","target":"Game"}]},
            "rules":{"rules":[{"name":"Roll"},{"name":"Award"}]},
            "interfaces":[{"document":{"key":"sheet"},"is_default":True}],
            "ledgers":{"objects":[{"ref":"a","gallery":[{"url":"asset:"+g}]}],"events":[{"kind":"scene","id":"s"}],"links":[],"narrative":[],"chronology":[]},
            "books":{"sources":[{"id":"book","title":"Core rules","file":{"hash":p,"extension":".pdf"},
                "documents":[{"id":"doc","pages":[{"id":"p"}],"sections":[{"id":"s"}],"blocks":[{"id":"b"}],
                              "bookmap":{"map_version":4},"index_asset":i}]}],"collections":[]}}
        raw = archive.write(parts,a)
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            names=z.namelist()
            self.assertIn("blueprints/knight.json", names)
            self.assertIn("rules/roll.json",names)
            self.assertIn("interfaces/sheet.json",names)
            self.assertIn("ledgers/entities/a.json",names)
            self.assertIn("ledgers/scenes/s.json",names)
            self.assertIn("books/sources/core-rules/documents/doc/bookmap/map.json",names)
            self.assertIn("books/sources/core-rules/documents/doc/indexes/"+i+".json",names)
            self.assertIn("books/sources/core-rules/original/"+p+".pdf",names)
        self.assertEqual(archive.read_with_assets(raw), (parts,a))

    def test_hand_authored_v3_and_legacy_packages(self):
        def raw(fmt, files, **metadata):
            out=io.BytesIO()
            payload={name:archive.canonical(value) for name,value in files.items()}
            with zipfile.ZipFile(out,"w") as z:
                z.writestr("manifest.json",archive.canonical({"format":fmt,"files":{k:archive.blob_digest(v) for k,v in payload.items()},**metadata}))
                for k,v in payload.items():z.writestr(k,v)
            return out.getvalue()
        authored=raw(archive.FORMAT,{"blueprints/knight.json":{"name":"Knight","properties":[],"relationships":[{"name":"plays in","target":"Game"}]},
            "blueprints/game.json":{"name":"Game","properties":[]},"rules/roll.json":{"name":"Roll","document":{}},
            "interfaces/sheet.json":{"key":"sheet","format":"shreck-interface/1"}}, name="Portable sample", version="0.1.0", ruleset="Example", default_interfaces=["sheet"])
        parts=archive.read(authored)
        self.assertEqual(parts["blueprints"]["relationships"][0]["source"],"Knight")
        self.assertTrue(parts["interfaces"][0]["is_default"])
        for fmt in (archive.LEGACY_FORMAT,archive.BINARY_FORMAT):
            self.assertEqual(archive.read(raw(fmt,{"blueprints.json":{"blueprints":[]}})),{"blueprints":{"blueprints":[]}})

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

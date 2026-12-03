import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
from redact_log_bundle import MASK, redact_bundle


class LogBundle(TestCase):
    def test_redaction_covers_panel_links_repeats_and_preserves_originals_and_image_hash(self):
        with TemporaryDirectory() as temp:
            source, output, again = [Path(temp)/f"{n}.zip" for n in ("input","out","again")]
            token = b"fixture-A9_8"
            secondary = b"url-only-21"
            log = (b"WebUi Token: \x1b[32m"+token+b"\x1b[0m\r\n"
                   b"http://localhost/webui?token="+token+b"&x=1\r\n"
                   b"http://[::]/webui?foo=1&token="+secondary+b"\r\n")
            image = b"binary\x00"+token
            with ZipFile(source,"w") as z:
                z.writestr("logs/napcat.log",log)
                z.writestr("logs/other.log",token+b"\r\n")
                z.writestr("images/photo.png",image)
                z.writestr("打包清单.json",json.dumps({"logs":[{"entry":"logs/napcat.log","redactions":1},
                                                         {"entry":"logs/other.log","redactions":0}]}))
                z.writestr("先看这里.txt","\ufeff识别并遮盖疑似凭据 1 处\r\n".encode())
            source_hash=hashlib.sha256(source.read_bytes()).digest()
            self.assertEqual(redact_bundle(source,output),4)
            self.assertEqual(redact_bundle(output,again),0)
            for path in (output,again):
                with ZipFile(path) as z:
                    cleaned=z.read("logs/napcat.log")
                    self.assertNotIn(token,cleaned)
                    self.assertNotIn(secondary,cleaned)
                    self.assertEqual(cleaned.count(MASK),3)
                    self.assertIn(b"&x=1\r\n",cleaned)
                    self.assertEqual(z.read("logs/other.log"),MASK+b"\r\n")
                    self.assertEqual(z.read("images/photo.png"),image)
                    row=json.loads(z.read("打包清单.json"))["logs"][0]
                    self.assertEqual((row["redactions"],row["exported_bytes"],row["sha256"]),
                                     (4,len(cleaned),hashlib.sha256(cleaned).hexdigest()))
                    self.assertEqual(z.read("先看这里.txt"),"\ufeff识别并遮盖疑似凭据 5 处\r\n".encode())
            with self.assertRaises(ValueError):
                redact_bundle(source,source)
            self.assertEqual(source_hash,hashlib.sha256(source.read_bytes()).digest())

    def test_bad_manifest_preserves_existing_destination(self):
        with TemporaryDirectory() as temp:
            source, destination=Path(temp)/"bad.zip",Path(temp)/"old.zip"
            destination.write_bytes(b"original")
            with ZipFile(source,"w") as z:
                z.writestr("打包清单.json",json.dumps({"logs":[{"entry":"missing.log"}]}))
            with self.assertRaises(ValueError):
                redact_bundle(source,destination)
            self.assertEqual(destination.read_bytes(),b"original")


if __name__ == "__main__":
    main(argv=[__file__])

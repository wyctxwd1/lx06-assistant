"""Exercise the actual rpcd handler against an isolated home, with no network."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "openwrt/usr/libexec/rpcd/luci.lx06"


class Keys(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.home = self.root / "keys"
        self.home.mkdir(mode=0o700)
        self.key = self.home / "deepseek.key"
        self.old = "sk-" + secrets.token_hex(16)
        self.new = "sk-" + secrets.token_hex(16)
        self.key.write_text(self.old)
        self.key.chmod(0o600)
        self.rpc = self.root / "rpc"
        source = SOURCE.read_text()
        self.assertEqual(source.count("keydir=/etc/lx06/.config/lx06-home"), 1)
        self.rpc.write_text(source.replace("keydir=/etc/lx06/.config/lx06-home", 'keydir="$PWD/keys"')
                            .replace("8>/var/lock/lx06-panel.lock", "8>panel.lock"))
        def stub(name, body):
            dest = self.root / name
            dest.write_text("#!/bin/sh\n" + body)
            dest.chmod(0o700)
        stub("flock", "exit 0")
        stub("jsonfilter", """test "$1" = -e && test "$2" = '@.key' || exit 1
python3 -c 'import sys,json;print(json.load(sys.stdin)["key"])'
""")
        stub("curl", """case "$*" in *Bearer*|*sk-*) exit 1;; esac
test "$*" = '-q --silent --proto =https --max-time 5 --connect-timeout 3 --header @- -o /dev/null -w %{http_code} https://api.deepseek.com/models' || exit 1
grep -q '^Authorization: Bearer sk-' || exit 1
test "$RESULT" != timeout || exit 28
echo "$RESULT"
""")

    def invoke(self, name, payload=None, code="200"):
        result = subprocess.run(["/bin/sh", self.rpc, "call", name], cwd=self.root,
                                input=json.dumps(payload or {}) + "\n", capture_output=True,
                                text=True, check=True, timeout=5,
                                env={"PATH":str(self.root)+":"+os.environ["PATH"], "RESULT":code})
        for secret in [self.old, self.new]:
            self.assertNotIn(secret, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_check_and_replace(self):
        self.assertEqual(self.invoke("check_key"), {"ok":True})
        self.assertEqual(self.key.read_text(), self.old)
        self.assertEqual(self.invoke("replace_key", {"key":self.new}), {"ok":True})
        self.assertEqual(self.key.read_text(), self.new)
        self.assertEqual(self.key.stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(self.home.iterdir()), [self.key])

    def test_validation_errors(self):
        for code in ("401","403","429","500","302","timeout"):
            self.assertFalse(self.invoke("replace_key", {"key":self.new}, code)["ok"])
            self.assertEqual(self.key.read_text(), self.old)
        for value in ("", "x", self.new + "\nInjected: header", self.new + "; command"):
            self.assertFalse(self.invoke("replace_key", {"key":value})["ok"])
            self.assertEqual(self.key.read_text(), self.old)

    def test_no_follow(self):
        self.key.unlink()
        self.key.symlink_to(self.root / "sentinel")
        self.assertFalse(self.invoke("replace_key", {"key":self.new})["ok"])
        self.assertFalse((self.root / "sentinel").exists())


if __name__ == "__main__":
    unittest.main()

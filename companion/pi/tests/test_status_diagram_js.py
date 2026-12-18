"""The Status page's device diagram: a drawing slip must not read as the Pi being off."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import wavelens_admin as admin  # noqa: E402

NODE = shutil.which("node")

HARNESS = r"""
const els = {};
function mk(id){ return els[id] || (els[id] = {id, textContent:'', innerHTML:'', clientWidth:900,
  appendChild(){}, setAttribute(){}, replaceChildren(){}, firstChild:null, removeChild(){}}); }
global.window = {addEventListener(){}};
global.document = {getElementById: mk, createElementNS(){ return mk('x'+Math.random()); }};
global.setInterval = () => 0;
global.console = {error(){}, log(){}};
const mode = process.argv[2];
global.fetch = () => mode === 'down'
  ? Promise.reject(new Error('offline'))
  : Promise.resolve({ok:true, json: () => Promise.resolve(JSON.parse(process.argv[3]))});
eval(require('fs').readFileSync(process.argv[4], 'utf8'));
setTimeout(() => process.stdout.write(els['dg-at'] ? els['dg-at'].textContent : ''), 50);
"""


@unittest.skipUnless(NODE, "node is not installed")
class DiagramPoll(unittest.TestCase):
    def run_js(self, mode, data):
        body = admin.DIAGRAM_JS.split("<script>", 1)[1].rsplit("</script>", 1)[0]
        with tempfile.TemporaryDirectory() as d:
            js, h = os.path.join(d, "diagram.js"), os.path.join(d, "harness.js")
            open(js, "w").write(body)
            open(h, "w").write(HARNESS)
            out = subprocess.run([NODE, h, mode, json.dumps(data), js], capture_output=True, text=True, timeout=20)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout

    def test_a_pi_that_does_not_answer_says_so(self):
        self.assertIn("is the Pi still on", self.run_js("down", {}))

    def test_a_drawing_slip_is_not_reported_as_the_pi_being_off(self):
        said = self.run_js("up", {"at": 1, "usb": [], "sys": None})
        self.assertNotIn("is the Pi still on", said)
        self.assertIn("could not be drawn", said)


if __name__ == "__main__":
    unittest.main()

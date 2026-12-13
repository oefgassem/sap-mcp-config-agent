import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from sapagent.bridge import FileBridge  # noqa: E402
from sapagent.mock.agent import MockAgent  # noqa: E402
from sapagent.mock.sap import MockSap  # noqa: E402
from sapagent.packages import ApprovalStore, Package  # noqa: E402
from sapagent.policy import Policy  # noqa: E402
from sapagent.service import SapAgentService  # noqa: E402
from sapagent.signing import generate_key  # noqa: E402

CONFIG = """
[server]
bridge_dir = "bridge"
state_dir = "state"
key_file = "state/bridge.key"
packages_dir = "packages"
playbooks_dir = "playbooks"
max_mode = "{mode}"
command_timeout_s = {timeout}
result_grace_s = 0.5
read_retries = 1
max_retries_per_step = 3

[[systems]]
sid = "S4D"
client = "100"

[safety]
production_sids = ["PRD"]
"""


class Env(unittest.TestCase):
    mode = "change"
    timeout = 3

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sapagent-test-"))
        (self.tmp / "packages").mkdir()
        shutil.copytree(ROOT / "playbooks", self.tmp / "playbooks")
        shutil.copy(ROOT / "packages/examples/payment-terms-z030.toml", self.tmp / "packages/z030.toml")
        cfg = self.tmp / "policy.toml"
        cfg.write_text(CONFIG.format(mode=self.mode, timeout=self.timeout))
        self.policy = Policy.load(cfg)
        self.key = generate_key(self.policy.key_file)
        self.sap = MockSap()
        self.sap.add_production()
        self.agent = MockAgent(self.policy.bridge_dir, self.key, self.sap, self.tmp / "agent").start()
        self.bridge = FileBridge(self.policy.bridge_dir, self.key, poll_interval=0.01)
        self.svc = SapAgentService(self.policy, self.bridge)

    def tearDown(self):
        self.agent.stop()
        self.svc.journal.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # helpers ---------------------------------------------------------
    @property
    def ses(self):
        return self.sap.session(0, 0)

    def select(self):
        r = self.svc.call("select_session", connection=0, session=0, expected_sid="S4D", expected_client="100")
        self.assertEqual(r["status"], "ok", r)

    def approve(self, path=None):
        pkg = Package.load(path or self.tmp / "packages/z030.toml")
        ApprovalStore(self.policy.state_dir).approve(pkg, "test")  # stands in for the human CLI step
        return pkg

    def begin(self):
        self.select()
        self.approve()
        r = self.svc.call("begin_run", package_id="PT-Z030")
        self.assertEqual(r["status"], "ok", r)
        return r["run_id"]

    def detail_screen(self):
        self.assertEqual(self.svc.call("start_transaction", tcode="OBB8")["status"], "ok")
        self.assertEqual(self.svc.call("press", id="wnd[0]/tbar[1]/btn[5]")["status"], "ok")

    def ok(self, result):
        self.assertEqual(result["status"], "ok", result)
        return result

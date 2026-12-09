"""Per-stage module structure: every stage resolves and exposes ``run``."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import stages


class StageModuleTests(unittest.TestCase):
    def test_every_stage_has_a_run_callable(self):
        for stage_id in range(1, 19):
            module = stages.module_for(stage_id)
            self.assertTrue(callable(getattr(module, "run", None)),
                            "stage %s has no run()" % stage_id)

    def test_unknown_stage_is_rejected(self):
        for stage_id in (0, 19, 99):
            with self.assertRaises(RuntimeError):
                stages.module_for(stage_id)


if __name__ == "__main__":
    unittest.main()
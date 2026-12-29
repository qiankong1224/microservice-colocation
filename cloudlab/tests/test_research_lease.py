import datetime as dt
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'agent-executor'))
import e2_collect
import e4_collect
import research_final_state


class LeaseSafetyTests(unittest.TestCase):
    def test_expired_collectors_stop_before_reading_remote_or_local_run(self):
        config={'EXPIRES_AT':(dt.datetime.now(dt.timezone.utc)-dt.timedelta(hours=1)).isoformat()}
        for module in (e2_collect,e4_collect):
            with patch.object(module.m,'remote') as remote:
                with self.assertRaisesRegex(ValueError,'expired'):module.collect(config,Path('/must-not-read'))
                remote.assert_not_called()

    def test_final_snapshot_does_not_contact_reassigned_nodes(self):
        config={'EXPIRES_AT':'2020-01-01T00:00:00+00:00'}
        with patch.object(research_final_state.m.cl,'config',return_value=config),patch.object(research_final_state.m,'remote') as remote:
            with self.assertRaisesRegex(ValueError,'expired'):research_final_state.snapshot(Path('unused'),Path('unused'))
            remote.assert_not_called()


if __name__=='__main__':unittest.main()

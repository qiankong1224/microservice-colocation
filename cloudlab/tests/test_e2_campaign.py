import datetime as dt
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'agent-executor'))
import e2_campaign


class E2CampaignTests(unittest.TestCase):
    def test_reused_artifact_still_installs_new_frozen_sources_first(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);wheels=root/'wheels';wheels.mkdir()
            for i in range(9):(wheels/(str(i)+'.whl')).write_bytes(bytes([i]))
            old=root/'old.json';old.write_text(json.dumps({'remote':'/owned/prior',
                'dependency_bundle_sha256':'f'*64,'wheels':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in wheels.iterdir()}}))
            calls=[]
            with patch.object(e2_campaign.m,'remote',side_effect=lambda *a,**kw:calls.append((a,kw)) or b''):
                result=e2_campaign.prepare({'EXPIRES_AT':(dt.datetime.now(dt.timezone.utc)+dt.timedelta(days=1)).isoformat()},root/'new',wheels,old)
            self.assertEqual(len(calls),2)
            self.assertIn('exist_ok=False',calls[0][0][2]);self.assertIn('extractall',calls[0][0][2])
            self.assertIn('os.link',calls[1][0][2]);self.assertIn('hashlib.sha256',calls[1][0][2])
            self.assertEqual(set(result['source_sha256']),set(e2_campaign.FILES))


if __name__=='__main__':unittest.main()

import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.request

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'research'))
import bird_oci as b


class PayloadIntegrityTests(unittest.TestCase):
    def test_cached_blob_corruption_fails_before_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp);expected=b'original';digest=hashlib.sha256(expected).hexdigest()
            (path/(digest+'.layer')).write_bytes(b'changed!')
            registry=b.Registry('sqlite')
            with patch.object(registry,'open') as network:
                with self.assertRaisesRegex(ValueError,'corrupt'):registry.blob({'digest':'sha256:'+digest,'size':len(expected)},path)
                network.assert_not_called()

    def test_anonymous_pull_bearer_not_forwarded_to_download_host(self):
        request=urllib.request.Request('https://registry-1.docker.io/blob',headers={'Authorization':'Bearer synthetic-nonsecret-token'})
        redirected=b.SafeRedirect().redirect_request(request,None,307,'temporary',{},'https://cdn.example/blob')
        self.assertIsNone(redirected.get_header('Authorization'))
        same=b.SafeRedirect().redirect_request(request,None,307,'temporary',{},'https://registry-1.docker.io/other')
        self.assertEqual(same.get_header('Authorization'),'Bearer synthetic-nonsecret-token')


if __name__=='__main__':unittest.main()

"""Native integration must preserve the legacy service's separate access gate."""
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import AgentState, FrameHub, MockBackend, _mobile_document, make_handler


class LegacyCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        web = root / 'web'
        web.mkdir()
        (web / 'index.html').write_text('<title>Synthetic current phone</title>', encoding='utf-8')
        (web / 'legacy.html').write_text('<title>Synthetic preserved phone</title>', encoding='utf-8')
        (web / 'mobile.css').write_text('body{color:#111}', encoding='utf-8')
        backend = MockBackend()
        self.hub = FrameHub(backend, fps=1)
        self.state = AgentState(backend, root / 'data', hub=self.hub,
                                access_key='synthetic-access-key')
        self.patch = patch('agent.HERE', root)
        self.patch.start()
        _mobile_document.cache_clear()
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(self.state))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.state.close()
        self.patch.stop()
        _mobile_document.cache_clear()
        self.temp.cleanup()

    def request(self, path, *, access=False):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        connection.request('GET', path, headers={'X-Access-Key': 'synthetic-access-key'} if access else {})
        response = connection.getresponse()
        result = response.status, response.getheader('Content-Type'), response.read()
        connection.close()
        return result

    def test_legacy_and_shared_css_remain_behind_existing_access_gate(self):
        for path in ('/', '/legacy', '/legacy.html', '/mobile.css'):
            self.assertEqual(self.request(path)[0], 401)
        self.assertIn(b'Synthetic current phone', self.request('/', access=True)[2])
        for path in ('/legacy', '/legacy.html'):
            status, mime, body = self.request(path, access=True)
            self.assertEqual(status, 200)
            self.assertIn('text/html', mime)
            self.assertIn(b'Synthetic preserved phone', body)
        status, mime, body = self.request('/mobile.css', access=True)
        self.assertEqual(status, 200)
        self.assertIn('text/css', mime)
        self.assertEqual(body, b'body{color:#111}')

    def test_legacy_health_reports_uia_without_independent_thread_claim(self):
        self.assertEqual(self.request('/api/health')[0], 401)
        status, _, body = self.request('/api/health', access=True)
        self.assertEqual(status, 200)
        health = json.loads(body)
        self.assertEqual(health['backend'], 'uia')
        self.assertFalse(health['independentThreads'])


if __name__ == '__main__':
    unittest.main()

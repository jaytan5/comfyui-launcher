import io
import ipaddress
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

from PIL import Image, PngImagePlugin

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from output_gallery import Gallery, GalleryHandler, GalleryServer


class GalleryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        self.root = self.folder / 'output'
        (self.root / 'nested').mkdir(parents=True)
        metadata = PngImagePlugin.PngInfo()
        metadata.add_text('workflow', '{"test":"original workflow"}')
        Image.new('RGB', (900, 600), '#8bc663').save(self.root / 'older.png', pnginfo=metadata)
        Image.new('RGB', (300, 500), '#4f8ec9').save(self.root / 'nested' / 'newer.png')
        os.utime(self.root / 'older.png', (100, 100))
        os.utime(self.root / 'nested' / 'newer.png', (200, 200))
        self.gallery = Gallery(self.root, self.folder / 'data', port=0)
        self.gallery.network = ipaddress.ip_network('127.0.0.0/8')
        self.servers = [GalleryServer(('127.0.0.1', 0), self.gallery, admin=True),
                        GalleryServer(('127.0.0.1', 0), self.gallery, admin=False)]
        self.threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in self.servers]
        for thread in self.threads:
            thread.start()
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def tearDown(self):
        for server in self.servers:
            server.shutdown()
            server.server_close()
        for thread in self.threads:
            thread.join(timeout=3)
        self.gallery.close()
        self.temp.cleanup()

    def request(self, path, body=None, remote=True, headers=None):
        server = self.servers[1 if remote else 0]
        url = f'http://127.0.0.1:{server.server_port}'
        request_headers = {'Origin': url, **(headers or {})}
        data = None
        if body is not None:
            request_headers['Content-Type'] = 'application/json'
            data = json.dumps(body).encode('utf-8')
        return self.opener.open(urllib.request.Request(url + path, data=data, headers=request_headers), timeout=5)

    def assert_status(self, status, *args, **kwargs):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request(*args, **kwargs)
        self.assertEqual(caught.exception.code, status)

    def test_images_open_without_code_but_remote_control_is_blocked(self):
        with self.request('/api/images') as response:
            self.assertEqual(json.load(response)['total'], 2)
            self.assertIsNone(response.headers.get('Set-Cookie'))
        for path in ('/manage', '/api/manage'):
            self.assert_status(403, path)
        for path in ('/api/terminal/input', '/api/start', '/api/stop', '/api/delete', '/api/session'):
            self.assert_status(404, path, {})
        self.assert_status(403, '/api/manage/settings', {'enabled': True},
                           headers={'X-Gallery-Token': self.gallery.admin_token})

    def test_listing_search_folder_and_pagination(self):
        with self.request('/api/images?limit=1') as response:
            page = json.load(response)
        self.assertEqual(page['total'], 2)
        self.assertEqual(page['items'][0]['name'], 'newer.png')
        self.assertTrue(page['has_more'])
        self.assertEqual(page['folders'], ['nested'])
        with self.request('/api/images?limit=1&offset=1') as response:
            self.assertEqual(json.load(response)['items'][0]['name'], 'older.png')
        with self.request('/api/images?folder=nested&q=NEWER') as response:
            self.assertEqual(json.load(response)['total'], 1)
        self.assert_status(404, '/api/images?offset=bad')

    def test_inline_and_download_stream_original_bytes_without_image_cache(self):
        with self.request('/api/images?q=older') as response:
            identifier = json.load(response)['items'][0]['id']
        expected = (self.root / 'older.png').read_bytes()
        for prefix in ('/file/', '/download/'):
            with self.request(prefix + identifier) as response:
                self.assertEqual(response.headers['Content-Type'], 'image/png')
                data = response.read()
                self.assertEqual(data, expected)
                if prefix == '/download/':
                    self.assertIn('attachment', response.headers['Content-Disposition'])
                else:
                    self.assertIsNone(response.headers.get('Content-Disposition'))
            with Image.open(io.BytesIO(data)) as image:
                self.assertIn('workflow', image.info)
        self.assertFalse((self.gallery.data / 'gallery-thumbnails').exists())
        self.assertEqual([p.name for p in self.gallery.data.iterdir()], ['gallery-settings.json'])

    def test_host_origin_and_local_management_token_are_checked(self):
        self.assert_status(403, '/api/manage/settings', {}, remote=False,
                           headers={'Origin': 'https://example.invalid'})
        self.assert_status(403, '/api/manage', remote=False, headers={'Host': 'example.invalid'})
        self.assert_status(403, '/api/manage/settings', {}, remote=False)
        with self.request('/api/manage/settings', {'enabled': False}, remote=False,
                          headers={'X-Gallery-Token': self.gallery.admin_token}) as response:
            self.assertFalse(json.load(response)['enabled'])

    def test_legacy_settings_are_migrated_without_access_secrets(self):
        self.gallery.settings_path.write_text(json.dumps({'enabled': False, 'host': '192.168.1.10',
                                                          'code': '12345678', 'session': 'old-secret'}), encoding='utf-8')
        migrated = Gallery(self.root, self.gallery.data)
        try:
            self.assertEqual(json.loads(migrated.settings_path.read_text(encoding='utf-8')),
                             {'enabled': False, 'host': '192.168.1.10'})
            status = migrated.admin()
            self.assertFalse(status['access_code_required'])
            self.assertFalse(status['image_cache'])
            self.assertEqual(status['refresh_seconds'], 3)
        finally:
            migrated.close()

    def test_share_toggle_controls_listener_and_shutdown_preserves_preference(self):
        interfaces = [{'address': '127.0.0.1', 'name': 'test', 'network': '127.0.0.0/8'}]
        with patch('output_gallery.networks', return_value=interfaces):
            self.gallery.set_enabled(True, '127.0.0.1')
            listener = self.gallery.lan_server
            self.assertIsNotNone(listener)
            self.gallery.set_enabled(True, '127.0.0.1')
            self.assertIs(self.gallery.lan_server, listener)
            self.gallery.close()
            self.assertIsNone(self.gallery.lan_server)
            self.assertTrue(json.loads(self.gallery.settings_path.read_text())['enabled'])
            self.gallery.set_enabled(False)
            self.assertFalse(json.loads(self.gallery.settings_path.read_text())['enabled'])

    @unittest.skipUnless(os.name == 'nt', 'Windows directory notifications')
    def test_native_watcher_updates_nested_creation_modification_and_deletion(self):
        self.assertTrue(self.gallery.start_watching())
        self.gallery.scan()
        with patch('output_gallery.os.scandir', side_effect=AssertionError('idle scan should reuse metadata')):
            self.gallery.scan()
        new_file = self.root / 'nested' / 'phone.png'
        def change_and_wait(action):
            before = self.gallery.generation
            action()
            deadline = time.monotonic() + 2
            while self.gallery.generation == before and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertGreater(self.gallery.generation, before)
            self.gallery.scan()
        change_and_wait(lambda: new_file.write_bytes((self.root / 'older.png').read_bytes()))
        item = next(item for item in self.gallery.entries if item['name'] == 'phone.png')
        change_and_wait(lambda: new_file.write_bytes(new_file.read_bytes() + b'new'))
        self.assertNotEqual(next(i for i in self.gallery.entries if i['id'] == item['id'])['version'], item['version'])
        change_and_wait(new_file.unlink)
        self.assertNotIn(item['id'], self.gallery.lookup)
        self.gallery.close()
        self.assertFalse(self.gallery.watch_thread.is_alive())

    def test_fallback_scan_reuses_metadata_then_refreshes(self):
        self.gallery.scan()
        (self.root / 'added.png').write_bytes((self.root / 'older.png').read_bytes())
        self.gallery.scan()
        self.assertEqual(len(self.gallery.entries), 2)
        with patch('output_gallery.time.monotonic', return_value=self.gallery.scanned + 4):
            self.gallery.scan()
        self.assertEqual(len(self.gallery.entries), 3)

    def test_paths_cannot_escape_output_even_after_the_index_was_created(self):
        self.gallery.scan(force=True)
        older = next(item for item in self.gallery.entries if item['name'] == 'older.png')
        for identifier in ('../outside.png', '%2e%2e%2foutside', 'C:\\Windows\\file.png'):
            with self.assertRaises(ValueError):
                self.gallery.image_path(identifier)
        outside = self.folder / 'outside.png'
        Image.new('RGB', (10, 10), 'red').save(outside)
        (self.root / 'older.png').unlink()
        try:
            (self.root / 'older.png').symlink_to(outside)
        except OSError:
            self.skipTest('Creating a symlink requires Windows permission')
        with self.assertRaises(ValueError):
            self.gallery.image_path(older['id'])
        self.gallery.scan(force=True)
        self.assertNotIn(older['id'], self.gallery.lookup)

    def test_lan_listener_rejects_clients_outside_selected_subnet(self):
        handler = object.__new__(GalleryHandler)
        handler.server = SimpleNamespace(gallery=self.gallery, admin_listener=False, server_address=('192.168.1.10', 8191))
        self.gallery.network = ipaddress.ip_network('192.168.1.0/24')
        handler.headers = {'Host': '192.168.1.10:8191'}
        handler.client_address = ('192.168.1.20', 1234)
        self.assertTrue(handler.valid_host())
        handler.client_address = ('10.8.1.20', 1234)
        self.assertFalse(handler.valid_host())

    def test_webp_and_static_assets_use_explicit_mime_and_utf8(self):
        Image.new('RGB', (40, 40), '#bffd65').save(self.root / 'sample.webp', format='WEBP')
        self.gallery.scan(force=True)
        with self.request('/api/images?q=sample.webp') as response:
            item = json.load(response)['items'][0]
        with self.request('/file/' + item['id']) as response:
            self.assertEqual(response.headers['Content-Type'], 'image/webp')
        with self.request('/gallery.js') as response:
            self.assertEqual(response.headers['Content-Type'], 'text/javascript; charset=utf-8')
        with self.request('/') as response:
            self.assertEqual(response.headers['Content-Type'], 'text/html; charset=utf-8')

    def test_custom_launcher_port_and_hot_root_switch(self):
        self.gallery.launcher_port = 8199
        with self.request('/', remote=False) as response:
            self.assertIn('frame-ancestors http://127.0.0.1:8199 http://localhost:8199', response.headers['Content-Security-Policy'])
        alt_root = self.folder / 'alt_output'
        alt_root.mkdir()
        Image.new('RGB', (32, 32), '#336699').save(alt_root / 'switched.png')
        self.gallery.set_root(alt_root)
        with self.request('/api/images') as response:
            listing = json.load(response)
        self.assertEqual(listing['total'], 1)
        self.assertEqual(listing['items'][0]['name'], 'switched.png')


if __name__ == '__main__':
    unittest.main()

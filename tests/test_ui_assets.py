"""Verify Vite manifest hot-reloading, CSP nonces, asset caching, and per-route rollback."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from app import create_app

PASSWORD = 'workspace-ui-test-123'


class UiAssetsIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.manifest_path = Path(self.tempdir.name) / 'manifest.json'
        self.app = create_app(enable_recharge=True)
        self.app.config['UI_MANIFEST_PATH'] = str(self.manifest_path)
        self.client = self.app.test_client()

    def authenticate(self):
        csrf = self.client.get('/api/csrf').json['csrf_token']
        response = self.client.post(
            '/api/access/password',
            json={'password': PASSWORD, 'confirmation': PASSWORD},
            headers={'X-CSRF-Token': csrf},
        )
        self.assertEqual(response.status_code, 200)

    def write_manifest(self, *, home_hash='home-v1', tasks_hash='tasks-v1', sandbox_hash='sandbox-v1'):
        payload = {
            '_vendor-react.js': {
                'file': 'assets/vendor-react-abc.js',
                'name': 'vendor-react',
            },
            '_workspace-shell.js': {
                'file': 'assets/workspace-shell-def.js',
                'name': 'workspace-shell',
                'imports': ['_vendor-react.js'],
                'css': ['assets/workspace-shell-def.css'],
            },
            'src/entries/p0-sandbox.tsx': {
                'file': f'assets/p0-sandbox-{sandbox_hash}.js',
                'isEntry': True,
                'imports': ['_vendor-react.js'],
                'css': [f'assets/p0-sandbox-{sandbox_hash}.css'],
            },
            'src/entries/home.tsx': {
                'file': f'assets/home-{home_hash}.js',
                'isEntry': True,
                'imports': ['_workspace-shell.js'],
                'css': [f'assets/home-{home_hash}.css'],
            },
            'src/entries/lingxi-tasks.tsx': {
                'file': f'assets/lingxi-tasks-{tasks_hash}.js',
                'isEntry': True,
                'imports': ['_workspace-shell.js'],
            },
        }
        self.manifest_path.write_text(json.dumps(payload), encoding='utf-8')

    def test_missing_manifest_returns_503_with_build_hint(self):
        self.authenticate()
        with patch.dict(os.environ, {'LINGXI_UI_SANDBOX': '1'}):
            for path in ('/', '/lingxi/tasks', '/_ui/p0-sandbox'):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 503, path)
                self.assertEqual(response.headers['Cache-Control'], 'no-store')
                body = response.get_data(as_text=True)
                self.assertIn('npm --prefix web run build', body)
                self.assertIn('LINGXI_UI_LEGACY_ROUTES', body)
        self.assertEqual(self.client.get('/_ui/p0-sandbox').status_code, 404)

    def test_manifest_resolves_recursive_assets_hot_reloads_and_emits_unique_csp_nonce(self):
        self.write_manifest(home_hash='aaa111')
        # Anonymous requests to new UI routes remain protected by AccessGate
        with patch.dict(os.environ, {'LINGXI_UI_SANDBOX': '1'}):
            for path in ('/', '/lingxi/tasks', '/_ui/p0-sandbox'):
                anon = self.client.get(path)
                self.assertEqual(anon.status_code, 303, path)
                self.assertEqual(anon.headers['Cache-Control'], 'no-store')

        self.authenticate()
        first = self.client.get('/')
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.headers['Cache-Control'], 'no-store')
        html1 = first.get_data(as_text=True)
        self.assertIn('/static/ui/assets/home-aaa111.js', html1)
        self.assertIn('/static/ui/assets/workspace-shell-def.js', html1)
        self.assertIn('/static/ui/assets/vendor-react-abc.js', html1)
        self.assertIn('/static/ui/assets/workspace-shell-def.css', html1)
        self.assertIn('/static/ui/assets/home-aaa111.css', html1)

        meta_match1 = re.search(r'<meta name="workspace-csp-nonce" content="([^"]+)"', html1)
        self.assertIsNotNone(meta_match1)
        nonce1 = meta_match1.group(1)
        csp1 = first.headers['Content-Security-Policy']
        self.assertIn("script-src 'self';", csp1)
        self.assertIn(f"style-src 'self' 'nonce-{nonce1}'", csp1)
        self.assertNotIn("'unsafe-inline'", csp1)

        # Hot-reload without restarting Flask when manifest updates
        self.write_manifest(home_hash='bbb222')
        os.utime(self.manifest_path, (self.manifest_path.stat().st_atime + 5, self.manifest_path.stat().st_mtime + 5))
        second = self.client.get('/')
        self.assertEqual(second.status_code, 200)
        html2 = second.get_data(as_text=True)
        self.assertIn('/static/ui/assets/home-bbb222.js', html2)
        nonce2 = re.search(r'<meta name="workspace-csp-nonce" content="([^"]+)"', html2).group(1)
        self.assertNotEqual(nonce1, nonce2)

    def test_per_route_rollback_switches_back_to_legacy_template_with_strict_csp(self):
        self.write_manifest()
        self.authenticate()
        with patch.dict(os.environ, {'LINGXI_UI_LEGACY_ROUTES': 'home'}):
            home = self.client.get('/')
            tasks = self.client.get('/lingxi/tasks')
        self.assertEqual(home.status_code, 200)
        self.assertIn('/static/workspace.js', home.get_data(as_text=True))
        self.assertIn("style-src 'self';", home.headers['Content-Security-Policy'])
        self.assertEqual(tasks.status_code, 200)
        self.assertIn('/static/ui/assets/lingxi-tasks-tasks-v1.js', tasks.get_data(as_text=True))

        with patch.dict(os.environ, {'LINGXI_UI_LEGACY_ROUTES': '*'}):
            tasks_legacy = self.client.get('/lingxi/tasks')
        self.assertEqual(tasks_legacy.status_code, 200)
        self.assertIn('/static/lingxi-tasks.js', tasks_legacy.get_data(as_text=True))

    def test_hashed_ui_assets_get_private_immutable_cache_and_vite_metadata_is_blocked(self):
        # Exercise real static/ui directory if built or synthetic asset under static/ui/assets
        real_assets_dir = Path(__file__).resolve().parent.parent / 'static' / 'ui' / 'assets'
        created = False
        probe_file = real_assets_dir / '_cache_probe_test.js'
        if not probe_file.exists():
            real_assets_dir.mkdir(parents=True, exist_ok=True)
            probe_file.write_text('export const ok = true;\n', encoding='utf-8')
            created = True
        try:
            # Anonymous must be blocked with 303 + no-store
            anon = self.client.get('/static/ui/assets/_cache_probe_test.js')
            self.assertEqual(anon.status_code, 303)
            self.assertEqual(anon.headers['Cache-Control'], 'no-store')

            self.authenticate()
            with self.client.get('/static/ui/assets/_cache_probe_test.js') as asset:
                self.assertEqual(asset.status_code, 200)
                self.assertEqual(asset.headers['Cache-Control'], 'private, max-age=31536000, immutable')

            # Internal Vite manifest directory must never be exposed publicly
            internal = self.client.get('/static/ui/.vite/manifest.json')
            self.assertEqual(internal.status_code, 404)
            self.assertEqual(internal.headers['Cache-Control'], 'no-store')
        finally:
            if created and probe_file.exists():
                probe_file.unlink()

    def test_access_page_exposes_only_isolated_manifest_closure_anonymously(self):
        real_manifest = Path(__file__).resolve().parent.parent / 'static' / 'ui' / '.vite' / 'manifest.json'
        if not real_manifest.is_file():
            self.skipTest('Requires built static/ui manifest')
        self.app.config['UI_MANIFEST_PATH'] = str(real_manifest)
        from workspace.ui_assets import access_public_assets

        closure = access_public_assets(real_manifest)
        self.assertTrue(closure)
        self.assertFalse(any('workspace-shell' in url for url in closure), closure)
        self.assertFalse(any('AccountRail' in url or 'ExecutionDrawer' in url for url in closure), closure)

        # Anonymous GET /access renders React MPA without leaking features or LAN network info
        page = self.client.get('/access')
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.headers['Cache-Control'], 'no-store')
        html = page.get_data(as_text=True)
        self.assertIn('id="workspace-root"', html)
        self.assertIn('/static/ui/assets/access-', html)
        self.assertNotIn('workspace-shell', html)
        self.assertNotIn('name="workspace-features"', html)
        self.assertNotIn('name="workspace-network"', html)
        nonce_match = re.search(r'<meta name="workspace-csp-nonce" content="([^"]+)"', html)
        self.assertIsNotNone(nonce_match)
        self.assertIn(f"style-src 'self' 'nonce-{nonce_match.group(1)}'", page.headers['Content-Security-Policy'])

        # Every asset in /access closure is anonymously fetchable with immutable cache
        for asset_url in closure:
            with self.client.get(asset_url) as resp:
                self.assertEqual(resp.status_code, 200, asset_url)
                self.assertEqual(resp.headers['Cache-Control'], 'private, max-age=31536000, immutable', asset_url)

        # Authenticated-only chunks (workspace-shell and business entries) remain blocked anonymously
        manifest = json.loads(real_manifest.read_text('utf-8'))
        shell_key = next(k for k in manifest if 'workspace-shell' in k and k.endswith('.js'))
        blocked_urls = [
            '/static/ui/' + manifest[shell_key]['file'],
            '/static/ui/' + manifest['src/entries/home.tsx']['file'],
            '/static/ui/' + manifest['src/entries/coupons.tsx']['file'],
            '/static/ui/' + manifest['src/entries/star-day.tsx']['file'],
        ]
        for url in blocked_urls:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 303, url)
            self.assertEqual(resp.headers['Cache-Control'], 'no-store', url)

    def test_account_bridge_loader_and_activity_package_csp_nonce_with_rollback(self):
        real_manifest = Path(__file__).resolve().parent.parent / 'static' / 'ui' / '.vite' / 'manifest.json'
        if not real_manifest.is_file():
            self.skipTest('Requires built static/ui manifest')
        self.app.config['UI_MANIFEST_PATH'] = str(real_manifest)
        self.authenticate()

        bridge_js = self.client.get('/static/account-window.js')
        self.assertEqual(bridge_js.status_code, 200)
        body = bridge_js.get_data(as_text=True)
        self.assertIn('account-bridge-', body)
        self.assertIn('requestSharedRelogin', body)

        # Activity package gets per-request nonce so React AccountBridgeModal injects CSS cleanly
        activity = self.client.get('/daily-gold')
        self.assertEqual(activity.status_code, 200)
        act_html = activity.get_data(as_text=True)
        act_nonce = re.search(r'<meta name="workspace-csp-nonce" content="([^"]+)"', act_html)
        self.assertIsNotNone(act_nonce)
        self.assertIn(f"style-src 'self' 'nonce-{act_nonce.group(1)}'", activity.headers['Content-Security-Policy'])

        # Rollback restores legacy /static/account-window.js and strict style-src 'self' on activity packages
        with patch.dict(os.environ, {'LINGXI_UI_LEGACY_ROUTES': 'account-bridge'}):
            with self.client.get('/static/account-window.js') as legacy_js:
                self.assertEqual(legacy_js.status_code, 200)
                self.assertNotIn('account-bridge-', legacy_js.get_data(as_text=True))
            legacy_activity = self.client.get('/seven-day')
            self.assertEqual(legacy_activity.status_code, 200)
            self.assertNotIn('name="workspace-csp-nonce"', legacy_activity.get_data(as_text=True))
            self.assertIn("style-src 'self';", legacy_activity.headers['Content-Security-Policy'])

    def test_all_migrated_routes_and_feature_disabled_render_react_mpa_with_csp_nonce(self):
        real_manifest = Path(__file__).resolve().parent.parent / 'static' / 'ui' / '.vite' / 'manifest.json'
        if not real_manifest.is_file():
            self.skipTest('Requires built static/ui manifest')
        self.app.config['UI_MANIFEST_PATH'] = str(real_manifest)
        self.authenticate()

        expected_routes = (
            ('/', 'home-'),
            ('/accounts', 'accounts-'),
            ('/information', 'information-'),
            ('/bills', 'information-'),
            ('/platforms', 'platforms-'),
            ('/lingxi', 'lingxi-chat-'),
            ('/lingxi/tasks', 'lingxi-tasks-'),
            ('/checkin', 'checkin-'),
            ('/monthly-coupon', 'monthly-coupon-'),
            ('/net-age', 'net-age-'),
            ('/star-day', 'star-day-'),
            ('/coupons', 'coupons-'),
            ('/mobile-rights', 'mobile-rights-'),
            ('/member-benefits', 'member-benefits-'),
            ('/recharge/', 'recharge-'),
        )
        for path, bundle_prefix in expected_routes:
            with self.subTest(path=path):
                resp = self.client.get(path)
                self.assertEqual(resp.status_code, 200, path)
                self.assertEqual(resp.headers['Cache-Control'], 'no-store', path)
                html = resp.get_data(as_text=True)
                self.assertIn('id="workspace-root"', html)
                self.assertIn(f'/static/ui/assets/{bundle_prefix}', html)
                nonce_match = re.search(r'<meta name="workspace-csp-nonce" content="([^"]+)"', html)
                self.assertIsNotNone(nonce_match, path)
                self.assertIn(f"style-src 'self' 'nonce-{nonce_match.group(1)}'", resp.headers['Content-Security-Policy'])

        # Disabling a feature renders React feature-disabled page and respects rollback
        self.app.extensions['feature_control'].set_enabled('coupons', False)
        disabled = self.client.get('/coupons')
        self.assertEqual(disabled.status_code, 200)
        disabled_html = disabled.get_data(as_text=True)
        self.assertIn('/static/ui/assets/feature-disabled-', disabled_html)
        self.assertIn('workspace-csp-nonce', disabled_html)
        with patch.dict(os.environ, {'LINGXI_UI_LEGACY_ROUTES': 'feature-disabled'}):
            legacy_disabled = self.client.get('/coupons')
            self.assertEqual(legacy_disabled.status_code, 200)
            self.assertIn('已关闭', legacy_disabled.get_data(as_text=True))
            self.assertNotIn('/static/ui/assets/feature-disabled-', legacy_disabled.get_data(as_text=True))


if __name__ == '__main__':
    unittest.main()

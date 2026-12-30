"""Vite MPA manifest loader, CSP nonce injection, and per-route rollback."""
from __future__ import annotations

import json
import os
import secrets
from pathlib import Path
from threading import RLock

from flask import Response, abort, current_app, g, render_template, request, send_from_directory

UI_STATIC_PREFIX = '/static/ui/'
UI_ASSETS_PREFIX = '/static/ui/assets/'
UI_VITE_INTERNAL_PREFIX = '/static/ui/.vite/'
DEFAULT_MANIFEST_PATH = Path(__file__).resolve().parent.parent / 'static' / 'ui' / '.vite' / 'manifest.json'

ROUTES: dict[str, str] = {
    'p0-sandbox': 'src/entries/p0-sandbox.tsx',
    'home': 'src/entries/home.tsx',
    'lingxi-tasks': 'src/entries/lingxi-tasks.tsx',
    'accounts': 'src/entries/accounts.tsx',
    'account-bridge': 'src/entries/account-bridge.tsx',
    'information': 'src/entries/information.tsx',
    'platforms': 'src/entries/platforms.tsx',
    'lingxi-chat': 'src/entries/lingxi-chat.tsx',
    'checkin': 'src/entries/checkin.tsx',
    'monthly-coupon': 'src/entries/monthly-coupon.tsx',
    'net-age': 'src/entries/net-age.tsx',
    'star-day': 'src/entries/star-day.tsx',
    'coupons': 'src/entries/coupons.tsx',
    'mobile-rights': 'src/entries/mobile-rights.tsx',
    'member-benefits': 'src/entries/member-benefits.tsx',
    'recharge': 'src/entries/recharge.tsx',
    'assess': 'src/entries/assess.tsx',
    'seed': 'src/entries/seed.tsx',
    'diy-activity': 'src/entries/diy.tsx',
    'cmlive': 'src/entries/cmlive.tsx',
    'he-equity': 'src/entries/he-equity.tsx',
    'lingxi-kouling': 'src/entries/kouling.tsx',
    'cloud-tasks': 'src/entries/cloud-tasks.tsx',
    'daily-gold': 'src/entries/daily-gold.tsx',
    'welfare-officer': 'src/entries/welfare-officer.tsx',
    'daily-gift': 'src/entries/daily-gift.tsx',
    'zhouzhou': 'src/entries/zhouzhou.tsx',
    'xyzz': 'src/entries/xyzz.tsx',
    'huashi': 'src/entries/huashi.tsx',
    'lucky-three': 'src/entries/lucky-three.tsx',
    'bill26': 'src/entries/bill26.tsx',
    'canvas-lottery': 'src/entries/canvas-lottery.tsx',
    'cloud-play': 'src/entries/cloud-play.tsx',
    'cmread-yuekan': 'src/entries/cmread-yuekan.tsx',
    'guandan': 'src/entries/guandan.tsx',
    'hebao': 'src/entries/hebao.tsx',
    'hotline-week': 'src/entries/hotline-week.tsx',
    'migu-video': 'src/entries/migu-video.tsx',
    'qwhd-gifts': 'src/entries/qwhd-gifts.tsx',
    'access': 'src/entries/access.tsx',
    'feature-disabled': 'src/entries/feature-disabled.tsx',
}

DEFAULT_ENABLED_ROUTES = frozenset((
    'home',
    'lingxi-tasks',
    'accounts',
    'account-bridge',
    'information',
    'platforms',
    'lingxi-chat',
    'checkin',
    'monthly-coupon',
    'net-age',
    'star-day',
    'coupons',
    'mobile-rights',
    'member-benefits',
    'recharge',
    'assess',
    'seed',
    'diy-activity',
    'cmlive',
    'he-equity',
    'lingxi-kouling',
    'cloud-tasks',
    'daily-gold',
    'welfare-officer',
    'daily-gift',
    'zhouzhou',
    'xyzz',
    'huashi',
    'lucky-three',
    'bill26',
    'canvas-lottery',
    'cloud-play',
    'cmread-yuekan',
    'guandan',
    'hebao',
    'hotline-week',
    'migu-video',
    'qwhd-gifts',
    'access',
    'feature-disabled',
))

SPA_ROUTE_KEYS = (
    'home',
    'accounts',
    'information',
    'platforms',
    'lingxi-chat',
    'lingxi-tasks',
    'checkin',
    'monthly-coupon',
    'net-age',
    'star-day',
    'coupons',
    'mobile-rights',
    'member-benefits',
    'recharge',
    'assess',
    'seed',
    'diy-activity',
    'cmlive',
    'he-equity',
    'lingxi-kouling',
    'cloud-tasks',
    'daily-gold',
    'welfare-officer',
    'daily-gift',
    'zhouzhou',
    'xyzz',
    'huashi',
    'lucky-three',
    'bill26',
    'canvas-lottery',
    'cloud-play',
    'cmread-yuekan',
    'guandan',
    'hebao',
    'hotline-week',
    'migu-video',
    'qwhd-gifts',
)


def enabled_spa_routes() -> list[str]:
    return [key for key in SPA_ROUTE_KEYS if ui_enabled(key)]


def _parse_route_env(name: str) -> set[str]:
    raw = os.environ.get(name, '')
    return {item.strip() for item in raw.split(',') if item.strip()}


def ui_enabled(route_key: str) -> bool:
    legacy = _parse_route_env('LINGXI_UI_LEGACY_ROUTES')
    if '*' in legacy or route_key in legacy:
        return False
    enabled = _parse_route_env('LINGXI_UI_ENABLED_ROUTES')
    if enabled:
        return route_key in enabled
    return route_key == 'p0-sandbox' or route_key in DEFAULT_ENABLED_ROUTES


class ManifestResolver:
    """Hot-reads Vite manifest.json whenever its mtime_ns or size changes."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._signature: tuple[Path, int, int] | None = None
        self._manifest: dict[str, dict] | None = None
        self._resolved: dict[str, dict[str, object]] = {}

    def _load(self, path: Path) -> dict[str, dict] | None:
        try:
            stat = path.stat()
        except OSError:
            with self._lock:
                self._signature = None
                self._manifest = None
                self._resolved.clear()
            return None
        signature = (path, stat.st_mtime_ns, stat.st_size)
        with self._lock:
            if self._signature == signature and self._manifest is not None:
                return self._manifest
        try:
            data = json.loads(path.read_text('utf-8'))
        except (OSError, ValueError):
            with self._lock:
                return self._manifest
        if not isinstance(data, dict):
            with self._lock:
                return self._manifest
        with self._lock:
            self._signature = signature
            self._manifest = data
            self._resolved.clear()
            return data

    def resolve(self, entry: str, manifest_path: Path | None = None) -> dict[str, object] | None:
        path = manifest_path or DEFAULT_MANIFEST_PATH
        manifest = self._load(path)
        if manifest is None or entry not in manifest:
            return None
        with self._lock:
            cached = self._resolved.get(entry)
            if cached is not None:
                return cached

        stylesheets: list[str] = []
        preloads: list[str] = []
        seen_chunks: set[str] = set()
        seen_css: set[str] = set()

        def walk(key: str, is_root: bool) -> None:
            if key in seen_chunks:
                return
            seen_chunks.add(key)
            chunk = manifest.get(key)
            if not isinstance(chunk, dict):
                return
            for imported in chunk.get('imports', ()):
                walk(imported, False)
            if not is_root and isinstance(chunk.get('file'), str):
                preloads.append(UI_STATIC_PREFIX + chunk['file'])
            for css_file in chunk.get('css', ()):
                href = UI_STATIC_PREFIX + css_file
                if href not in seen_css:
                    seen_css.add(href)
                    stylesheets.append(href)

        walk(entry, True)
        root_file = manifest[entry].get('file')
        if not isinstance(root_file, str):
            return None
        resolved = {
            'script': UI_STATIC_PREFIX + root_file,
            'preloads': preloads,
            'stylesheets': stylesheets,
        }
        with self._lock:
            self._resolved[entry] = resolved
        return resolved


resolver = ManifestResolver()


def _manifest_path() -> Path:
    configured = current_app.config.get('UI_MANIFEST_PATH')
    return Path(configured) if configured else DEFAULT_MANIFEST_PATH


def access_public_assets(manifest_path: Path | str | None = None) -> frozenset[str]:
    """Return ONLY the manifest asset closure of the isolated /access entry."""
    if not ui_enabled('access'):
        return frozenset()
    path = Path(manifest_path) if manifest_path else DEFAULT_MANIFEST_PATH
    assets = resolver.resolve(ROUTES['access'], path)
    if assets is None:
        return frozenset()
    urls = [assets['script'], *assets['preloads'], *assets['stylesheets']]
    return frozenset(url for url in urls if isinstance(url, str))


def ensure_csp_nonce() -> str:
    nonce = getattr(g, 'csp_nonce', '')
    if not nonce:
        nonce = secrets.token_urlsafe(18)
        g.csp_nonce = nonce
    return nonce


def ui_bridge_nonce() -> str:
    """Emit a CSP nonce on legacy / activity-package pages only when the React bridge is active."""
    if not ui_enabled('account-bridge'):
        return ''
    if resolver.resolve(ROUTES['account-bridge'], _manifest_path()) is None:
        return ''
    return ensure_csp_nonce()


def _account_bridge_loader_js(assets: dict[str, object]) -> str:
    script_json = json.dumps(assets['script'])
    styles_json = json.dumps(assets['stylesheets'])
    return (
        '"use strict";\n'
        '(() => {\n'
        '  if (window.__LINGXI_ACCOUNT_BRIDGE_MOUNTED__) return;\n'
        '  const channel = typeof BroadcastChannel === "function" ? new BroadcastChannel("shared-app-accounts") : null;\n'
        '  window.publishAccountsChanged = () => {\n'
        '    channel?.postMessage({ type: "accounts-changed" });\n'
        '    window.dispatchEvent(new Event("accounts-changed"));\n'
        '  };\n'
        '  if (channel) {\n'
        '    channel.onmessage = (event) => {\n'
        '      if (event.data?.type === "accounts-changed") {\n'
        '        window.dispatchEvent(new Event("accounts-changed"));\n'
        '      }\n'
        '    };\n'
        '  }\n'
        f'  const stylesheets = {styles_json};\n'
        f'  const entryUrl = {script_json};\n'
        '  let bridgePromise = null;\n'
        '  function loadBridge() {\n'
        '    if (!bridgePromise) {\n'
        '      for (const href of stylesheets) {\n'
        '        if (!document.querySelector(\'link[rel="stylesheet"][href="\' + href + \'"]\')) {\n'
        '          const link = document.createElement("link");\n'
        '          link.rel = "stylesheet";\n'
        '          link.href = href;\n'
        '          document.head.append(link);\n'
        '        }\n'
        '      }\n'
        '      bridgePromise = import(entryUrl).then((mod) => window.__LINGXI_ACCOUNT_BRIDGE__ || mod);\n'
        '    }\n'
        '    return bridgePromise;\n'
        '  }\n'
        '  window.requestSharedRelogin = (id) => loadBridge().then((api) => api.requestSharedRelogin(id));\n'
        '  document.addEventListener("click", (event) => {\n'
        '    if (window.__LINGXI_ACCOUNT_BRIDGE_MOUNTED__) return;\n'
        '    const trigger = event.target?.closest?.("[data-account-window]");\n'
        '    if (!trigger) return;\n'
        '    event.preventDefault();\n'
        '    void loadBridge().then((api) => api.openAccountManager({ reloginId: trigger.dataset.accountRelogin }));\n'
        '  });\n'
        '  window.addEventListener("open-account-manager", (event) => {\n'
        '    if (window.__LINGXI_ACCOUNT_BRIDGE_MOUNTED__) return;\n'
        '    const detail = event.detail || {};\n'
        '    void loadBridge().then((api) => api.openAccountManager(detail));\n'
        '  });\n'
        '})();\n'
    )


def render_ui_page(
    route_key: str,
    legacy_template: str,
    *,
    title: str,
    workspace: str,
    feature: str = '',
    page_context: dict | None = None,
    legacy_context: dict | None = None,
    template_name: str = 'react_page.html',
    extra_template_context: dict | None = None,
):
    if not ui_enabled(route_key) or not current_app.extensions.get('ui_assets') or request.args.get('embed') == '1':
        return render_template(legacy_template, **(legacy_context or {}))
    assets = resolver.resolve(ROUTES[route_key], _manifest_path())
    if assets is None:
        return render_template('ui_missing.html', title=title, route_key=route_key), 503
    nonce = ensure_csp_nonce()
    context: dict[str, object] = {'routeKey': route_key, 'workspace': workspace, 'feature': feature}
    if route_key not in ('access', 'p0-sandbox'):
        context['spaRoutes'] = enabled_spa_routes()
        context['partnerLoginsEnabled'] = bool(current_app.config.get('PARTNER_LOGINS_ENABLED'))
    if page_context:
        context.update(page_context)
    return render_template(
        template_name,
        title=title,
        workspace=workspace,
        csp_nonce=nonce,
        assets=assets,
        page_context=context,
        **(extra_template_context or {}),
    )


def install_ui_assets(app) -> None:
    app.extensions['ui_assets'] = True
    app.add_template_global(ui_bridge_nonce, name='ui_bridge_nonce')

    @app.before_request
    def protect_vite_metadata():
        if request.path.startswith(UI_VITE_INTERNAL_PREFIX):
            abort(404)

    @app.get('/static/account-window.js')
    def account_window_bridge():
        if ui_enabled('account-bridge'):
            assets = resolver.resolve(ROUTES['account-bridge'], _manifest_path())
            if assets is not None:
                return Response(_account_bridge_loader_js(assets), mimetype='application/javascript; charset=utf-8')
        return send_from_directory(current_app.static_folder, 'account-window.js')

    @app.get('/_ui/p0-sandbox')
    def ui_p0_sandbox():
        if not (current_app.debug or os.environ.get('LINGXI_UI_SANDBOX') == '1'):
            abort(404)
        return render_ui_page(
            'p0-sandbox',
            'ui_missing.html',
            title='前端基线验证 · 本地工具台',
            workspace='p0-sandbox',
        )


def apply_ui_response_headers(response) -> None:
    if response.status_code == 200 and request.path.startswith(UI_ASSETS_PREFIX):
        response.headers['Cache-Control'] = 'private, max-age=31536000, immutable'
    nonce = getattr(g, 'csp_nonce', None)
    if nonce:
        frame_ancestors = "'self'" if request.args.get('embed') == '1' else "'none'"
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; script-src 'self'; "
            f"style-src 'self' 'nonce-{nonce}'; "
            f"connect-src 'self'; img-src 'self' data: https:; frame-ancestors {frame_ancestors}"
        )

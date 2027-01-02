"""Architectural regression tests for R-M27 backend structural modularization."""
from __future__ import annotations

import ast
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest

from werkzeug.middleware.dispatcher import DispatcherMiddleware

from app import create_app
from workspace.access_security import AccessGate
from workspace.clients.android_runtime import AndroidMobileTokenGate, install_mobile_token_gate
from workspace.lifecycle import start_runtime_services, stop_runtime_services

ROOT = Path(__file__).resolve().parents[1]

NEW_BACKEND_MODULES = (
    'workspace.security_middleware',
    'workspace.lifecycle',
    'workspace.session_coordinator',
    'workspace.account_routes',
    'workspace.recharge_bridge',
    'features.coupons.routes',
    'features.checkin.routes',
    'features.monthly_coupon.routes',
    'features.star_day.routes',
    'features.lingxi.routes',
)

EXPECTED_URL_RULES = (
    ('/', 'index', ('GET',)),
    ('/_ui/p0-sandbox', 'ui_p0_sandbox', ('GET',)),
    ('/access', 'access_page', ('GET',)),
    ('/accounts', 'account_center', ('GET',)),
    ('/activities/assess/static/<path:filename>', 'assess.static', ('GET',)),
    ('/activities/bill26/static/<path:filename>', 'bill26.static', ('GET',)),
    ('/activities/canvas-lottery/static/<path:filename>', 'canvas_lottery.static', ('GET',)),
    ('/activities/cloud-play/static/<path:filename>', 'cloud_play.static', ('GET',)),
    ('/activities/cloud-tasks/static/<path:filename>', 'cloud_tasks.static', ('GET',)),
    ('/activities/cmlive/static/<path:filename>', 'cmlive.static', ('GET',)),
    ('/activities/cmread-yuekan/static/<path:filename>', 'cmread_yuekan.static', ('GET',)),
    ('/activities/daily-gift/static/<path:filename>', 'daily_gift.static', ('GET',)),
    ('/activities/daily-gold/static/<path:filename>', 'daily_gold.static', ('GET',)),
    ('/activities/diy/static/<path:filename>', 'diy.static', ('GET',)),
    ('/activities/guandan/static/<path:filename>', 'guandan.static', ('GET',)),
    ('/activities/he-equity/static/<path:filename>', 'he_equity.static', ('GET',)),
    ('/activities/hebao/static/<path:filename>', 'hebao.static', ('GET',)),
    ('/activities/hotline-week/static/<path:filename>', 'hotline_week.static', ('GET',)),
    ('/activities/huashi/static/<path:filename>', 'huashi.static', ('GET',)),
    ('/activities/lingxi-kouling/static/<path:filename>', 'lingxi_kouling.static', ('GET',)),
    ('/activities/lucky-three/static/<path:filename>', 'lucky_three.static', ('GET',)),
    ('/activities/migu-video/static/<path:filename>', 'migu_video.static', ('GET',)),
    ('/activities/qwhd-gifts/static/<path:filename>', 'qwhd_gifts.static', ('GET',)),
    ('/activities/seed/static/<path:filename>', 'seed.static', ('GET',)),
    ('/activities/seven-day/static/<path:filename>', 'seven_day.static', ('GET',)),
    ('/activities/sunday-drama/static/<path:filename>', 'sunday_drama.static', ('GET',)),
    ('/activities/wechat-checkin/static/<path:filename>', 'wechat_checkin.static', ('GET',)),
    ('/activities/welfare-officer/static/<path:filename>', 'welfare_officer.static', ('GET',)),
    ('/activities/xyzz/static/<path:filename>', 'xyzz.static', ('GET',)),
    ('/activities/zhouzhou/static/<path:filename>', 'zhouzhou.static', ('GET',)),
    ('/api/access/login', 'access_login', ('POST',)),
    ('/api/access/logout', 'access_logout', ('POST',)),
    ('/api/access/password', 'access_password', ('POST',)),
    ('/api/access/status', 'access_status', ('GET',)),
    ('/api/assess/run', 'assess.run', ('POST',)),
    ('/api/assess/settings', 'assess.settings', ('POST',)),
    ('/api/assess/status', 'assess.status', ('GET',)),
    ('/api/automation', 'automation_switches', ('GET',)),
    ('/api/automation/switch', 'automation_switch', ('POST',)),
    ('/api/bill26/ack', 'bill26.ack', ('POST',)),
    ('/api/bill26/answer', 'bill26.answer', ('POST',)),
    ('/api/bill26/authorize', 'bill26.authorize', ('POST',)),
    ('/api/bill26/clear-pending', 'bill26.clear_pending', ('POST',)),
    ('/api/bill26/draw', 'bill26.draw', ('POST',)),
    ('/api/bill26/match', 'bill26.match', ('POST',)),
    ('/api/bill26/refresh', 'bill26.refresh', ('POST',)),
    ('/api/bill26/settings', 'bill26.settings', ('POST',)),
    ('/api/bill26/status', 'bill26.status', ('GET',)),
    ('/api/bills/accounts', 'bills_accounts', ('GET',)),
    ('/api/bills/ledger', 'ledger_query', ('GET',)),
    ('/api/bills/query', 'bill_query', ('GET',)),
    ('/api/canvas-lottery/run', 'canvas_lottery.run', ('POST',)),
    ('/api/canvas-lottery/status', 'canvas_lottery.status', ('GET',)),
    ('/api/chat', 'send_message', ('POST',)),
    ('/api/checkin-wechat/accounts', 'wechat_checkin.add_account', ('POST',)),
    ('/api/checkin-wechat/accounts/remove', 'wechat_checkin.remove_account', ('POST',)),
    ('/api/checkin-wechat/login', 'wechat_checkin.authenticate', ('POST',)),
    ('/api/checkin-wechat/run', 'wechat_checkin.run', ('POST',)),
    ('/api/checkin-wechat/settings', 'wechat_checkin.settings', ('POST',)),
    ('/api/checkin-wechat/sms', 'wechat_checkin.authenticate', ('POST',)),
    ('/api/checkin-wechat/status', 'wechat_checkin.status', ('GET',)),
    ('/api/checkin/awards', 'claim_checkin_awards', ('POST',)),
    ('/api/checkin/beans', 'checkin_bean_rewards', ('GET', 'POST')),
    ('/api/checkin/beans/settings', 'checkin_bean_settings', ('GET', 'POST')),
    ('/api/checkin/beans/tasks', 'checkin_bean_tasks', ('GET', 'POST')),
    ('/api/checkin/partners', 'partner_logins.status', ('GET',)),
    ('/api/checkin/partners/<operation>', 'partner_logins.operate', ('POST',)),
    ('/api/checkin/run', 'run_checkin', ('POST',)),
    ('/api/checkin/settings', 'save_checkin_settings', ('POST',)),
    ('/api/checkin/status', 'checkin_status', ('GET',)),
    ('/api/checkin/tasks/save', 'save_checkin_tasks', ('POST',)),
    ('/api/checkin/tasks/stop', 'stop_checkin_tasks', ('POST',)),
    ('/api/checkin/teams/awards', 'checkin_team_awards', ('POST',)),
    ('/api/checkin/teams/join', 'join_checkin_teams', ('POST',)),
    ('/api/checkin/teams/preview', 'preview_checkin_teams', ('POST',)),
    ('/api/cloud-play/clear-pending', 'cloud_play.clear_pending', ('POST',)),
    ('/api/cloud-play/precheck', 'cloud_play.precheck', ('POST',)),
    ('/api/cloud-play/query', 'cloud_play.query', ('POST',)),
    ('/api/cloud-play/sms', 'cloud_play.sms', ('POST',)),
    ('/api/cloud-play/status', 'cloud_play.status', ('GET',)),
    ('/api/cloud-play/submit', 'cloud_play.submit', ('POST',)),
    ('/api/cloud-tasks/run', 'cloud_tasks.run', ('POST',)),
    ('/api/cloud-tasks/settings', 'cloud_tasks.settings', ('POST',)),
    ('/api/cloud-tasks/status', 'cloud_tasks.status', ('GET',)),
    ('/api/cloud-tasks/survey', 'cloud_tasks.survey_questions', ('GET',)),
    ('/api/cloud-tasks/survey', 'cloud_tasks.survey_submit', ('POST',)),
    ('/api/cmlive/run', 'cmlive.run', ('POST',)),
    ('/api/cmlive/settings', 'cmlive.settings', ('POST',)),
    ('/api/cmlive/status', 'cmlive.status', ('GET',)),
    ('/api/cmread-yuekan/run', 'cmread_yuekan.run', ('POST',)),
    ('/api/cmread-yuekan/settings', 'cmread_yuekan.settings', ('POST',)),
    ('/api/cmread-yuekan/status', 'cmread_yuekan.status', ('GET',)),
    ('/api/conversation/new', 'new_conversation', ('POST',)),
    ('/api/coupons', 'coupon_list', ('GET',)),
    ('/api/coupons/accounts', 'coupon_accounts', ('GET',)),
    ('/api/coupons/auto', 'coupon_auto_snapshot', ('GET',)),
    ('/api/coupons/auto/run', 'coupon_auto_run', ('POST',)),
    ('/api/coupons/auto/settings', 'coupon_auto_settings', ('POST',)),
    ('/api/coupons/auto/wecom', 'coupon_auto_wecom', ('POST',)),
    ('/api/coupons/notices', 'notices_status', ('GET',)),
    ('/api/coupons/pending', 'coupon_pending', ('GET',)),
    ('/api/coupons/sms-hook', 'coupon_sms_hook', ('POST',)),
    ('/api/coupons/sms-webhook', 'coupon_sms_webhook_config', ('GET',)),
    ('/api/coupons/use/confirm', 'coupon_use_confirm', ('POST',)),
    ('/api/coupons/use/order', 'coupon_order_action', ('POST',)),
    ('/api/coupons/use/payment', 'coupon_payment', ('POST',)),
    ('/api/coupons/use/prepare', 'coupon_use_prepare', ('POST',)),
    ('/api/coupons/use/sms', 'coupon_use_sms', ('POST',)),
    ('/api/coupons/use/sms-code', 'coupon_use_sms_code', ('GET',)),
    ('/api/coupons/use/sms-status', 'coupon_use_sms_status', ('GET',)),
    ('/api/csrf', 'workspace_csrf', ('GET',)),
    ('/api/daily-gift/run', 'daily_gift.run', ('POST',)),
    ('/api/daily-gift/settings', 'daily_gift.settings', ('POST',)),
    ('/api/daily-gift/status', 'daily_gift.status', ('GET',)),
    ('/api/daily-gold/meta', 'daily_gold.metadata', ('GET',)),
    ('/api/daily-gold/refresh', 'daily_gold.refresh', ('POST',)),
    ('/api/daily-gold/run', 'daily_gold.run', ('POST',)),
    ('/api/daily-gold/settings', 'daily_gold.settings', ('POST',)),
    ('/api/daily-gold/status', 'daily_gold.status', ('GET',)),
    ('/api/diy/run', 'diy.run', ('POST',)),
    ('/api/diy/settings', 'diy.settings', ('POST',)),
    ('/api/diy/status', 'diy.status', ('GET',)),
    ('/api/features', 'features', ('GET',)),
    ('/api/features/<feature_id>', 'switch', ('POST',)),
    ('/api/features/order', 'save_order', ('POST',)),
    ('/api/guandan/run', 'guandan.run', ('POST',)),
    ('/api/guandan/settings', 'guandan.settings', ('POST',)),
    ('/api/guandan/status', 'guandan.status', ('GET',)),
    ('/api/he-equity/accounts', 'he_equity.accounts_import', ('POST',)),
    ('/api/he-equity/accounts/delete', 'he_equity.accounts_delete', ('POST',)),
    ('/api/he-equity/run', 'he_equity.run', ('POST',)),
    ('/api/he-equity/settings', 'he_equity.settings', ('POST',)),
    ('/api/he-equity/status', 'he_equity.status', ('GET',)),
    ('/api/hebao/authorization', 'hebao.authorization', ('POST',)),
    ('/api/hebao/run', 'hebao.run', ('POST',)),
    ('/api/hebao/status', 'hebao.status', ('GET',)),
    ('/api/hotline-week/claim-catpool', 'hotline_week.claim_catpool', ('POST',)),
    ('/api/hotline-week/run', 'hotline_week.run', ('POST',)),
    ('/api/hotline-week/status', 'hotline_week.status', ('GET',)),
    ('/api/huashi/run', 'huashi.run', ('POST',)),
    ('/api/huashi/settings', 'huashi.settings', ('POST',)),
    ('/api/huashi/status', 'huashi.status', ('GET',)),
    ('/api/lingxi-kouling/guess-select', 'lingxi_kouling.guess_select', ('POST',)),
    ('/api/lingxi-kouling/guess-word', 'lingxi_kouling.guess_word', ('POST',)),
    ('/api/lingxi-kouling/run', 'lingxi_kouling.run', ('POST',)),
    ('/api/lingxi-kouling/settings', 'lingxi_kouling.settings', ('POST',)),
    ('/api/lingxi-kouling/status', 'lingxi_kouling.status', ('GET',)),
    ('/api/lingxi/chat/batch/<batch_id>', 'get_lingxi_chat_batch', ('GET',)),
    ('/api/lingxi/chat/batch/<batch_id>/stop', 'stop_lingxi_chat_batch', ('POST',)),
    ('/api/lingxi/chat/batch/start', 'start_lingxi_chat_batch', ('POST',)),
    ('/api/lingxi/content-source/test', 'test_lingxi_content_source', ('POST',)),
    ('/api/lingxi/settings', 'lingxi_settings', ('GET',)),
    ('/api/lingxi/settings', 'save_lingxi_settings', ('POST',)),
    ('/api/lingxi/settings/sync-now', 'sync_lingxi_settings_now', ('POST',)),
    ('/api/lingxi/tasks', 'lingxi_tasks', ('GET',)),
    ('/api/lingxi/tasks/<task_id>', 'lingxi_task_detail', ('GET',)),
    ('/api/lingxi/tasks/adjust', 'adjust_lingxi_tasks', ('POST',)),
    ('/api/lingxi/tasks/delete', 'delete_lingxi_task', ('POST',)),
    ('/api/lingxi/tasks/delete-batch', 'delete_lingxi_tasks', ('POST',)),
    ('/api/lingxi/tasks/save', 'save_lingxi_task', ('POST',)),
    ('/api/lingxi/tasks/stop', 'stop_lingxi_task', ('POST',)),
    ('/api/lingxi/tasks/stop-batch', 'stop_lingxi_tasks', ('POST',)),
    ('/api/lingxi/tasks/sync-schedule', 'sync_lingxi_task_schedules', ('POST',)),
    ('/api/login', 'login', ('POST',)),
    ('/api/login/select', 'select_login', ('POST',)),
    ('/api/login/sms', 'send_login_sms', ('POST',)),
    ('/api/logins', 'saved_logins', ('GET',)),
    ('/api/logins/auto', 'auto_login', ('POST',)),
    ('/api/logins/check', 'check_login', ('POST',)),
    ('/api/logins/login', 'login', ('POST',)),
    ('/api/logins/logout', 'logout_managed_login', ('POST',)),
    ('/api/logins/parse-har', 'parse_device_har', ('POST',)),
    ('/api/logins/relogin', 'login', ('POST',)),
    ('/api/logins/relogin/sms', 'send_login_sms', ('POST',)),
    ('/api/logins/relogin/sms-code', 'login_sms_code', ('GET',)),
    ('/api/logins/rename', 'rename_login', ('POST',)),
    ('/api/logins/sms', 'send_login_sms', ('POST',)),
    ('/api/logins/sms-pool', 'login_sms_pool', ('GET',)),
    ('/api/logout', 'logout', ('POST',)),
    ('/api/lucky-three/refresh', 'lucky_three.refresh', ('POST',)),
    ('/api/lucky-three/run', 'lucky_three.run', ('POST',)),
    ('/api/lucky-three/settings', 'lucky_three.settings', ('POST',)),
    ('/api/lucky-three/status', 'lucky_three.status', ('GET',)),
    ('/api/member-benefits/campus/<action>', 'member_benefits_campus', ('POST',)),
    ('/api/member-benefits/discount/<action>', 'member_benefits_discount', ('POST',)),
    ('/api/member-benefits/offers', 'member_benefits_offers', ('GET',)),
    ('/api/member-benefits/starbucks/claim', 'member_benefits_starbucks_claim', ('POST',)),
    ('/api/member-benefits/starbucks/sms', 'member_benefits_starbucks_sms', ('POST',)),
    ('/api/member-benefits/status', 'member_benefits_status', ('GET',)),
    ('/api/member-benefits/suixin', 'member_benefits_suixin', ('GET',)),
    ('/api/member-benefits/suixin/<action>', 'member_benefits_suixin_action', ('POST',)),
    ('/api/migu-video/run', 'migu_video.run', ('POST',)),
    ('/api/migu-video/status', 'migu_video.status', ('GET',)),
    ('/api/mobile-rights/<operation>', 'mobile_rights_action', ('POST',)),
    ('/api/mobile-rights/accounts', 'mobile_rights_accounts', ('GET',)),
    ('/api/monthly-coupon/page', 'save_monthly_coupon_page', ('POST',)),
    ('/api/monthly-coupon/run', 'run_monthly_coupon', ('POST',)),
    ('/api/monthly-coupon/settings', 'save_monthly_coupon_settings', ('POST',)),
    ('/api/monthly-coupon/status', 'monthly_coupon_status', ('GET',)),
    ('/api/navigation/issues', 'navigation_issues', ('GET',)),
    ('/api/net-age/accounts', 'net_age_accounts', ('GET',)),
    ('/api/net-age/availability', 'net_age_availability', ('GET',)),
    ('/api/net-age/claim', 'net_age_claim', ('POST',)),
    ('/api/net-age/diagnostic', 'net_age_diagnostic', ('GET',)),
    ('/api/net-age/status', 'net_age_status', ('GET',)),
    ('/api/net-age/surprise', 'net_age_surprise', ('GET',)),
    ('/api/net-age/surprise/auto', 'net_age_surprise_auto_run', ('POST',)),
    ('/api/net-age/surprise/auto', 'net_age_surprise_auto_status', ('GET',)),
    ('/api/net-age/verification/<action>', 'net_age_verification', ('POST',)),
    ('/api/network/settings', 'network_settings', ('POST',)),
    ('/api/network/status', 'network_status', ('GET',)),
    ('/api/platforms', 'platforms_status', ('GET',)),
    ('/api/platforms/<platform_id>/delete', 'delete_platform', ('POST',)),
    ('/api/platforms/<platform_id>/package', 'download_package', ('GET',)),
    ('/api/platforms/packages', 'install_package', ('POST',)),
    ('/api/qwhd-gifts/run', 'qwhd_gifts.run', ('POST',)),
    ('/api/qwhd-gifts/sms/send', 'qwhd_gifts.sms_send', ('POST',)),
    ('/api/qwhd-gifts/sms/verify', 'qwhd_gifts.sms_verify', ('POST',)),
    ('/api/qwhd-gifts/status', 'qwhd_gifts.status', ('GET',)),
    ('/api/seed/run', 'seed.run', ('POST',)),
    ('/api/seed/settings', 'seed.settings', ('POST',)),
    ('/api/seed/status', 'seed.status', ('GET',)),
    ('/api/services/cancel/confirm', 'services_cancel', ('POST',)),
    ('/api/services/cancel/prepare', 'services_cancel', ('POST',)),
    ('/api/services/cancel/sms', 'services_cancel', ('POST',)),
    ('/api/services/query', 'services_query', ('GET',)),
    ('/api/seven-day/claim', 'seven_day.claim', ('POST',)),
    ('/api/seven-day/meta', 'seven_day.metadata', ('GET',)),
    ('/api/seven-day/run', 'seven_day.run', ('POST',)),
    ('/api/seven-day/settings', 'seven_day.settings', ('POST',)),
    ('/api/seven-day/sms', 'seven_day.sms', ('POST',)),
    ('/api/seven-day/status', 'seven_day.status', ('GET',)),
    ('/api/sms-forwarder/messages', 'sms_forwarder_messages', ('GET',)),
    ('/api/sms-forwarder/settings', 'sms_forwarder_settings', ('GET',)),
    ('/api/sms-forwarder/settings', 'sms_forwarder_update_settings', ('PUT',)),
    ('/api/sms-forwarder/test', 'sms_forwarder_test', ('POST',)),
    ('/api/star-day/calibrate', 'star_day_calibrate', ('POST',)),
    ('/api/star-day/claim', 'star_day_claim', ('POST',)),
    ('/api/star-day/gift', 'star_day_gift', ('POST',)),
    ('/api/star-day/gift/options', 'star_day_gift_options', ('GET',)),
    ('/api/star-day/jobs', 'star_day_schedule', ('POST',)),
    ('/api/star-day/jobs/stop', 'star_day_stop', ('POST',)),
    ('/api/star-day/login/sms', 'star_day_send_sms', ('POST',)),
    ('/api/star-day/login/submit', 'star_day_sms_login', ('POST',)),
    ('/api/star-day/open', 'star_day_open', ('POST',)),
    ('/api/star-day/products', 'star_day_products', ('GET',)),
    ('/api/star-day/recheck', 'star_day_recheck', ('POST',)),
    ('/api/star-day/settings', 'star_day_settings', ('POST',)),
    ('/api/star-day/signin', 'star_day_signin', ('POST',)),
    ('/api/star-day/status', 'star_day_status', ('GET',)),
    ('/api/status', 'status', ('GET',)),
    ('/api/sunday-drama/invite', 'sunday_drama.invitation', ('POST',)),
    ('/api/sunday-drama/membership', 'sunday_drama.membership', ('POST',)),
    ('/api/sunday-drama/run', 'sunday_drama.run', ('POST',)),
    ('/api/sunday-drama/settings', 'sunday_drama.settings', ('POST',)),
    ('/api/sunday-drama/status', 'sunday_drama.status', ('GET',)),
    ('/api/updates', 'updates_status', ('GET',)),
    ('/api/updates/check', 'updates_check', ('POST',)),
    ('/api/usage/query', 'usage_query', ('GET',)),
    ('/api/welfare-officer/run', 'welfare_officer.run', ('POST',)),
    ('/api/welfare-officer/settings', 'welfare_officer.settings', ('POST',)),
    ('/api/welfare-officer/status', 'welfare_officer.status', ('GET',)),
    ('/api/xyzz/refresh', 'xyzz.refresh', ('POST',)),
    ('/api/xyzz/run', 'xyzz.run', ('POST',)),
    ('/api/xyzz/settings', 'xyzz.settings', ('POST',)),
    ('/api/xyzz/status', 'xyzz.status', ('GET',)),
    ('/api/zhouzhou/run', 'zhouzhou.run', ('POST',)),
    ('/api/zhouzhou/settings', 'zhouzhou.settings', ('POST',)),
    ('/api/zhouzhou/status', 'zhouzhou.status', ('GET',)),
    ('/assess', 'assess.page', ('GET',)),
    ('/bill26', 'bill26.page', ('GET',)),
    ('/bills', 'bills_page', ('GET',)),
    ('/canvas-lottery', 'canvas_lottery.page', ('GET',)),
    ('/checkin', 'checkin_page', ('GET',)),
    ('/checkin/wechat', 'wechat_checkin.page', ('GET',)),
    ('/cloud-play', 'cloud_play.page', ('GET',)),
    ('/cloud-tasks', 'cloud_tasks.page', ('GET',)),
    ('/cmlive', 'cmlive.page', ('GET',)),
    ('/cmread-yuekan', 'cmread_yuekan.page', ('GET',)),
    ('/coupon-verification/<path:resource>', 'coupon_verification_proxy', ('GET', 'POST')),
    ('/coupons', 'coupons_page', ('GET',)),
    ('/daily-gift', 'daily_gift.page', ('GET',)),
    ('/daily-gold', 'daily_gold.page', ('GET',)),
    ('/diy-activity', 'diy.page', ('GET',)),
    ('/favicon.ico', 'favicon', ('GET',)),
    ('/guandan', 'guandan.page', ('GET',)),
    ('/he-equity', 'he_equity.page', ('GET',)),
    ('/hebao', 'hebao.page', ('GET',)),
    ('/hotline-week', 'hotline_week.page', ('GET',)),
    ('/huashi', 'huashi.page', ('GET',)),
    ('/information', 'bills_page', ('GET',)),
    ('/lingxi', 'lingxi_page', ('GET',)),
    ('/lingxi-kouling', 'lingxi_kouling.page', ('GET',)),
    ('/lingxi/tasks', 'lingxi_tasks_page', ('GET',)),
    ('/login-verification/<path:resource>', 'coupon_verification_proxy', ('GET', 'POST')),
    ('/lucky-three', 'lucky_three.page', ('GET',)),
    ('/member-benefits', 'member_benefits_page', ('GET',)),
    ('/migu-video', 'migu_video.page', ('GET',)),
    ('/mobile-rights', 'mobile_rights_page', ('GET',)),
    ('/monthly-coupon', 'monthly_coupon_page', ('GET',)),
    ('/net-age', 'net_age_page', ('GET',)),
    ('/platforms', 'platforms_page', ('GET',)),
    ('/qwhd-gifts', 'qwhd_gifts.page', ('GET',)),
    ('/seed', 'seed.page', ('GET',)),
    ('/seven-day', 'seven_day.page', ('GET',)),
    ('/star-day', 'star_day_page', ('GET',)),
    ('/static/<path:filename>', 'static', ('GET',)),
    ('/static/account-window.js', 'account_window_bridge', ('GET',)),
    ('/sunday-drama', 'sunday_drama.page', ('GET',)),
    ('/welfare-officer', 'welfare_officer.page', ('GET',)),
    ('/xyzz', 'xyzz.page', ('GET',)),
    ('/zhouzhou', 'zhouzhou.page', ('GET',)),
)
EXPECTED_EXTENSIONS = (
    'access_security',
    'account_automation',
    'app_identity_recover',
    'bill_queries',
    'checkin_beans',
    'checkin_scheduler',
    'checkin_teams',
    'coupon_auto_scheduler',
    'coupon_captcha_app_ids',
    'coupon_notices',
    'coupon_sms_relay',
    'coupon_sms_webhook',
    'coupon_uses',
    'credential_cache',
    'database',
    'feature_control',
    'ledger_queries',
    'lingxi_accounts',
    'lingxi_batch_runner',
    'lingxi_chat_states',
    'lingxi_scheduler',
    'lingxi_token_provider',
    'member_benefits',
    'mobile_rights',
    'monthly_coupon_scheduler',
    'net_age',
    'net_age_surprise_login_restored',
    'net_age_surprise_scheduler',
    'network_settings',
    'partner_logins',
    'platform_manager',
    'recharge_app',
    'regular_executor',
    'services_queries',
    'session_maintenance',
    'sms_forwarder',
    'star_day_scheduler',
    'ui_assets',
    'unified_logins',
    'update_checker',
    'usage_queries',
)


def _cyclomatic_complexity(fn_node: ast.AST) -> int:
    cc = 1
    for node in ast.walk(fn_node):
        if isinstance(
            node,
            (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.With, ast.AsyncWith, ast.IfExp, ast.comprehension),
        ):
            cc += 1
        elif isinstance(node, ast.BoolOp):
            cc += len(node.values) - 1
    return cc


def _find_dead_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding='utf-8'), str(path))
    dead: list[str] = []

    def check_scope(node, scope_name: str):
        imports = []

        def collect(stmts):
            for stmt in stmts:
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    continue
                if isinstance(stmt, ast.Import):
                    for alias in stmt.names:
                        imports.append((stmt.lineno, alias.asname or alias.name.split('.')[0], f'import {alias.name}'))
                elif isinstance(stmt, ast.ImportFrom) and stmt.module != '__future__':
                    for alias in stmt.names:
                        if alias.name != '*':
                            imports.append((stmt.lineno, alias.asname or alias.name, f'from {stmt.module or ""} import {alias.name}'))
                for child in ast.iter_child_nodes(stmt):
                    if isinstance(child, ast.stmt) and not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        collect([child])

        collect(node.body)
        used = {item.id for item in ast.walk(node) if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Load)}
        for lineno, name, desc in imports:
            if name not in used:
                dead.append(f'{path.relative_to(ROOT)}:{lineno} [{scope_name}] {name} ({desc})')
        for child in ast.walk(node):
            if child is not node and isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                check_scope(child, f'{scope_name}.{child.name}')

    check_scope(tree, '<module>')
    return dead


def _module_path(module_name: str) -> Path:
    return ROOT / (module_name.replace('.', '/') + '.py')


class RM27BackendModularizationTests(unittest.TestCase):
    def test_app_py_thin_composition_root_size_and_complexity(self):
        app_path = ROOT / 'app.py'
        source = app_path.read_text(encoding='utf-8')
        line_count = len(source.splitlines())
        self.assertLessEqual(line_count, 250, f'app.py exceeds 250 lines ({line_count})')

        tree = ast.parse(source, str(app_path))
        create_app_fn = next(
            node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'create_app'
        )
        cc = _cyclomatic_complexity(create_app_fn)
        self.assertLessEqual(cc, 40, f'create_app CC exceeds 40 ({cc})')

    def test_exact_flask_contract_parity_url_map_extensions_hooks_and_wsgi_stack(self):
        app = create_app(enable_recharge=True)
        self.addCleanup(stop_runtime_services, app)

        actual_rules = tuple(
            sorted(
                (
                    rule.rule,
                    rule.endpoint,
                    tuple(sorted(m for m in rule.methods if m not in ('HEAD', 'OPTIONS'))),
                )
                for rule in app.url_map.iter_rules()
            )
        )
        self.assertEqual(len(actual_rules), 312)
        self.assertEqual(actual_rules, EXPECTED_URL_RULES)

        actual_extensions = tuple(sorted(app.extensions.keys()))
        self.assertEqual(len(actual_extensions), 41)
        self.assertEqual(actual_extensions, EXPECTED_EXTENSIONS)

        before_hooks = [fn.__name__ for fn in app.before_request_funcs.get(None, ())]
        after_hooks = [fn.__name__ for fn in app.after_request_funcs.get(None, ())]
        self.assertEqual(before_hooks, ['gate_feature', 'protect_vite_metadata', 'local_network_access', 'sms_forwarder_webhook'])
        self.assertEqual(after_hooks, ['headers'])

        # WSGI stack order: AccessGate -> DispatcherMiddleware -> Flask
        self.assertIsInstance(app.wsgi_app, AccessGate)
        self.assertIsInstance(app.wsgi_app.application, DispatcherMiddleware)
        self.assertEqual(app.wsgi_app.application.mounts.get('/recharge'), app.extensions['recharge_app'])

        # On Android, AndroidMobileTokenGate wraps outermost outside AccessGate -> DispatcherMiddleware
        install_mobile_token_gate(app, 'unit-test-mobile-token')
        self.assertIsInstance(app.wsgi_app, AndroidMobileTokenGate)
        self.assertIsInstance(app.wsgi_app.application, AccessGate)
        self.assertIsInstance(app.wsgi_app.application.application, DispatcherMiddleware)

    def test_ast_zero_dead_imports_zero_lazy_helpers_and_no_back_imports_of_app(self):
        checked_paths = [ROOT / 'app.py', *(_module_path(m) for m in NEW_BACKEND_MODULES)]
        dead = []
        for path in checked_paths:
            dead.extend(_find_dead_imports(path))
            tree = ast.parse(path.read_text(encoding='utf-8'), str(path))
            lazy_calls = [
                node.lineno for node in ast.walk(tree)
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ('_s', '_u')
            ]
            self.assertEqual(lazy_calls, [], f'Unexpected _s()/_u() calls in {path.relative_to(ROOT)}: {lazy_calls}')
            lazy_defs = [
                node.lineno for node in ast.walk(tree)
                if isinstance(node, ast.FunctionDef) and node.name in ('_s', '_u')
            ]
            self.assertEqual(lazy_defs, [], f'Unexpected def _s/_u in {path.relative_to(ROOT)}: {lazy_defs}')

            if path.name != 'app.py':
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            self.assertNotEqual(alias.name.split('.')[0], 'app', f'{path.relative_to(ROOT)} imports app')
                    elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                        self.assertNotEqual(node.module.split('.')[0], 'app', f'{path.relative_to(ROOT)} imports from app')

        self.assertEqual(dead, [], 'Unexpected dead imports:\n' + '\n'.join(dead))

    def test_all_new_modules_cold_import_independently_in_fresh_python(self):
        for module_name in NEW_BACKEND_MODULES:
            with self.subTest(module=module_name):
                proc = subprocess.run(
                    [sys.executable, '-c', f'import {module_name}'],
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, f'Cold import failed for {module_name}: {proc.stderr}')

    def test_all_new_modules_covered_by_android_package_whitelist(self):
        build_script = (ROOT / 'build_tools/build_android.py').read_text(encoding='utf-8')
        tree = ast.parse(build_script, 'build_tools/build_android.py')
        packages: tuple[str, ...] = ()
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == 'packages' and isinstance(node.value, ast.Tuple):
                        packages = tuple(
                            elt.value for elt in node.value.elts
                            if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                        )
        self.assertTrue(packages, 'Could not parse packages tuple from build_tools/build_android.py')
        excluded_filenames = {'campus_status.py', 'desktop_browser.py'}
        for module_name in NEW_BACKEND_MODULES:
            rel_path = _module_path(module_name).relative_to(ROOT)
            parent_dir = rel_path.parent.as_posix()
            self.assertIn(parent_dir, packages, f'{rel_path} not in Android package whitelist {packages}')
            self.assertNotIn(rel_path.name, excluded_filenames)
            self.assertNotEqual(parent_dir, 'recharge', f'New module {rel_path} must not live inside recharge/')

    def test_lifecycle_isolated_start_and_stop_ordering(self):
        events = []

        def fail_once():
            events.append('checkin_scheduler_fail')
            raise RuntimeError('simulated shutdown error')

        fake_app = SimpleNamespace(
            extensions={
                'update_checker': SimpleNamespace(start=lambda: events.append('start:update'), shutdown=lambda: events.append('stop:update')),
                'session_maintenance': SimpleNamespace(start=lambda: events.append('start:maint'), stop=lambda: events.append('stop:maint')),
                'lingxi_scheduler': SimpleNamespace(start=lambda: events.append('start:lingxi'), shutdown=lambda: events.append('stop:lingxi')),
                'checkin_scheduler': SimpleNamespace(start=lambda: events.append('start:checkin'), shutdown=fail_once),
                'monthly_coupon_scheduler': SimpleNamespace(start=lambda: events.append('start:monthly'), shutdown=lambda: events.append('stop:monthly')),
                'star_day_scheduler': SimpleNamespace(start=lambda: events.append('start:star'), shutdown=lambda: events.append('stop:star')),
                'net_age_surprise_scheduler': SimpleNamespace(start=lambda: events.append('start:net_age'), shutdown=lambda: events.append('stop:net_age')),
                'platform_manager': SimpleNamespace(start=lambda: events.append('start:platforms'), shutdown=lambda: events.append('stop:platforms')),
                'recharge_app': SimpleNamespace(extensions={'scheduler': SimpleNamespace(start=lambda: events.append('start:recharge'), stop=lambda: events.append('stop:recharge'))}),
                'regular_executor': SimpleNamespace(shutdown=lambda **kw: events.append(('stop:pool', kw))),
                'database': SimpleNamespace(close=lambda: events.append('stop:db')),
            }
        )
        fake_server = SimpleNamespace(close=lambda: events.append('stop:server'))

        start_runtime_services(fake_app)
        self.assertEqual(
            events,
            [
                'start:update', 'start:maint', 'start:lingxi', 'start:checkin',
                'start:monthly', 'start:star', 'start:net_age', 'start:platforms', 'start:recharge',
            ],
        )

        events.clear()
        with self.assertLogs('workspace.lifecycle', level='ERROR') as logs:
            stop_runtime_services(
                fake_app,
                server=fake_server,
                extra_steps=(('extra_lock', lambda: events.append('stop:extra')),),
                label='测试',
            )
        self.assertTrue(any('checkin_scheduler' in msg for msg in logs.output))
        self.assertEqual(
            events,
            [
                'stop:update',
                'stop:maint',
                'stop:lingxi',
                'checkin_scheduler_fail',
                'stop:monthly',
                'stop:star',
                'stop:net_age',
                'stop:platforms',
                'stop:recharge',
                ('stop:pool', {'wait': False, 'cancel_futures': True}),
                'stop:server',
                'stop:db',
                'stop:extra',
            ],
        )


if __name__ == '__main__':
    unittest.main()

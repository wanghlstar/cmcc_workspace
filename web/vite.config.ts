import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';
import { cspNonceDynamicCssPlugin } from './csp-nonce-plugin';

const rootDir = fileURLToPath(new URL('.', import.meta.url));
const includeSandbox = process.env.LINGXI_UI_SANDBOX === '1';

export default defineConfig({
  base: '/static/ui/',
  plugins: [cspNonceDynamicCssPlugin(), react()],
  build: {
    outDir: resolve(rootDir, '../static/ui'),
    emptyOutDir: true,
    manifest: true,
    sourcemap: false,
    rollupOptions: {
      input: {
        ...(includeSandbox
          ? { 'p0-sandbox': resolve(rootDir, 'src/entries/p0-sandbox.tsx') }
          : {}),
        home: resolve(rootDir, 'src/entries/home.tsx'),
        'lingxi-tasks': resolve(rootDir, 'src/entries/lingxi-tasks.tsx'),
        accounts: resolve(rootDir, 'src/entries/accounts.tsx'),
        'account-bridge': resolve(rootDir, 'src/entries/account-bridge.tsx'),
        information: resolve(rootDir, 'src/entries/information.tsx'),
        platforms: resolve(rootDir, 'src/entries/platforms.tsx'),
        'lingxi-chat': resolve(rootDir, 'src/entries/lingxi-chat.tsx'),
        checkin: resolve(rootDir, 'src/entries/checkin.tsx'),
        'monthly-coupon': resolve(rootDir, 'src/entries/monthly-coupon.tsx'),
        'net-age': resolve(rootDir, 'src/entries/net-age.tsx'),
        'star-day': resolve(rootDir, 'src/entries/star-day.tsx'),
        coupons: resolve(rootDir, 'src/entries/coupons.tsx'),
        'mobile-rights': resolve(rootDir, 'src/entries/mobile-rights.tsx'),
        'member-benefits': resolve(rootDir, 'src/entries/member-benefits.tsx'),
        recharge: resolve(rootDir, 'src/entries/recharge.tsx'),
        access: resolve(rootDir, 'src/entries/access.tsx'),
        'feature-disabled': resolve(rootDir, 'src/entries/feature-disabled.tsx'),
        assess: resolve(rootDir, 'src/entries/assess.tsx'),
        seed: resolve(rootDir, 'src/entries/seed.tsx'),
        'diy-activity': resolve(rootDir, 'src/entries/diy.tsx'),
        cmlive: resolve(rootDir, 'src/entries/cmlive.tsx'),
        'he-equity': resolve(rootDir, 'src/entries/he-equity.tsx'),
        kouling: resolve(rootDir, 'src/entries/kouling.tsx'),
        'cloud-tasks': resolve(rootDir, 'src/entries/cloud-tasks.tsx'),
        'daily-gold': resolve(rootDir, 'src/entries/daily-gold.tsx'),
        'welfare-officer': resolve(rootDir, 'src/entries/welfare-officer.tsx'),
        'daily-gift': resolve(rootDir, 'src/entries/daily-gift.tsx'),
        zhouzhou: resolve(rootDir, 'src/entries/zhouzhou.tsx'),
        xyzz: resolve(rootDir, 'src/entries/xyzz.tsx'),
        huashi: resolve(rootDir, 'src/entries/huashi.tsx'),
        'lucky-three': resolve(rootDir, 'src/entries/lucky-three.tsx'),
        'bill26': resolve(rootDir, 'src/entries/bill26.tsx'),
        'canvas-lottery': resolve(rootDir, 'src/entries/canvas-lottery.tsx'),
        'cloud-play': resolve(rootDir, 'src/entries/cloud-play.tsx'),
        'cmread-yuekan': resolve(rootDir, 'src/entries/cmread-yuekan.tsx'),
        'guandan': resolve(rootDir, 'src/entries/guandan.tsx'),
        'hebao': resolve(rootDir, 'src/entries/hebao.tsx'),
        'hotline-week': resolve(rootDir, 'src/entries/hotline-week.tsx'),
        'migu-video': resolve(rootDir, 'src/entries/migu-video.tsx'),
        'qwhd-gifts': resolve(rootDir, 'src/entries/qwhd-gifts.tsx'),
      },
      output: {
        manualChunks(id) {
          const mod = id.replace(/\\/g, '/');
          if (
            mod.includes('/node_modules/react/')
            || mod.includes('/node_modules/react-dom/')
            || mod.includes('/node_modules/scheduler/')
          ) {
            return 'vendor-react';
          }
          if (
            mod.includes('/node_modules/@ant-design/icons/')
            || mod.includes('/node_modules/@ant-design/icons-svg/')
          ) {
            return 'vendor-icons';
          }
          if (
            mod.includes('/node_modules/@ant-design/cssinjs')
            || mod.includes('/node_modules/@emotion/')
            || mod.includes('/node_modules/stylis/')
          ) {
            return 'vendor-cssinjs';
          }
          if (
            mod.includes('/node_modules/@rc-component/table/')
            || mod.includes('/node_modules/rc-table/')
            || (mod.includes('/node_modules/antd/es/table/')
              && !mod.includes('TableMeasureRowContext'))
          ) {
            return 'vendor-table';
          }
          if (
            mod.includes('/node_modules/@rc-component/')
            || mod.includes('/node_modules/rc-')
            || mod.includes('/node_modules/@ant-design/fast-color/')
            || mod.includes('/node_modules/@ant-design/colors/')
            || mod.includes('/node_modules/@babel/runtime/')
            || mod.includes('/node_modules/clsx/')
            || mod.includes('/node_modules/classnames/')
            || mod.includes('/node_modules/react-is/')
            || mod.includes('/node_modules/is-mobile/')
          ) {
            return 'vendor-rc';
          }
          if (
            mod.includes('/node_modules/antd/')
            || mod.includes('/node_modules/@ant-design/')
          ) {
            return 'vendor-antd';
          }
          if (mod.includes('/src/core/events')) {
            return 'workspace-events';
          }
          if (
            mod.includes('/src/core/providers')
            || mod.includes('/src/core/theme.ts')
          ) {
            return 'workspace-providers';
          }
          if (mod.includes('/src/core/')) {
            return 'workspace-core';
          }
          if (mod.includes('/src/shell/')) {
            return 'workspace-shell';
          }
          return undefined;
        },
      },
    },
  },
});

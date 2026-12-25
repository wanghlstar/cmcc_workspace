import { makeLegacyActivityPage } from '../pages/legacy/LegacyActivityRoutes';
import { mountWorkspaceApp } from '../shell/WorkspaceApp';

export const QwhdGiftsPage = makeLegacyActivityPage({ title: "QWHD 活动好礼", path: "/qwhd-gifts" });

mountWorkspaceApp("qwhd-gifts", QwhdGiftsPage);

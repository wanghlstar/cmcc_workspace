import { makeLegacyActivityPage } from '../pages/legacy/LegacyActivityRoutes';
import { mountWorkspaceApp } from '../shell/WorkspaceApp';

export const HotlineWeekPage = makeLegacyActivityPage({ title: "热线七日礼", path: "/hotline-week" });

mountWorkspaceApp("hotline-week", HotlineWeekPage);

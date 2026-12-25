import { makeLegacyActivityPage } from '../pages/legacy/LegacyActivityRoutes';
import { mountWorkspaceApp } from '../shell/WorkspaceApp';

export const GuandanPage = makeLegacyActivityPage({ title: "全民掼蛋挑战赛", path: "/guandan" });

mountWorkspaceApp("guandan", GuandanPage);

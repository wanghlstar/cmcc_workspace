import { makeLegacyActivityPage } from '../pages/legacy/LegacyActivityRoutes';
import { mountWorkspaceApp } from '../shell/WorkspaceApp';

export const Bill26Page = makeLegacyActivityPage({ title: "年度通信人设", path: "/bill26" });

mountWorkspaceApp("bill26", Bill26Page);

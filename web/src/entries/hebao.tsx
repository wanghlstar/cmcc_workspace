import { makeLegacyActivityPage } from '../pages/legacy/LegacyActivityRoutes';
import { mountWorkspaceApp } from '../shell/WorkspaceApp';

export const HebaoPage = makeLegacyActivityPage({ title: "和包活动", path: "/hebao" });

mountWorkspaceApp("hebao", HebaoPage);

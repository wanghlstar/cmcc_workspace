import { makeLegacyActivityPage } from '../pages/legacy/LegacyActivityRoutes';
import { mountWorkspaceApp } from '../shell/WorkspaceApp';

export const CmreadYuekanPage = makeLegacyActivityPage({ title: "咪咕悦看随行", path: "/cmread-yuekan" });

mountWorkspaceApp("cmread-yuekan", CmreadYuekanPage);

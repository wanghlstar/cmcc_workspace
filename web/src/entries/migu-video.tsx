import { makeLegacyActivityPage } from '../pages/legacy/LegacyActivityRoutes';
import { mountWorkspaceApp } from '../shell/WorkspaceApp';

export const MiguVideoPage = makeLegacyActivityPage({ title: "咪咕视频冰雪绽FUN", path: "/migu-video" });

mountWorkspaceApp("migu-video", MiguVideoPage);

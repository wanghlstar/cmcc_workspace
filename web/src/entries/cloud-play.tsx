import { makeLegacyActivityPage } from '../pages/legacy/LegacyActivityRoutes';
import { mountWorkspaceApp } from '../shell/WorkspaceApp';

export const CloudPlayPage = makeLegacyActivityPage({ title: "移动云盘·趣玩AI与会员宠爱礼", path: "/cloud-play" });

mountWorkspaceApp("cloud-play", CloudPlayPage);

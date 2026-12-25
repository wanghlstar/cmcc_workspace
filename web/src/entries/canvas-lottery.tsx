import { makeLegacyActivityPage } from '../pages/legacy/LegacyActivityRoutes';
import { mountWorkspaceApp } from '../shell/WorkspaceApp';

export const CanvasLotteryPage = makeLegacyActivityPage({ title: "画布抽奖", path: "/canvas-lottery" });

mountWorkspaceApp("canvas-lottery", CanvasLotteryPage);

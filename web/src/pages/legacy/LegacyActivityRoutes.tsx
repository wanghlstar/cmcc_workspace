import { LegacyActivityPage } from '../../components/LegacyActivityPage';

export interface LegacyActivityRoute {
  title: string;
  path: string;
}

export function makeLegacyActivityPage(route: LegacyActivityRoute) {
  return function LegacyActivityRoutePage() {
    return <LegacyActivityPage title={route.title} path={route.path} />;
  };
}

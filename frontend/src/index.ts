import type { DocsPlugin } from '@docs/plugin-sdk';

import { ActivatePage } from './ActivatePage';
import { DeepLinkPage } from './DeepLinkPage';
import { ErrorPage } from './ErrorPage';
import { WaitingPage } from './WaitingPage';

export { ActivatePage } from './ActivatePage';
export { ErrorPage } from './ErrorPage';
export { WaitingPage } from './WaitingPage';

/**
 * The frontend plugin of the LTI application: the pages Docs shows at
 * ``/apps/lti/<page>/`` when the backend installs the application.
 */
const plugin: DocsPlugin = {
  pages: {
    'deep-link': DeepLinkPage,
    activate: ActivatePage,
    waiting: WaitingPage,
    error: ErrorPage,
  },
};

export default plugin;

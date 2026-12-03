/**
 * LTI-specific frontend configuration.
 *
 * Everything is conditional on the backend showing the `lti` feature in its
 * config (the plugin page of Docs checks it); the pages 404 otherwise.
 */

import { baseApiUrl } from '@docs/plugin-sdk';

/** API base for the LTI-specific endpoints (deep linking). */
export const LTI_API_URL = `${baseApiUrl()}lti/`;

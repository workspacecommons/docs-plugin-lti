/**
 * Playwright config for the LTI end-to-end tests.
 *
 * The specs live in this repository (``e2e/specs``) but run with the tooling
 * of the Docs checkout (``$DOCS_DIR``): its Playwright install, auth setup and
 * helpers. Run it through ``make e2e``, which starts the stack and generates
 * the ``tsconfig.json`` this file sits next to.
 */
import path from 'path';

const docsE2e = process.env.DOCS_E2E_DIR;
if (!docsE2e) {
  throw new Error('DOCS_E2E_DIR is not set: run the tests with `make e2e`.');
}

// eslint-disable-next-line @typescript-eslint/no-require-imports
const base = require(path.join(docsE2e, 'playwright.config')).default;

// All the projects stay: the auth setup of Docs signs in with each browser,
// and `make e2e` runs the tests with the chromium one only.
export default {
  ...base,
  testDir: path.join(__dirname, 'specs'),
  outputDir: path.join(docsE2e, 'test-results'),
  reporter: [
    ['html', { outputFolder: path.join(docsE2e, 'report'), open: 'never' }],
    ['list', { printSteps: true }],
  ],
  webServer: undefined,
  globalSetup: path.join(docsE2e, '__tests__/app-impress/auth.setup'),
};

import { createRequire } from 'module';
import path from 'path';
import { fileURLToPath } from 'url';

// The lint tooling of the plugin resolves against a sibling Docs checkout located
// by DOCS_DIR (default "../../docs"), exactly like vitest.config.ts. Docs' ESLint
// plugin (which brings the "docs/next" config) lives only in Docs' hoisted
// workspace node_modules, so it and @eslint/config-helpers are resolved from there
// with a require rooted on the Docs frontend workspace. Requiring them explicitly
// (rather than by ambient node_modules lookup) keeps this working whether the
// plugin runs from its own checkout or from within Docs, and
// lets us turn a missing Docs install into a clear message instead of a raw "module
// not found" error (or a silently empty lint run).
//
// Docs' prettier settings also live only in Docs (src/frontend/.prettierrc.js); when
// linting a standalone checkout that file is not on the linted files' ancestor path,
// so prettier would fall back to its defaults. The same settings are therefore loaded
// from Docs and passed to the prettier/prettier rule, keeping the lint result
// identical to linting inside the Docs workspace.
const here = path.dirname(fileURLToPath(import.meta.url));
const docsDir = process.env.DOCS_DIR
  ? path.resolve(process.env.DOCS_DIR)
  : path.resolve(here, '..', '..', 'docs');
const docsFrontendDir = path.join(docsDir, 'src/frontend');
const impressDir = path.join(docsFrontendDir, 'apps/impress');

// Rooted on Docs' frontend workspace so requires resolve from its hoisted
// node_modules (the plugin never installs its own copies).
const docsRequire = createRequire(path.join(docsFrontendDir, 'package.json'));

let defineConfig;
let docsPlugin;
let prettierOptions;
try {
  ({ defineConfig } = docsRequire('@eslint/config-helpers'));
  docsPlugin = docsRequire('eslint-plugin-docs');
  prettierOptions = docsRequire(path.join(docsFrontendDir, '.prettierrc.js'));
} catch (error) {
  if (error && error.code === 'MODULE_NOT_FOUND') {
    throw new Error(
      `[docs-plugin-lti] Could not resolve the Docs workspace dependencies ` +
        `("eslint-plugin-docs", "@eslint/config-helpers").\n` +
        `The plugin's lint tooling runs on Docs' hoisted node_modules, so Docs ` +
        `("${docsDir}") must be found and installed first:\n` +
        `  1. run frontend/scripts/link-docs.sh to verify DOCS_DIR (or set DOCS_DIR to the right Docs checkout)\n` +
        `  2. run "yarn install" in ${docsFrontendDir}\n` +
        `See CONTRIBUTING.md for details.`,
      { cause: error },
    );
  }
  throw error;
}

export default defineConfig([
  {
    plugins: {
      docs: docsPlugin,
    },
    extends: ['docs/next'],
    rules: {
      'prettier/prettier': ['error', prettierOptions],
    },
    settings: {
      next: {
        rootDir: impressDir,
      },
    },
  },
]);

/// <reference types="vitest" />
import path from 'path';

import { defineConfig, mergeConfig } from 'vitest/config';

// The tests of the plugin run in the environment of the tests of Docs: a sibling
// checkout located by DOCS_DIR (default "../../docs"). The Docs application Vitest
// config is merged unchanged so the plugin runs against Docs' React tree, its test
// plugins and its tsconfigPaths/svg-mock aliases, and only the setup file is
// overridden to point back into the same Docs checkout.
//
// The Docs config module is imported statically from the default sibling
// "../../docs" checkout: TypeScript config modules cannot be imported at runtime with
// their "__dirname" preserved, so the path cannot be computed from DOCS_DIR the way
// the setup file's is. When DOCS_DIR is overridden it still drives the setup file
// and the filesystem allow-list below.
import impressConfig from '../../docs/src/frontend/apps/impress/vitest.config';

const docsDir = process.env.DOCS_DIR
  ? path.resolve(process.env.DOCS_DIR)
  : path.resolve(__dirname, '..', '..', 'docs');
const impressDir = path.join(docsDir, 'src/frontend/apps/impress');

export default mergeConfig(
  impressConfig,
  defineConfig({
    test: {
      setupFiles: path.resolve(impressDir, 'vitest.setup.ts'),
    },
    server: {
      fs: {
        // The setup file and the Docs sources it pulls live outside the plugin's
        // root, so Vite must be allowed to read the Docs checkout.
        allow: [docsDir],
      },
    },
  }),
);

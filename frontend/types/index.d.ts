// Declaration of the only export Docs reads: the default export is the plugin.
// Written by hand because the sources are type-checked against the
// configuration of Docs (tsconfig.docs.json), which a pack must not need.
import type { DocsPlugin } from '@docs/plugin-sdk';

declare const plugin: DocsPlugin;
export default plugin;

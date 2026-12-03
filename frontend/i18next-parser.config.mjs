// The plugin ships a flat "<English key>: <translation>" map per language
// (locales/<language>.json), which Docs reads through the plugin's
// translations field. The parser must therefore write plain values (no
// customValueTemplate, which Docs only uses for Crowdin) and treat each
// English UI string as an atomic key.
//
// Some keys are only reached through a translation-key map (the error
// reasons and the deep-link action labels), which the parser cannot see as
// string literals; keepRemoved keeps them in the files across runs.
export default {
  output: 'locales/$LOCALE.json',
  input: ['src/**/*.{ts,tsx}'],
  locales: ['fr', 'de'],
  keepRemoved: true,
  keySeparator: false,
  nsSeparator: false,
  namespaceSeparator: false,
};

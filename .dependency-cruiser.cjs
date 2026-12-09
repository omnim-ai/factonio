// Desktop architecture gate (`bun run desktop:arch`): an acyclic, strictly downward layered
// src/desktop/ graph whose pure/ layer holds I/O-, React-, DOM- and SDK-free presentation helpers.
//
//   index.tsx -> views/ -> components/ -> api/ -> pure/ | styles/ | types/
//
// Host externals (react, @hermes/plugin-sdk) enter as runtime values only through api/; every
// other layer may import them as types only. React is checked here; @hermes/plugin-sdk is an
// ambient `declare module` depcruise cannot resolve, so tools/desktop/desktop-sdk-imports.ts (run by the
// same `desktop:arch` gate) enforces its rules on the AST. src/desktop/pure/*.test.ts are verification code:
// they may import bun:test, fast-check and pure/ | types/, and nothing production imports them.
// src/desktop/test/ is verification-only too: the Bun render harness and rendered suites may import
// any src/desktop/ module (index.tsx included), bun:test and host-external types; nothing production imports it.
/** @type {import('dependency-cruiser').IConfiguration} */

const PURE = '^src/desktop/pure/';
const TEST = '^src/desktop/pure/[^/]+\\.test\\.ts$';
const UI_TEST = '^src/desktop/test/';
const HOST_EXTERNAL = '^(react|react/jsx-runtime|@hermes/plugin-sdk)$|^node_modules/(@types/react|react)/';

/** Production files of a layer may import only the listed src/desktop/ layers. */
function layer(name, from, allowed) {
  return {
    name,
    severity: 'error',
    comment: `${from} may import only ${allowed.join(' | ')} (strict downward layering).`,
    from: { path: `^src/desktop/${from}`, pathNot: TEST },
    to: {
      pathNot: [`^src/desktop/(${allowed.join('|')})/`, HOST_EXTERNAL],
    },
  };
}

module.exports = {
  forbidden: [
    {
      name: 'no-circular',
      severity: 'error',
      comment: 'src/desktop/ is a DAG: no import cycles.',
      from: { path: '^src/desktop/' },
      to: { circular: true },
    },
    {
      name: 'pure-core-isolation',
      severity: 'error',
      comment: 'src/desktop/pure/ imports only pure/ and types/: no React, DOM, SDK, Node builtins or I/O.',
      from: { path: PURE, pathNot: TEST },
      to: { pathNot: '^src/desktop/(pure|types)/' },
    },
    {
      name: 'pure-tests-isolation',
      severity: 'error',
      comment: 'src/desktop/pure/*.test.ts import only bun:test, fast-check, pure/ and types/.',
      from: { path: TEST },
      to: { pathNot: ['^src/desktop/(pure|types)/', '^bun:test$', '^node_modules/fast-check/'] },
    },
    {
      name: 'ui-tests-isolation',
      severity: 'error',
      comment: 'src/desktop/test/ imports only src/desktop/, bun:test and the host externals it mocks.',
      from: { path: UI_TEST },
      to: { pathNot: ['^src/desktop/', '^bun:test$', HOST_EXTERNAL] },
    },
    {
      name: 'no-production-imports-of-ui-test',
      severity: 'error',
      comment: 'src/desktop/test/ never ships: no production module imports it.',
      from: { pathNot: UI_TEST },
      to: { path: UI_TEST },
    },
    {
      name: 'no-production-imports-of-tests',
      severity: 'error',
      comment: 'Tests never ship: nothing imports a *.test.ts module.',
      from: {},
      to: { path: '\\.test\\.tsx?$' },
    },
    layer('types-layer', 'types/', ['types']),
    layer('styles-layer', 'styles/', ['styles', 'types']),
    layer('api-layer', 'api/', ['api', 'pure', 'types']),
    layer('components-layer', 'components/', ['components', 'api', 'pure', 'styles', 'types']),
    layer('views-layer', 'views/', ['views', 'components', 'api', 'pure', 'styles', 'types']),
    {
      name: 'index-entry-only',
      severity: 'error',
      comment: 'src/desktop/index.tsx is the only entry point; nothing but src/desktop/test/ imports it.',
      from: { pathNot: UI_TEST },
      to: { path: '^src/desktop/index\\.tsx$' },
    },
    {
      // React resolves to @types/react, so depcruise sees type-only imports; the unresolvable
      // @hermes/plugin-sdk twin of this rule is tools/desktop/desktop-sdk-imports.ts.
      name: 'react-runtime-only-in-api',
      severity: 'error',
      comment: 'React hooks enter only through src/desktop/api/; other layers import react as types only.',
      from: { path: '^src/desktop/', pathNot: ['^src/desktop/api/', UI_TEST] },
      to: { path: '^react(/jsx-runtime)?$|^node_modules/(@types/react|react)/', dependencyTypesNot: ['type-only'] },
    },
    {
      name: 'stay-in-src-desktop',
      severity: 'error',
      comment: 'src/desktop/ imports nothing outside src/desktop/ except the host externals (and bun:test / fast-check in pure tests).',
      from: { path: '^src/desktop/', pathNot: [TEST, UI_TEST] },
      to: { pathNot: ['^src/desktop/', HOST_EXTERNAL] },
    },
  ],
  options: {
    doNotFollow: { path: 'node_modules' },
    // Staged runs link node_modules/ out of tree; keep its in-stage path for the rules above.
    preserveSymlinks: true,
    exclude: { path: '^(desktop|\\.stryker-tmp)/' },
    tsPreCompilationDeps: true,
    tsConfig: { fileName: 'tsconfig.json' },
    enhancedResolveOptions: {
      exportsFields: ['exports'],
      conditionNames: ['import', 'require', 'node', 'default', 'types'],
      extensions: ['.ts', '.tsx', '.d.ts', '.js', '.mjs', '.cjs'],
    },
  },
};

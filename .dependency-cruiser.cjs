// Desktop architecture gate (`bun run desktop:arch`): an acyclic, strictly downward layered
// desktop-src/ graph with an I/O-, React-, DOM- and SDK-free pure core.
//
//   index.tsx -> views/ -> components/ -> api/ -> pure/ | styles/ | types/
//
// Host externals (react, @hermes/plugin-sdk) enter as runtime values only through api/; every
// other layer may import them as types only. React is checked here; @hermes/plugin-sdk is an
// ambient `declare module` depcruise cannot resolve, so scripts/desktop-sdk-imports.ts (run by the
// same `desktop:arch` gate) enforces its rules on the AST. desktop-src/pure/*.test.ts are verification code:
// they may import bun:test, fast-check and pure/ | types/, and nothing production imports them.
/** @type {import('dependency-cruiser').IConfiguration} */

const PURE = '^desktop-src/pure/';
const TEST = '^desktop-src/pure/[^/]+\\.test\\.ts$';
const HOST_EXTERNAL = '^(react|react/jsx-runtime|@hermes/plugin-sdk)$|^node_modules/(@types/react|react)/';

/** Production files of a layer may import only the listed desktop-src/ layers. */
function layer(name, from, allowed) {
  return {
    name,
    severity: 'error',
    comment: `${from} may import only ${allowed.join(' | ')} (strict downward layering).`,
    from: { path: `^desktop-src/${from}`, pathNot: TEST },
    to: {
      pathNot: [`^desktop-src/(${allowed.join('|')})/`, HOST_EXTERNAL],
    },
  };
}

module.exports = {
  forbidden: [
    {
      name: 'no-circular',
      severity: 'error',
      comment: 'desktop-src/ is a DAG: no import cycles.',
      from: { path: '^desktop-src/' },
      to: { circular: true },
    },
    {
      name: 'pure-core-isolation',
      severity: 'error',
      comment: 'desktop-src/pure/ imports only pure/ and types/: no React, DOM, SDK, Node builtins or I/O.',
      from: { path: PURE, pathNot: TEST },
      to: { pathNot: '^desktop-src/(pure|types)/' },
    },
    {
      name: 'pure-tests-isolation',
      severity: 'error',
      comment: 'desktop-src/pure/*.test.ts import only bun:test, fast-check, pure/ and types/.',
      from: { path: TEST },
      to: { pathNot: ['^desktop-src/(pure|types)/', '^bun:test$', '^node_modules/fast-check/'] },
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
      comment: 'desktop-src/index.tsx is the only entry point; nothing imports it.',
      from: {},
      to: { path: '^desktop-src/index\\.tsx$' },
    },
    {
      // React resolves to @types/react, so depcruise sees type-only imports; the unresolvable
      // @hermes/plugin-sdk twin of this rule is scripts/desktop-sdk-imports.ts.
      name: 'react-runtime-only-in-api',
      severity: 'error',
      comment: 'React hooks enter only through desktop-src/api/; other layers import react as types only.',
      from: { path: '^desktop-src/', pathNot: '^desktop-src/api/' },
      to: { path: '^react(/jsx-runtime)?$|^node_modules/(@types/react|react)/', dependencyTypesNot: ['type-only'] },
    },
    {
      name: 'stay-in-desktop-src',
      severity: 'error',
      comment: 'desktop-src/ imports nothing outside desktop-src/ except the host externals (and bun:test / fast-check in pure tests).',
      from: { path: '^desktop-src/', pathNot: TEST },
      to: { pathNot: ['^desktop-src/', HOST_EXTERNAL] },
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

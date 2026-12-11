// Desktop mutation gate (`bun run desktop:mutation`): Stryker mutates the pure core and the
// deterministic `bun test` suite in src/desktop/pure/ must kill >= 80% of the mutants.
// tools/desktop/desktop-gate.ts narrows `mutate` to the changed line ranges (`path:start-end`) of
// modified pure files plus whole added / renamed / untracked ones (or all with --all) and
// always runs Stryker in an out-of-tree staging copy, so `.stryker-tmp/` and reports never
// land in the checkout.
/** @type {import('@stryker-mutator/api/core').PartialStrykerOptions} */
export default {
  mutate: ['src/desktop/pure/*.ts', '!src/desktop/pure/*.test.ts'],
  testRunner: 'command',
  // `--bail`: a mutant is killed by its first failing test, so the rest of the suite is skipped (same verdict, ~3x faster).
  commandRunner: { command: 'bun test --bail src/desktop/pure' },
  coverageAnalysis: 'off',
  thresholds: { high: 90, low: 80, break: 80 },
  reporters: ['clear-text', 'json'],
  jsonReporter: { fileName: 'reports/mutation/mutation.json' },
  tempDirName: '.stryker-tmp',
  cleanTempDir: 'always',
  // '/tsconfig.json': Stryker's TSConfigPreprocessor calls ts.parseConfigFileTextToJson, which TypeScript 7 removed.
  ignorePatterns: ['/node_modules', '/desktop', '/reports', '/.stryker-tmp', '/tsconfig.json'],
  timeoutMS: 20000,
  logLevel: 'warn',
};

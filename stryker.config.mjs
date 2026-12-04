// Desktop mutation gate (`bun run desktop:mutation`): Stryker mutates the pure core and the
// deterministic `bun test` suite in desktop-src/pure/ must kill >= 80% of the mutants.
// scripts/desktop-gate.ts narrows `mutate` to the changed line ranges (`path:start-end`) of
// modified pure files plus whole added / renamed / untracked ones (or all with --all) and
// always runs Stryker in an out-of-tree staging copy, so `.stryker-tmp/` and reports never
// land in the checkout.
/** @type {import('@stryker-mutator/api/core').PartialStrykerOptions} */
export default {
  mutate: ['desktop-src/pure/*.ts', '!desktop-src/pure/*.test.ts'],
  testRunner: 'command',
  // `--bail`: a mutant is killed by its first failing test, so the rest of the suite is skipped (same verdict, ~3x faster).
  commandRunner: { command: 'bun test --bail desktop-src/pure' },
  coverageAnalysis: 'off',
  thresholds: { high: 90, low: 80, break: 80 },
  reporters: ['clear-text', 'json'],
  jsonReporter: { fileName: 'reports/mutation/mutation.json' },
  tempDirName: '.stryker-tmp',
  cleanTempDir: 'always',
  ignorePatterns: ['/node_modules', '/desktop', '/reports', '/.stryker-tmp'],
  timeoutMS: 20000,
  logLevel: 'warn',
};

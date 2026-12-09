/** Factonio starter dependency-cruiser rules (`architecture-js`); move to a root config to adopt and extend. */
module.exports = {
  forbidden: [
    {
      name: "no-circular",
      severity: "error",
      comment: "Circular dependencies make modules impossible to reason about, test or split independently.",
      from: {},
      to: { circular: true },
    },
    {
      name: "not-to-unresolvable",
      severity: "error",
      comment: "Imports must resolve to a file or an installed package.",
      from: {},
      to: { couldNotResolve: true },
    },
    {
      name: "no-orphans",
      severity: "warn",
      comment: "Modules nothing imports are often dead code; config and declaration files are exempt.",
      from: {
        orphan: true,
        pathNot: ["(^|/)\\.[^/]+\\.(?:c|m)?(?:js|ts)$", "\\.d\\.(?:c|m)?ts$", "(^|/)tsconfig\\.json$",
                  "(^|/)(?:babel|webpack|vite|vitest|jest|eslint|prettier)\\.config\\.(?:c|m)?(?:js|ts)$"],
      },
      to: {},
    },
  ],
  options: {
    doNotFollow: { path: "node_modules" },
    exclude: { path: "(^|/)(?:build|dist|coverage)/" },
    tsPreCompilationDeps: true,
  },
};

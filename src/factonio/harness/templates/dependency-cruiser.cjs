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
    // Layer isolation (uncomment and adapt paths): a lower layer never imports a higher one.
    // {
    //   name: "layers-domain-not-to-app",
    //   severity: "error",
    //   comment: "The domain layer must not depend on application, UI or infrastructure code.",
    //   from: { path: "^src/domain/" },
    //   to: { path: "^src/(?:app|ui|infra)/" },
    // },
    // {
    //   name: "layers-app-not-to-ui",
    //   severity: "error",
    //   comment: "Application services must not depend on the UI layer.",
    //   from: { path: "^src/app/" },
    //   to: { path: "^src/ui/" },
    // },
    // Pure core (uncomment and adapt paths): core modules stay free of I/O so they are testable without mocks.
    // {
    //   name: "pure-core-no-io",
    //   severity: "error",
    //   comment: "Pure core modules must not import I/O; inject adapters from the shell instead.",
    //   from: { path: "^src/core/" },
    //   to: { dependencyTypes: ["core"], path: "^(?:node:)?(?:fs|net|http|https|child_process|dgram|dns)(?:/|$)" },
    // },
    // {
    //   name: "pure-core-no-shell",
    //   severity: "error",
    //   comment: "Pure core modules must not import adapters (HTTP, DB, CLI) or third-party I/O clients.",
    //   from: { path: "^src/core/" },
    //   to: { pathNot: "^src/core/", dependencyTypesNot: ["type-only"] },
    // },
  ],
  options: {
    doNotFollow: { path: "node_modules" },
    exclude: { path: "(^|/)(?:build|dist|coverage)/" },
    tsPreCompilationDeps: true,
  },
};

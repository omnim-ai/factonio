// Loose types for the initial typed port of the Desktop plugin.

/**
 * Untyped JSON from the plugin's own REST backend (`ctx.rest`) and the loosely-shaped records the
 * UI derives from it. Every consumer normalises fields defensively at runtime (`typeof` /
 * `Array.isArray` guards, `|| {}` fallbacks), which is the contract this alias documents; the
 * layered decomposition replaces it with typed domain interfaces.
 */
// oxlint-disable-next-line typescript/no-explicit-any -- untyped wire JSON boundary (see above)
export type Wire = any;

/** A UI callback prop; its arguments come from the same wire records. */
export type Handler = (...args: Wire[]) => unknown;

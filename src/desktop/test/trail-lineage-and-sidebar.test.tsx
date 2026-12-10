// The harness useMemo semantics. Ported from the tests/test_desktop_plugin.py SMOKE harness.
import { describe, expect, test } from 'bun:test'
import { Hooks } from './harness'

describe('useMemo semantics', () => {
  test('the harness Hooks.useMemo matches React dependency semantics', () => {
    const memoRunsFor = (depsSeq: ReadonlyArray<readonly unknown[] | undefined>) => {
      const h = new Hooks()
      let runs = 0
      for (const deps of depsSeq) {
        const prev = h.enter('probe')
        h.useMemo(() => ++runs, deps)
        h.leave(prev)
      }
      return runs
    }
    const obj = {}
    expect({
      sameDeps: memoRunsFor([[1, 'a'], [1, 'a'], [1, 'a']]),
      nan: memoRunsFor([[NaN], [NaN]]),
      signedZero: memoRunsFor([[0], [-0]]),
      noDeps: memoRunsFor([undefined, undefined, undefined]),
      lengthChange: memoRunsFor([[1], [1, 2]]),
      emptyDeps: memoRunsFor([[], [], []]),
      sameObject: memoRunsFor([[obj], [obj]]),
      freshObject: memoRunsFor([[{}], [{}]]),
    }).toEqual({ sameDeps: 1, nan: 1, signedZero: 2, noDeps: 3, lengthChange: 2, emptyDeps: 1, sameObject: 1, freshObject: 2 })
  })
})

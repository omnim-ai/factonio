
import type { HostNode } from './harness'

function propStrings(props: Record<string, unknown>, out: string[]): void {
  for (const [k, v] of Object.entries(props)) {
    if (k === 'children') strings(v, out)
    else if (typeof v === 'string' || typeof v === 'number') out.push(`${k}=${String(v)}`)
  }
}

/** Every string a DOM serializer would emit: text nodes and `name=value` attributes. */
function strings(node: unknown, out: string[] = []): string[] {
  if (Array.isArray(node)) for (const n of node) strings(n, out)
  else if (typeof node === 'object' && node !== null) propStrings((node as HostNode).props, out)
  else if (node !== null && node !== undefined && typeof node !== 'boolean') out.push(String(node))
  return out
}

// Lower Oxc expressions to the same small tree as Python. Keep literals distinct from references.
import { parseSync } from 'oxc-parser';

for (const [file, source] of Object.entries(await Bun.stdin.json())) {
  const { program, errors } = parseSync(file, source);
  if (errors.length) throw Error(`${file}: ${errors[0].message}`);
  const starts = [0];
  for (const match of source.matchAll(/\n/g)) starts.push(match.index + 1);
  function lower(n, binding) {
    const node = (op, name, ...args) => [op, name ?? '', starts.findLastIndex(i => i <= n.start) + 1, args.filter(Boolean).map(a => lower(a))];
    const field = p => p?.name ?? p?.value;
    switch (n.type) {
      case 'Identifier': return node('ref', n.name);
      case 'Literal': return node('literal', n.raw);
      case 'MemberExpression': return node('field', field(n.property), n.object, n.computed && n.property);
      case 'NewExpression': case 'CallExpression': return node('call', n.callee.name ?? field(n.callee.property), n.callee.object, ...n.arguments);
      case 'VariableDeclarator': case 'AssignmentExpression': {
        const v = n.init ?? n.right, target = n.id ?? n.left;
        if (v && ['ArrowFunctionExpression', 'FunctionExpression'].includes(v.type)) return lower(v, target.name);
        return node('set', target.name ?? field(target.property), v);
      }
      case 'FunctionExpression': case 'FunctionDeclaration': case 'ArrowFunctionExpression':
        return node('function', binding ?? n.id?.name ?? '<callback>', nodeParams(n), n.expression ? {type:'ReturnStatement', argument:n.body, start:n.start} : n.body);
      case 'BinaryExpression': return node('binary', n.operator, n.left, n.right);
      case 'ReturnStatement': return node('return', '', n.argument);
      case 'ConditionalExpression': case 'IfStatement': return node('if', '', n.test, n.consequent, n.alternate);
      case 'Property': return node('set', field(n.key), n.value);
      default: return node(n.type, '', ...Object.values(n).flat().filter(v => v?.type && typeof v.type === 'string'));
    }
  }
  function nodeParams(n) { return {type:'params', start:n.start, params:n.params}; }
  console.log(JSON.stringify([file, lower(program)]));
}

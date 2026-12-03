// Hook mínimo para resolver `import { DurableObject } from 'cloudflare:workers'` em testes Node.js locais.
export async function resolve(specifier, context, nextResolve) {
  if (specifier === 'cloudflare:workers') {
    return {
      shortCircuit: true,
      url: 'data:text/javascript,export class DurableObject { constructor(ctx, env) { this.ctx = ctx; this.env = env; } }',
    };
  }
  return nextResolve(specifier, context);
}

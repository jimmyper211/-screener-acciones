// Utilidades compartidas. El token de GitHub vive SOLO aquí (secreto de Cloudflare), nunca llega al navegador.
export const WORKFLOW = 'screener-semanal.yml';

export function gh(env, path, init = {}) {
  return fetch(`https://api.github.com/repos/${env.GITHUB_REPO}${path}`, {
    ...init,
    headers: {
      'Authorization': `Bearer ${env.GITHUB_TOKEN}`,
      'Accept': 'application/vnd.github+json',
      'X-GitHub-Api-Version': '2022-11-28',
      'User-Agent': 'screener-app',
      ...(init.headers || {}),
    },
  });
}

export function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status, headers: {'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store'},
  });
}

// Doble cerrojo: Cloudflare Access ya bloquea a quien no está autorizado; aquí se comprueba otra vez.
export function usuario(request, env) {
  const email = request.headers.get('Cf-Access-Authenticated-User-Email');
  if (email) return email;
  return env.ALLOW_WITHOUT_ACCESS === 'true' ? 'local' : null;
}

export async function ultimaEjecucion(env) {
  const r = await gh(env, `/actions/workflows/${WORKFLOW}/runs?per_page=1`);
  if (!r.ok) throw new Error(`GitHub ${r.status}`);
  const run = (await r.json()).workflow_runs?.[0];
  if (!run) return null;
  return {
    estado: run.status,                 // queued | in_progress | completed
    resultado: run.conclusion,          // success | failure | cancelled | null
    tipo: run.event === 'schedule' ? 'programada' : 'manual',
    inicio: run.run_started_at || run.created_at,
    actualizado: run.updated_at,
  };
}

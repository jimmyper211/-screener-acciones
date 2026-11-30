import { gh, json, usuario, ultimaEjecucion, WORKFLOW } from './_github.js';

export async function onRequestPost({ request, env }) {
  const quien = usuario(request, env);
  if (!quien) return json({ error: 'No autorizado' }, 401);
  if (!env.GITHUB_TOKEN || !env.GITHUB_REPO) return json({ error: 'Falta configurar GITHUB_TOKEN y GITHUB_REPO' }, 500);
  try {
    const u = await ultimaEjecucion(env);
    if (u && u.estado !== 'completed') {
      return json({ error: 'Ya hay una búsqueda en marcha. Espera a que termine.', ultima: u }, 409);
    }
    const r = await gh(env, `/actions/workflows/${WORKFLOW}/dispatches`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ref: env.GITHUB_BRANCH || 'main' }),
    });
    if (r.status !== 204) return json({ error: `GitHub respondió ${r.status}`, detalle: await r.text() }, 502);
    return json({ ok: true, lanzada_por: quien, desde: new Date().toISOString() });
  } catch (e) {
    return json({ error: 'No se pudo lanzar la búsqueda', detalle: String(e) }, 502);
  }
}

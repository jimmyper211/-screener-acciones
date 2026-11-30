import { json, usuario, ultimaEjecucion } from './_github.js';

export async function onRequestGet({ request, env }) {
  if (!usuario(request, env)) return json({ error: 'No autorizado' }, 401);
  if (!env.GITHUB_TOKEN || !env.GITHUB_REPO) return json({ error: 'Falta configurar GITHUB_TOKEN y GITHUB_REPO' }, 500);
  try {
    return json({ ok: true, ultima: await ultimaEjecucion(env) });
  } catch (e) {
    return json({ error: 'No se pudo consultar el estado', detalle: String(e) }, 502);
  }
}

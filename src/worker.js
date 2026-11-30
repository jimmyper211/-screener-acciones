// Punto de entrada del Worker de Cloudflare.
// /api/* -> lógica propia (lanzar búsqueda, consultar estado). Todo lo demás -> archivos estáticos (la app).
import { onRequestGet as status } from '../functions/api/status.js';
import { onRequestPost as run } from '../functions/api/run.js';
import { json } from '../functions/api/_github.js';

export default {
  async fetch(request, env) {
    const { pathname } = new URL(request.url);
    if (pathname === '/api/status') return request.method === 'GET' ? status({ request, env }) : json({ error: 'Método no permitido' }, 405);
    if (pathname === '/api/run') return request.method === 'POST' ? run({ request, env }) : json({ error: 'Método no permitido' }, 405);
    if (pathname.startsWith('/api/')) return json({ error: 'No encontrado' }, 404);
    return env.ASSETS.fetch(request);
  },
};

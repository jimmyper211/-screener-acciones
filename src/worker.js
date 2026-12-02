// Punto de entrada del Worker de Cloudflare.
//  /api/auth/*, /api/admin/*  -> registro, inicio de sesión y gestión de usuarios
//  /api/status, /api/run      -> estado y lanzamiento de búsquedas (requiere sesión)
//  /data/*                    -> resultados del screener (requiere sesión)
//  resto                      -> la app (pública, para poder mostrar la pantalla de entrada)
import { onRequestGet as status } from '../functions/api/status.js';
import { onRequestPost as run } from '../functions/api/run.js';
import { json } from '../functions/api/_github.js';
import { rutasAuth, usuarioActual } from './auth.js';
import { rutaAvisos } from './avisos.js';
export { Usuarios } from './usuarios.js';

export default {
  async fetch(request, env) {
    const { pathname } = new URL(request.url);
    // Nadie puede hacerse pasar por otro usuario enviando la cabecera interna
    const headers = new Headers(request.headers);
    headers.delete('X-Screener-Usuario');
    request = new Request(request, { headers });

    if (pathname === '/api/interno/avisos' && request.method === 'POST') return rutaAvisos(request, env);

    if (pathname.startsWith('/api/auth/') || pathname.startsWith('/api/admin/')) {
      return (await rutasAuth(request, env, pathname)) || json({ error: 'No encontrado' }, 404);
    }

    if (pathname.startsWith('/api/') || pathname.startsWith('/data/')) {
      const u = await usuarioActual(request, env);
      if (!u) return json({ error: 'Inicia sesión' }, 401);
      if (env.SOLO_ADMIN_BUSCA === 'true' && pathname === '/api/run' && u.rol !== 'admin') {
        return json({ error: 'Solo el administrador puede lanzar búsquedas.' }, 403);
      }
      const h = new Headers(request.headers);
      h.set('X-Screener-Usuario', u.email);
      const req = new Request(request, { headers: h });
      if (pathname === '/api/status') return req.method === 'GET' ? status({ request: req, env }) : json({ error: 'Método no permitido' }, 405);
      if (pathname === '/api/run') return req.method === 'POST' ? run({ request: req, env }) : json({ error: 'Método no permitido' }, 405);
      if (pathname.startsWith('/api/')) return json({ error: 'No encontrado' }, 404);
      const r = await env.ASSETS.fetch(req);            // /data/* tras comprobar la sesión
      const out = new Response(r.body, r);
      out.headers.set('Cache-Control', 'private, no-cache');
      return out;
    }
    return env.ASSETS.fetch(request);
  },
};

// Registro e inicio de sesión con email + código de 6 dígitos.
import { huella } from './usuarios.js';
import { json } from '../functions/api/_github.js';

const COOKIE = 'screener_sesion';
const EMAIL_RE = /^[^\s@<>"'(),;:]{1,64}@[a-z0-9.-]{1,190}\.[a-z]{2,}$/;

export const db = env => env.USUARIOS.get(env.USUARIOS.idFromName('principal'));
const adminEmail = env => (env.ADMIN_EMAIL || '').trim().toLowerCase();
const limpiar = e => String(e || '').trim().toLowerCase();
export const esc = t => String(t).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

function leerCookie(request) {
  const m = (request.headers.get('Cookie') || '').match(new RegExp(`(?:^|;\\s*)${COOKIE}=([A-Za-z0-9_-]+)`));
  return m ? m[1] : null;
}
function cookie(valor, maxAge) {
  return `${COOKIE}=${valor}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=${maxAge}`;
}
function aleatorio(bytes) {
  const a = crypto.getRandomValues(new Uint8Array(bytes));
  return btoa(String.fromCharCode(...a)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}
const huellaCodigo = (env, email, codigo) => huella(`${env.AUTH_PEPPER || 'screener'}|${email}|${codigo}`);

// Devuelve {email, rol} si la petición trae una sesión válida.
export async function usuarioActual(request, env) {
  const t = leerCookie(request);
  if (!t) return null;
  return db(env).sesion(await huella(t));
}

export async function enviarEmail(env, { to, subject, html, text }) {
  const from = env.EMAIL_FROM || 'Screener <acceso@mewbl.com>';
  if (env.MODO_PRUEBA === 'true') { console.log('[MODO_PRUEBA] email a', to, subject, text); return true; }
  if (env.RESEND_API_KEY) {
    const r = await fetch('https://api.resend.com/emails', {
      method: 'POST',
      headers: { Authorization: `Bearer ${env.RESEND_API_KEY}`, 'Content-Type': 'application/json' },
      body: JSON.stringify({ from, to: [to], subject, html, text }),
    });
    if (!r.ok) console.error('Resend', r.status, await r.text());
    return r.ok;
  }
  if (env.EMAIL) {           // Alternativa: Cloudflare Email Service (plan de pago de Workers)
    await env.EMAIL.send({ from, to, subject, html, text });
    return true;
  }
  console.error('No hay forma de enviar emails: falta RESEND_API_KEY');
  return false;
}

export const plantilla = (titulo, cuerpo) => `<!doctype html><html><body style="font-family:system-ui,Arial,sans-serif;background:#f6f7f9;padding:24px">
<div style="max-width:440px;margin:auto;background:#fff;border-radius:12px;padding:24px;border:1px solid #e5e7eb">
<div style="font-weight:700;font-size:18px;margin-bottom:12px">📊 Screener de Acciones</div>
<div style="font-size:15px;color:#16181d">${titulo}</div>${cuerpo}
<div style="color:#6b7280;font-size:12px;margin-top:20px">Si no has pedido este email, puedes ignorarlo.</div></div></body></html>`;

export async function rutasAuth(request, env, pathname) {
  const body = request.method === 'POST' ? await request.json().catch(() => ({})) : {};

  if (pathname === '/api/auth/codigo' && request.method === 'POST') {
    const email = limpiar(body.email);
    if (!EMAIL_RE.test(email)) return json({ error: 'Escribe un email válido.' }, 400);
    const d = db(env);
    if (!(await d.puedePedirCodigo(email))) return json({ error: 'Has pedido demasiados códigos. Espera un rato.' }, 429);
    const codigo = String(crypto.getRandomValues(new Uint32Array(1))[0] % 1000000).padStart(6, '0');
    await d.guardarCodigo(email, await huellaCodigo(env, email, codigo));
    const ok = await enviarEmail(env, {
      to: email,
      subject: `Tu código de acceso: ${codigo}`,
      text: `Tu código para entrar en Screener de Acciones es ${codigo}. Caduca en 10 minutos.`,
      html: plantilla('Tu código para entrar es:',
        `<div style="font-size:32px;font-weight:700;letter-spacing:6px;margin:16px 0">${codigo}</div><div style="color:#6b7280;font-size:13px">Caduca en 10 minutos.</div>`),
    });
    if (!ok) return json({ error: 'No se pudo enviar el email. Inténtalo más tarde.' }, 502);
    return json({ ok: true, ...(env.MODO_PRUEBA === 'true' ? { codigo_prueba: codigo } : {}) });
  }

  if (pathname === '/api/auth/verificar' && request.method === 'POST') {
    const email = limpiar(body.email), codigo = String(body.codigo || '').replace(/\D/g, '');
    if (!EMAIL_RE.test(email) || codigo.length !== 6) return json({ error: 'Escribe el código de 6 dígitos.' }, 400);
    const token = aleatorio(32);
    const r = await db(env).verificar(email, await huellaCodigo(env, email, codigo), {
      adminEmail: adminEmail(env), registroLibre: env.REGISTRO_LIBRE === 'true', huellaSesion: await huella(token),
    });
    if (!r.ok) return json({ error: r.error }, 400);
    if (r.avisarAdmin && adminEmail(env)) {
      const url = new URL(request.url).origin;
      await enviarEmail(env, {
        to: adminEmail(env), subject: `Nueva solicitud de acceso: ${email}`,
        text: `${email} quiere acceder al Screener. Apruébalo desde la app: ${url}`,
        html: plantilla(`<b>${esc(email)}</b> quiere acceder al Screener.`, `<p><a href="${url}">Abrir la app para aprobarlo</a> (menú Usuarios).</p>`),
      });
    }
    if (r.estado !== 'aprobado') return json({ ok: true, estado: r.estado });
    return new Response(JSON.stringify({ ok: true, estado: 'aprobado', email, rol: r.rol, avisos: r.avisos }), {
      headers: { 'Content-Type': 'application/json', 'Cache-Control': 'no-store', 'Set-Cookie': cookie(token, r.dias * 86400) },
    });
  }

  if (pathname === '/api/auth/yo') {
    const u = await usuarioActual(request, env);
    return u ? json({ ok: true, email: u.email, rol: u.rol, avisos: u.avisos !== 0 }) : json({ error: 'Sin sesión' }, 401);
  }

  if (pathname === '/api/auth/avisos' && request.method === 'POST') {
    const u = await usuarioActual(request, env);
    if (!u) return json({ error: 'Sin sesión' }, 401);
    await db(env).setAvisos(u.email, !!body.on);
    return json({ ok: true, avisos: !!body.on });
  }

  if (pathname === '/api/auth/salir' && request.method === 'POST') {
    const t = leerCookie(request);
    if (t) await db(env).cerrarSesion(await huella(t));
    return new Response(JSON.stringify({ ok: true }), { headers: { 'Content-Type': 'application/json', 'Set-Cookie': cookie('x', 0) } });
  }

  // ---- Administración de usuarios (solo admin) ----
  if (pathname.startsWith('/api/admin/')) {
    const u = await usuarioActual(request, env);
    if (!u || u.rol !== 'admin') return json({ error: 'Solo para administradores' }, 403);
    if (pathname === '/api/admin/usuarios' && request.method === 'GET') return json({ ok: true, usuarios: await db(env).listar() });
    if (pathname === '/api/admin/usuarios' && request.method === 'POST') {
      const email = limpiar(body.email);
      if (!EMAIL_RE.test(email)) return json({ error: 'Email no válido' }, 400);
      const r = await db(env).gestionar(email, String(body.accion || ''), u.email);
      if (r.ok && (body.accion === 'aprobar' || body.accion === 'invitar')) {
        const url = new URL(request.url).origin;
        await enviarEmail(env, {
          to: email, subject: 'Ya tienes acceso al Screener de Acciones',
          text: `Ya puedes entrar en ${url} con tu email.`,
          html: plantilla('Ya tienes acceso. 🎉', `<p><a href="${url}">Entrar en la app</a> con tu email; te enviaremos un código.</p>`),
        });
      }
      return json(r, r.ok ? 200 : 400);
    }
  }
  return null;
}

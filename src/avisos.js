// Avisos por email a los usuarios suscritos. Lo llama GitHub Actions al terminar cada búsqueda.
import { json } from '../functions/api/_github.js';
import { db, enviarEmail, plantilla, esc } from './auth.js';

function igualSeguro(a, b) {
  if (!a || !b || a.length !== b.length) return false;
  let r = 0;
  for (let i = 0; i < a.length; i++) r |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return r === 0;
}

const pegTxt = v => (v == null ? '' : v.toFixed(2).replace('.', ','));

function construir(body, url) {
  const ests = body.estrategias || [];
  const oro = ests.flatMap(e => (e.peg_oro_nuevos || []).map(c => ({ ...c, est: e.nombre })));
  const programada = body.tipo === 'programada';
  const asunto = oro.length
    ? `💎 PEG ≤ 1: ${oro.map(c => c.ticker).join(', ')}`
    : `Screener del lunes: ${ests.map(e => `${e.nombre} ${e.n_cumple} ✅`).join(' · ')}`;
  let html = '', text = '';
  if (oro.length) {
    html += `<p style="font-size:16px"><b>💎 Empresa${oro.length > 1 ? 's' : ''} con PEG ajustado ≤ 1 y buena nota</b></p><ul>` +
      oro.map(c => `<li><b>${esc(c.ticker)}</b> ${esc(c.nombre)} · PEG ${pegTxt(c.peg)} · nota ${c.puntos} <span style="color:#6b7280">(${esc(c.est)})</span></li>`).join('') + '</ul>';
    text += 'PEG ajustado ≤ 1: ' + oro.map(c => `${c.ticker} (PEG ${pegTxt(c.peg)}, nota ${c.puntos})`).join(', ') + '\n';
  }
  if (programada) {
    for (const e of ests) {
      const altas = (e.altas || []).map(a => `<b>${esc(a.ticker)}</b> ${esc(a.nombre)}`).join(', ') || 'ninguna';
      const bajas = (e.bajas || []).map(esc).join(', ') || 'ninguna';
      html += `<p style="margin-top:16px"><b>${esc(e.nombre)}</b>: ${e.n_cumple} cumplen · ${e.n_casi} casi<br>Entran: ${altas}<br>Salen: ${bajas}</p>`;
      text += `${e.nombre}: ${e.n_cumple} cumplen, ${e.n_casi} casi. Entran: ${(e.altas || []).map(a => a.ticker).join(', ') || 'ninguna'}. Salen: ${(e.bajas || []).join(', ') || 'ninguna'}.\n`;
    }
  }
  html += `<p style="margin-top:16px"><a href="${url}">Abrir el screener</a></p>
    <p style="color:#6b7280;font-size:12px">Es un filtro para encontrar candidatas, no una recomendación de inversión. Puedes desactivar estos avisos en la app (🔔).</p>`;
  return { asunto, html: plantilla(oro.length ? 'Hay novedades importantes:' : 'Resumen de la búsqueda del lunes:', html), text: text + `\n${url}` };
}

export async function rutaAvisos(request, env) {
  const auth = (request.headers.get('Authorization') || '').replace(/^Bearer\s+/i, '');
  if (!env.AVISOS_TOKEN || !igualSeguro(auth, env.AVISOS_TOKEN)) return json({ error: 'No autorizado' }, 401);
  const body = await request.json().catch(() => null);
  if (!body || !Array.isArray(body.estrategias)) return json({ error: 'Formato no válido' }, 400);
  const url = new URL(request.url).origin;
  const { asunto, html, text } = construir(body, url);
  const destinatarios = await db(env).suscritos();
  let enviados = 0;
  for (const to of destinatarios) {
    if (await enviarEmail(env, { to, subject: asunto, html, text })) enviados++;
    await new Promise(r => setTimeout(r, 600));   // Resend: máx. 2 emails por segundo
  }
  return json({ ok: true, enviados, destinatarios: destinatarios.length });
}

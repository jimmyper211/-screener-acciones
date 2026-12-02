// Base de datos de usuarios de la app (Durable Object con SQLite, gratis en Cloudflare).
// Guarda: usuarios, códigos de acceso (solo su huella, nunca el código) y sesiones (solo su huella).
import { DurableObject } from 'cloudflare:workers';

const MIN = 60 * 1000;
const CODIGO_VALIDEZ = 10 * MIN;
const CODIGO_MAX_INTENTOS = 5;
const CODIGOS_POR_HORA = 5;
const SESION_DIAS = 30;

export async function huella(texto) {
  const buf = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(texto));
  return [...new Uint8Array(buf)].map(b => b.toString(16).padStart(2, '0')).join('');
}

export class Usuarios extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.sql = ctx.storage.sql;
    this.sql.exec(`
      CREATE TABLE IF NOT EXISTS usuarios (
        email TEXT PRIMARY KEY, estado TEXT NOT NULL, rol TEXT NOT NULL,
        creado INTEGER NOT NULL, ultimo_acceso INTEGER, aviso_admin INTEGER DEFAULT 0);
      CREATE TABLE IF NOT EXISTS codigos (
        email TEXT NOT NULL, huella TEXT NOT NULL, expira INTEGER NOT NULL,
        intentos INTEGER NOT NULL DEFAULT 0, creado INTEGER NOT NULL);
      CREATE TABLE IF NOT EXISTS sesiones (
        huella TEXT PRIMARY KEY, email TEXT NOT NULL, expira INTEGER NOT NULL);
    `);
    // v2: preferencia de avisos por email (1 = sí, por defecto)
    try { this.sql.exec('ALTER TABLE usuarios ADD COLUMN avisos INTEGER NOT NULL DEFAULT 1'); } catch (e) { /* ya existe */ }
  }

  _uno(q, ...a) { return this.sql.exec(q, ...a).toArray()[0] || null; }

  // ¿Puede pedir otro código? (máx. 5 por hora y email)
  async puedePedirCodigo(email) {
    const n = this._uno('SELECT COUNT(*) AS n FROM codigos WHERE email = ? AND creado > ?', email, Date.now() - 60 * MIN).n;
    return n < CODIGOS_POR_HORA;
  }

  async guardarCodigo(email, huellaCodigo) {
    const ahora = Date.now();
    this.sql.exec('DELETE FROM codigos WHERE expira < ?', ahora - 60 * MIN);
    this.sql.exec('INSERT INTO codigos (email, huella, expira, creado) VALUES (?, ?, ?, ?)', email, huellaCodigo, ahora + CODIGO_VALIDEZ, ahora);
  }

  // Comprueba el código. Si es correcto, da de alta al usuario (si es nuevo) y crea sesión si está aprobado.
  async verificar(email, huellaCodigo, { adminEmail, registroLibre, huellaSesion }) {
    const ahora = Date.now();
    const c = this._uno('SELECT rowid AS id, huella, expira, intentos FROM codigos WHERE email = ? ORDER BY creado DESC LIMIT 1', email);
    if (!c || c.expira < ahora) return { ok: false, error: 'El código ha caducado. Pide uno nuevo.' };
    if (c.intentos >= CODIGO_MAX_INTENTOS) return { ok: false, error: 'Demasiados intentos. Pide un código nuevo.' };
    if (c.huella !== huellaCodigo) {
      this.sql.exec('UPDATE codigos SET intentos = intentos + 1 WHERE rowid = ?', c.id);
      return { ok: false, error: 'Código incorrecto.' };
    }
    this.sql.exec('DELETE FROM codigos WHERE email = ?', email);

    let u = this._uno('SELECT * FROM usuarios WHERE email = ?', email);
    let nuevo = false;
    if (!u) {
      const esAdmin = adminEmail && email === adminEmail;
      const estado = esAdmin || registroLibre ? 'aprobado' : 'pendiente';
      this.sql.exec('INSERT INTO usuarios (email, estado, rol, creado) VALUES (?, ?, ?, ?)', email, estado, esAdmin ? 'admin' : 'usuario', ahora);
      u = this._uno('SELECT * FROM usuarios WHERE email = ?', email);
      nuevo = true;
    } else if (adminEmail && email === adminEmail && (u.rol !== 'admin' || u.estado !== 'aprobado')) {
      this.sql.exec("UPDATE usuarios SET rol = 'admin', estado = 'aprobado' WHERE email = ?", email);
      u = this._uno('SELECT * FROM usuarios WHERE email = ?', email);
    }
    if (u.estado !== 'aprobado') {
      const avisar = u.estado === 'pendiente' && !u.aviso_admin;
      if (avisar) this.sql.exec('UPDATE usuarios SET aviso_admin = 1 WHERE email = ?', email);
      return { ok: true, estado: u.estado, nuevo, avisarAdmin: avisar };
    }
    this.sql.exec('INSERT INTO sesiones (huella, email, expira) VALUES (?, ?, ?)', huellaSesion, email, ahora + SESION_DIAS * 24 * 60 * MIN);
    this.sql.exec('UPDATE usuarios SET ultimo_acceso = ? WHERE email = ?', ahora, email);
    return { ok: true, estado: 'aprobado', rol: u.rol, avisos: u.avisos !== 0, nuevo, dias: SESION_DIAS };
  }

  async sesion(huellaSesion) {
    const s = this._uno(`SELECT s.email, u.rol, u.estado, u.avisos FROM sesiones s JOIN usuarios u ON u.email = s.email
                         WHERE s.huella = ? AND s.expira > ?`, huellaSesion, Date.now());
    return s && s.estado === 'aprobado' ? s : null;
  }

  async setAvisos(email, on) { this.sql.exec('UPDATE usuarios SET avisos = ? WHERE email = ?', on ? 1 : 0, email); }

  async suscritos() {
    return this.sql.exec("SELECT email FROM usuarios WHERE estado = 'aprobado' AND avisos = 1").toArray().map(r => r.email);
  }

  async cerrarSesion(huellaSesion) { this.sql.exec('DELETE FROM sesiones WHERE huella = ?', huellaSesion); }

  async listar() {
    return this.sql.exec(`SELECT email, estado, rol, creado, ultimo_acceso FROM usuarios
                          ORDER BY CASE estado WHEN 'pendiente' THEN 0 WHEN 'aprobado' THEN 1 ELSE 2 END, creado DESC`).toArray();
  }

  async gestionar(email, accion, quien) {
    if (email === quien && accion !== 'aprobar') return { ok: false, error: 'No puedes cambiar tu propio acceso.' };
    const u = this._uno('SELECT * FROM usuarios WHERE email = ?', email);
    if (!u && accion !== 'invitar') return { ok: false, error: 'Usuario no encontrado.' };
    switch (accion) {
      case 'invitar':
        if (u) this.sql.exec("UPDATE usuarios SET estado = 'aprobado' WHERE email = ?", email);
        else this.sql.exec("INSERT INTO usuarios (email, estado, rol, creado) VALUES (?, 'aprobado', 'usuario', ?)", email, Date.now());
        break;
      case 'aprobar': this.sql.exec("UPDATE usuarios SET estado = 'aprobado' WHERE email = ?", email); break;
      case 'bloquear':
        this.sql.exec("UPDATE usuarios SET estado = 'bloqueado' WHERE email = ?", email);
        this.sql.exec('DELETE FROM sesiones WHERE email = ?', email); break;
      case 'eliminar':
        this.sql.exec('DELETE FROM usuarios WHERE email = ?', email);
        this.sql.exec('DELETE FROM sesiones WHERE email = ?', email); break;
      case 'hacer_admin': this.sql.exec("UPDATE usuarios SET rol = 'admin', estado = 'aprobado' WHERE email = ?", email); break;
      case 'quitar_admin': this.sql.exec("UPDATE usuarios SET rol = 'usuario' WHERE email = ?", email); break;
      default: return { ok: false, error: 'Acción no válida.' };
    }
    return { ok: true };
  }
}

// Sagasu report backend: serves the phone page, stores Shortlist / Dismiss /
// Searches changes, and receives each morning's report from the Mac.
import APP from "../../src/sagasu/app.html";
import { TOUCH, ICON512, FAVICON } from "./icons.js";

const COOKIE = "sagasu";
const YEAR = 60 * 60 * 24 * 365;

const json = (data, status = 200) =>
  new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } });
const text = (body, status = 200, type = "text/plain") =>
  new Response(body, { status, headers: { "Content-Type": type + "; charset=utf-8", "Cache-Control": "no-store" } });

async function sha256(s) {
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s));
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function timingSafeEqual(a, b) {
  if (a.length !== b.length) return false;
  let r = 0;
  for (let i = 0; i < a.length; i++) r |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return r === 0;
}

async function isMac(req, env) {
  const h = req.headers.get("Authorization") || "";
  return h.startsWith("Bearer ") && timingSafeEqual(h.slice(7), env.SAGASU_TOKEN);
}

async function isPhone(req, env) {
  const m = (req.headers.get("Cookie") || "").match(new RegExp(`(?:^|;\\s*)${COOKIE}=([a-f0-9]{64})`));
  return !!m && timingSafeEqual(m[1], await sha256("phone:" + env.SAGASU_TOKEN));
}

const LOGIN = (msg = "") => `<!doctype html><html lang="en-GB"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><link rel="icon" type="image/png" href="/favicon.png"><link rel="apple-touch-icon" href="/apple-touch-icon.png"><title>Sagasu</title><style>
body{margin:0;font-family:Inter,system-ui,sans-serif;background:#F2F1ED;color:#1C1B1A;display:flex;min-height:100vh;align-items:center;justify-content:center}
form{background:#fff;padding:28px 20px;width:min(360px,92vw);display:flex;flex-direction:column;gap:12px;border-radius:8px}
.seal{width:40px;height:40px;background:#B3261E;color:#fff;border-radius:4px;display:flex;align-items:center;justify-content:center;font-size:24px;font-weight:700}
label{font-size:13px;font-weight:600;color:#5F5B55}input{height:48px;border:1px solid #CFCABF;border-radius:8px;padding:0 12px;font-size:16px}
button{height:48px;border:0;border-radius:8px;background:#243B6B;color:#fff;font-size:15px;font-weight:600}.e{color:#6B4A00;background:#F6ECD2;padding:8px 10px;border-radius:4px;font-size:14px}
</style></head><body><form method="post" action="/login"><div class="seal" aria-hidden="true">探</div><h1 style="margin:0;font-size:22px">Open Sagasu on this phone</h1>
${msg ? `<div class="e">${msg}</div>` : ""}<label for="k">Access key (from your .env file)</label><input id="k" name="key" type="password" autocomplete="current-password" required>
<button type="submit">Open report</button></form></body></html>`;

// ---- photo storage: R2 when it's enabled, otherwise the D1 database ------

const photos = {
  async put(env, key, body, listing) {
    const uploaded = new Date().toISOString();
    if (env.IMAGES) {
      return env.IMAGES.put(key, body, { httpMetadata: { contentType: "image/jpeg" }, customMetadata: { listing, uploaded } });
    }
    const buf = await new Response(body).arrayBuffer();
    if (buf.byteLength > 1900000) throw new Error("photo too large");
    await env.DB.prepare("INSERT OR REPLACE INTO photos(key, data, listing, uploaded) VALUES (?,?,?,?)")
      .bind(key, buf, listing, uploaded).run();
  },
  async get(env, key, headOnly) {
    if (env.IMAGES) {
      const obj = await (headOnly ? env.IMAGES.head(key) : env.IMAGES.get(key));
      return obj ? (headOnly ? true : obj.body) : null;
    }
    if (headOnly) return !!(await env.DB.prepare("SELECT 1 FROM photos WHERE key=?").bind(key).first());
    const row = await env.DB.prepare("SELECT data FROM photos WHERE key=?").bind(key).first();
    return row ? new Uint8Array(row.data) : null;
  },
  async cleanup(env, keep, cutoff) {
    if (!env.IMAGES) {
      const { results } = await env.DB.prepare("SELECT key, listing FROM photos WHERE uploaded < ?").bind(new Date(cutoff).toISOString()).all();
      const old = results.filter((r) => !keep.has(r.listing)).map((r) => env.DB.prepare("DELETE FROM photos WHERE key=?").bind(r.key));
      for (let i = 0; i < old.length; i += 50) await env.DB.batch(old.slice(i, i + 50));
      return;
    }
    let cursor;
    do {
      const page = await env.IMAGES.list({ cursor, include: ["customMetadata"] });
      const old = page.objects.filter((o) => Date.parse(o.customMetadata?.uploaded || o.uploaded) < cutoff && !keep.has(o.customMetadata?.listing));
      if (old.length) await env.IMAGES.delete(old.map((o) => o.key));
      cursor = page.truncated ? page.cursor : undefined;
    } while (cursor);
  },
};

// Free-plan allowances: going past them makes requests fail on the free plan
// (no card), so these are about keeping the report working, not about bills.
const LIMITS = { d1_db_bytes: 500e6, r2_bytes: 10e9 };
const RETENTION_DAYS = { r2: 30, d1: 14 };   // the database is smaller, so photos stored there go sooner

async function usage(env) {
  const store = env.IMAGES ? "r2" : "d1";
  const sizeRes = await env.DB.prepare("SELECT COUNT(*) AS n, COALESCE(SUM(length(data)),0) AS b FROM photos").first();
  const meta = (await env.DB.prepare("SELECT 1").run()).meta || {};
  let photos_bytes = sizeRes.b, photos_count = sizeRes.n;
  if (store === "r2") {
    photos_bytes = 0; photos_count = 0;
    let cursor;
    do {
      const page = await env.IMAGES.list({ cursor });
      for (const o of page.objects) { photos_bytes += o.size; photos_count++; }
      cursor = page.truncated ? page.cursor : undefined;
    } while (cursor);
  }
  return { photo_store: store, photos_bytes, photos_count, db_bytes: meta.size_after ?? null,
           limits: LIMITS, retention_days: RETENTION_DAYS[store] };
}

// ---- data helpers ---------------------------------------------------------

async function latestReport(env) {
  const row = await env.DB.prepare("SELECT payload FROM reports ORDER BY date DESC LIMIT 1").first();
  return row ? JSON.parse(row.payload) : null;
}

async function overrides(env) {
  const { results } = await env.DB.prepare("SELECT kind, name, data, removed FROM searches ORDER BY updated_at").all();
  const out = { products: [], areas: [] };
  for (const r of results) out[r.kind]?.push({ ...JSON.parse(r.data || "{}"), name: r.name, removed: !!r.removed });
  return out;
}

function applyOverrides(base, ov) {
  const res = { products: [...(base?.products || [])], areas: [...(base?.areas || [])] };
  for (const kind of ["products", "areas"]) {
    for (const o of ov[kind]) {
      const i = res[kind].findIndex((x) => x.name.toLowerCase() === o.name.toLowerCase());
      if (o.removed) { if (i >= 0) res[kind].splice(i, 1); continue; }
      const { removed, ...rest } = o;
      if (i >= 0) res[kind][i] = { ...res[kind][i], ...rest };
      else res[kind].push(rest);
    }
  }
  return res;
}

async function statuses(env) {
  const { results } = await env.DB.prepare("SELECT id, status, data FROM listings").all();
  return results;
}

async function reportForPhone(env) {
  const rep = (await latestReport(env)) || { date: null, summary: {}, today: [], shortlist: [], searches: { products: [], areas: [] } };
  const rows = await statuses(env);
  const st = Object.fromEntries(rows.map((r) => [r.id, r.status]));
  rep.today = rep.today.filter((l) => st[l.id] !== "dismissed").map((l) => ({ ...l, status: st[l.id] === "shortlisted" ? "shortlisted" : "new" }));
  rep.earlier = (rep.earlier || []).filter((l) => st[l.id] !== "dismissed" && st[l.id] !== "shortlisted").map((l) => ({ ...l, status: "reported" }));
  rep.shortlist = rows.filter((r) => r.status === "shortlisted" || r.status === "sold")
    .map((r) => ({ ...JSON.parse(r.data), status: r.status }))
    .sort((a, b) => (a.status === "sold") - (b.status === "sold"));
  rep.searches = applyOverrides(rep.searches, await overrides(env));
  return rep;
}

// ---- routes ---------------------------------------------------------------

async function handle(req, env) {
  const url = new URL(req.url);
  const p = url.pathname;

  // Icons are public so the browser and the Home Screen can fetch them before signing in
  const icons = { "/apple-touch-icon.png": TOUCH, "/apple-touch-icon-precomposed.png": TOUCH,
    "/icon-512.png": ICON512, "/favicon.png": FAVICON, "/favicon.ico": FAVICON };
  if (icons[p]) {
    const bytes = Uint8Array.from(atob(icons[p]), (c) => c.charCodeAt(0));
    return new Response(bytes, { headers: { "Content-Type": "image/png", "Cache-Control": "public, max-age=604800" } });
  }
  if (p === "/manifest.webmanifest") {
    return new Response(JSON.stringify({ name: "Sagasu", short_name: "Sagasu", start_url: "/", display: "standalone",
      background_color: "#F2F1ED", theme_color: "#F2F1ED",
      icons: [{ src: "/apple-touch-icon.png", sizes: "180x180", type: "image/png" },
              { src: "/icon-512.png", sizes: "512x512", type: "image/png" }] }),
      { headers: { "Content-Type": "application/manifest+json", "Cache-Control": "public, max-age=86400" } });
  }

  if (p === "/login") {
    if (req.method === "POST") {
      const form = await req.formData();
      if (timingSafeEqual(String(form.get("key") || ""), env.SAGASU_TOKEN)) {
        const v = await sha256("phone:" + env.SAGASU_TOKEN);
        return new Response(null, { status: 303, headers: {
          Location: "/", "Set-Cookie": `${COOKIE}=${v}; Max-Age=${YEAR}; Path=/; HttpOnly; Secure; SameSite=Lax` } });
      }
      return text(LOGIN("That key doesn't match."), 401, "text/html");
    }
    return text(LOGIN(), 200, "text/html");
  }

  const mac = await isMac(req, env);
  const phone = mac || (await isPhone(req, env));

  // Mac-only endpoints
  if (p === "/api/ingest" && req.method === "POST") {
    if (!mac) return json({ error: "unauthorised" }, 401);
    const rep = await req.json();
    const now = new Date().toISOString();
    const stmts = [env.DB.prepare("INSERT OR REPLACE INTO reports(date, payload, created_at) VALUES (?,?,?)")
      .bind(rep.date, JSON.stringify(rep), now)];
    for (const l of [...rep.today, ...(rep.earlier || []), ...rep.shortlist]) {
      const status = l.status === "sold" ? "sold" : l.status === "shortlisted" ? "shortlisted" : "new";
      // Keep choices made on the phone; the Mac only ever adds listings or marks them sold
      stmts.push(env.DB.prepare(
        `INSERT INTO listings(id, data, status, updated_at) VALUES (?1, ?2, ?3, ?4)
         ON CONFLICT(id) DO UPDATE SET data=?2, updated_at=?4,
           status=CASE WHEN ?3='sold' THEN 'sold' ELSE listings.status END`).bind(l.id, JSON.stringify(l), status, now));
    }
    await env.DB.batch(stmts);
    await env.DB.prepare("DELETE FROM reports WHERE date < date('now', '-30 days')").run();
    return json({ ok: true, stored: stmts.length - 1 });
  }
  if (p === "/api/sync" && req.method === "GET") {
    if (!mac) return json({ error: "unauthorised" }, 401);
    const { results } = await env.DB.prepare("SELECT id, status FROM listings WHERE changed_by_phone = 1").all();
    return json({ statuses: Object.fromEntries(results.map((r) => [r.id, r.status])), searches: await overrides(env) });
  }
  if (p === "/api/usage" && req.method === "GET") {
    if (!mac) return json({ error: "unauthorised" }, 401);
    return json(await usage(env));
  }
  if (p.startsWith("/api/img/") && req.method === "PUT") {
    if (!mac) return json({ error: "unauthorised" }, 401);
    const key = p.slice("/api/img/".length);
    if (!/^[a-f0-9]{20}\.jpg$/.test(key)) return json({ error: "bad key" }, 400);
    await photos.put(env, key, req.body, req.headers.get("X-Listing") || "");
    return json({ ok: true });
  }

  // Everything below needs the phone cookie (or the Mac's token)
  if (!phone) {
    if (p.startsWith("/api/") || p.startsWith("/img/")) return json({ error: "unauthorised" }, 401);
    return Response.redirect(url.origin + "/login", 302);
  }

  if (p === "/" || p === "/index.html") return text(APP, 200, "text/html");

  if (p.startsWith("/img/")) {
    const obj = await photos.get(env, p.slice(5), req.method === "HEAD");
    if (!obj) return new Response("Not found", { status: 404 });
    return new Response(req.method === "HEAD" ? null : obj, {
      headers: { "Content-Type": "image/jpeg", "Cache-Control": "private, max-age=2592000, immutable" } });
  }

  if (p === "/api/report") return json(await reportForPhone(env));

  const lm = p.match(/^\/api\/listing\/(.+)$/);
  if (lm && req.method === "POST") {
    const id = decodeURIComponent(lm[1]);
    const { status } = await req.json();
    if (!["shortlisted", "dismissed", "reported"].includes(status)) return json({ error: "bad status" }, 400);
    const data = await env.DB.prepare("SELECT 1 FROM listings WHERE id=?").bind(id).first();
    if (!data) return json({ error: "unknown listing" }, 404);
    await env.DB.prepare("UPDATE listings SET status=?, changed_by_phone=1, updated_at=? WHERE id=?")
      .bind(status, new Date().toISOString(), id).run();
    return json({ ok: true });
  }

  const sm = p.match(/^\/api\/searches\/(products|areas)(?:\/(.+))?$/);
  if (sm) {
    const kind = sm[1];
    const now = new Date().toISOString();
    if (req.method === "POST" && !sm[2]) {
      const body = await req.json();
      const name = String(body.name || "").trim().slice(0, 60);
      if (!name) return json({ error: "name needed" }, 400);
      const old = await env.DB.prepare("SELECT data, removed FROM searches WHERE kind=? AND name=?").bind(kind, name).first();
      const data = old && !old.removed ? JSON.parse(old.data || "{}") : {};
      if (kind === "products") {
        // Only the fields sent change, so one setting can be saved without touching the product's others
        const words = (v) => (Array.isArray(v) ? v : String(v || "").split(","))
          .map((s) => String(s).trim().replace(/\s+/g, " ").slice(0, 40)).filter(Boolean).slice(0, 12);
        if ("prefer" in body) data.prefer = words(body.prefer);
        for (const k of ["want_material", "avoid_material", "want_style", "avoid_style", "want_brand", "avoid_brand"]) {
          if (k in body) data[k] = words(body[k]);
        }
        for (const k of ["min_price", "max_price", "max_height", "min_width", "max_width"]) {
          if (k in body) {
            const n = Number(body[k]);
            data[k] = n > 0 ? Math.min(Math.round(n), 100000) : null;
          }
        }
        if (["any", "good", "like_new"].includes(body.condition)) data.condition = body.condition;
        if (body.areas && typeof body.areas === "object") {
          const areas = {};
          for (const [n, v] of Object.entries(body.areas).slice(0, 20)) {
            const o = {};
            if (v && v.off) o.off = true;
            const r = Number(v && v.radius_km);
            if (r > 0) o.radius_km = Math.max(1, Math.min(100, Math.round(r)));
            areas[String(n).slice(0, 60)] = o;
          }
          data.areas = areas;
        }
      } else {
        data.radius_km = Math.max(1, Math.min(100, Number(body.radius_km) || 30));
      }
      await env.DB.prepare(`INSERT INTO searches(kind, name, data, removed, updated_at) VALUES (?1, ?2, ?3, 0, ?4)
        ON CONFLICT(kind, name) DO UPDATE SET data=?3, removed=0, updated_at=?4`).bind(kind, name, JSON.stringify(data), now).run();
    } else if (req.method === "DELETE" && sm[2]) {
      const name = decodeURIComponent(sm[2]);
      await env.DB.prepare(`INSERT INTO searches(kind, name, data, removed, updated_at) VALUES (?1, ?2, '{}', 1, ?3)
        ON CONFLICT(kind, name) DO UPDATE SET removed=1, updated_at=?3`).bind(kind, name, now).run();
    } else {
      return json({ error: "method not allowed" }, 405);
    }
    const rep = await latestReport(env);
    return json(applyOverrides(rep?.searches, await overrides(env)));
  }

  return json({ error: "not found" }, 404);
}

// Daily tidy-up: photos past their retention (30 days in R2, 14 in the database) that aren't on the shortlist, and old listings
async function cleanup(env) {
  const keep = new Set((await env.DB.prepare("SELECT id FROM listings WHERE status='shortlisted'").all()).results.map((r) => r.id));
  await photos.cleanup(env, keep, Date.now() - RETENTION_DAYS[env.IMAGES ? "r2" : "d1"] * 86400e3);
  await env.DB.prepare("DELETE FROM listings WHERE status IN ('new','reported','sold') AND updated_at < datetime('now','-90 days')").run();
}

export default {
  async fetch(req, env) {
    try {
      return await handle(req, env);
    } catch (e) {
      return json({ error: String(e?.message || e) }, 500);
    }
  },
  async scheduled(_event, env, ctx) {
    ctx.waitUntil(cleanup(env));
  },
};

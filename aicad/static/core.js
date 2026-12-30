// State and helpers shared by every panel.

export const $ = id => document.getElementById(id);

export function el(tag, props = {}, ...kids) {
  const n = Object.assign(document.createElement(tag), props);
  n.append(...kids.filter(k => k != null && k !== false));
  return n;
}

export const button = (text, onclick, props = {}) => el('button', { type: 'button', textContent: text, onclick, ...props });
export const num = (v, d = 2) => Number(v.toFixed(d)).toLocaleString('en', { maximumFractionDigits: d });
export const swatch = c => el('i', { style: `background:${c}` });
export const pressed = (b, on) => b.setAttribute('aria-pressed', on);
export const isPressed = b => b.getAttribute('aria-pressed') === 'true';
export const parseNumber = text => parseFloat(String(text).replace(',', '.'));

export const S = {
  slug: 'main', name: '', versions: [], chat: [], view: 0, busy: false, switching: false, images: [], files: [], picked: [],
  locks: [], presets: {}, imports: [], setup: null, slicers: [], brief: '', against: null, material: 'PLA', check: null,
};
export const version = () => S.versions[S.view - 1];
export const versionUrl = (v, what) => `/api/versions/${v.id}/${what}?p=${S.slug}&rev=${v.rev}`;

export async function api(path, body) {
  const r = await fetch(path.startsWith('/') ? path : '/api/' + path, body === undefined ? {} : body instanceof File ? { method: 'POST', body }
    : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  if (!r.ok) {
    const detail = (await r.json().catch(() => null))?.detail;
    throw new Error(typeof detail === 'string' ? detail : detail?.[0]?.msg ? `${detail[0].loc.at(-1)}: ${detail[0].msg}` : `The server answered ${r.status}`);
  }
  return r.headers.get('content-type')?.includes('json') ? r.json() : r.text();
}

/** Fetch a file the server makes on request, so a failure can be shown in the page. */
export async function download(path) {
  const r = await fetch('/api/' + path);
  if (!r.ok) throw new Error((await r.json().catch(() => null))?.detail || `The server answered ${r.status}`);
  const name = /filename="?([^";]+)/.exec(r.headers.get('content-disposition') || '')?.[1] || path.split('/').pop();
  save(await r.blob(), name);
}

export function save(blob, name) {
  const a = el('a', { href: URL.createObjectURL(blob), download: name });
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 10000);
}

// Filled in by main.js, so panels can act on the app without importing it.
export const app = { viewer: null, view: null, send: null, flash: null, upsert: null };

/** Run a slow action from a button: disabled while it runs, errors shown next to it. */
export async function working(b, text, action) {
  const was = b.textContent;
  b.disabled = true;
  b.textContent = text;
  b.parentElement.querySelector('.error')?.remove();
  try { return await action(); } catch (e) {
    b.after(el('p', { className: 'error', role: 'alert', textContent: e.message.split('\n')[0] }));
  } finally { b.disabled = false; b.textContent = was; }
}

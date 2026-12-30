// The Parameters tab: sliders, locks, sweeps, presets, range tests and target finding.
import { $, S, api, app, button, download, el, num, parseNumber, pressed, swatch, version, working } from './core.js';
import { parseMesh } from './viewer.js';

const ICONS = {
  lock: '<rect x="3" y="7" width="10" height="7" rx="1.2"/><path d="M5 7V5a3 3 0 0 1 6 0v2"/>',
  play: '<path d="M4 3l9 5-9 5z"/>',
};
const icon = (name, title, onclick) => {
  const b = el('button', { type: 'button', className: 'icon', title, ariaLabel: title, onclick, innerHTML: `<svg viewBox="0 0 16 16">${ICONS[name]}</svg>` });
  pressed(b, false);
  return b;
};

let shape = '', rows = new Map(), dragging = null, sweeping = null;
const ranges = new Map(); // "slug.id.rev" -> test results
const key = v => `${S.slug}.${v.id}.${v.rev}`;

export function drawParams() {
  const specs = version().params;
  const sig = JSON.stringify([S.slug, specs.map(p => [p.name, p.kind, p.group, p.choices, p.unit, p.help])]);
  if (sig !== shape) {
    shape = sig;
    rows = new Map();
    const groups = Map.groupBy(specs, p => p.group || '');
    $('controls').replaceChildren(...[...groups].map(([g, ps]) =>
      el('fieldset', {}, g ? el('legend', { textContent: g }) : null, ...ps.map(paramRow))));
    if (!specs.length) $('controls').append(el('p', { textContent: 'This model has no parameters yet. Ask Claude to expose the dimensions you want to adjust.' }));
  }
  const tested = ranges.get(key(version()));
  for (const p of specs) {
    const row = rows.get(p.name);
    if (dragging !== p.name) row.set(p);
    row.lock(S.locks.includes(p.name));
    row.marks(p, tested?.[p.name]);
  }
  $('controls').inert = S.busy;
  $('controls').style.opacity = S.busy ? 0.55 : '';
  $('lock').hidden = !S.busy;
  drawHelpers();
}
$('controls').onsubmit = e => e.preventDefault();

function paramRow(spec) {
  const id = 'p-' + spec.name;
  const error = el('div', { className: 'error', hidden: true });
  const marks = el('div', { className: 'marks', hidden: true }), hint = el('div', { className: 'hint', hidden: true });
  const commit = value => commitParam(spec.name, value);
  const lockButton = icon('lock', `Lock ${spec.name}, so Claude can't change it`, () => {
    const names = S.locks.includes(spec.name) ? S.locks.filter(n => n !== spec.name) : [...S.locks, spec.name];
    S.locks = names;
    drawParams();
    api('locks', { names }).catch(e => app.flash(e.message));
  });
  const acts = el('span', { className: 'acts' }, lockButton);
  const label = el('label', { htmlFor: id, title: spec.help || '' }, spec.name, acts);
  let inputs, set, slider;
  if (spec.kind === 'bool') {
    const box = el('input', { type: 'checkbox', id, onchange: () => commit(box.checked) });
    inputs = [box];
    set = p => { box.checked = p.value; };
  } else if (spec.kind === 'choice') {
    const sel = el('select', { id, onchange: () => commit(spec.choices[sel.selectedIndex]) }, ...spec.choices.map(c => el('option', { textContent: c })));
    inputs = [sel];
    set = p => { sel.selectedIndex = spec.choices.indexOf(p.value); };
  } else if (spec.kind === 'text') {
    const box = el('input', { type: 'text', id, onchange: () => commit(box.value) });
    inputs = [box];
    set = p => { box.value = p.value; };
  } else {
    const box = el('input', { type: 'text', inputMode: 'decimal', className: 'number', id });
    slider = el('input', { type: 'range', ariaLabel: `${spec.name} slider` });
    const clean = v => (spec.kind === 'int' ? Math.round(v) : +(+v).toFixed(4));
    const show = v => { box.value = slider.value = clean(v); return preview(spec.name, clean(v)); };
    slider.oninput = () => { dragging = spec.name; show(slider.value); };
    slider.onchange = () => { dragging = null; commit(clean(slider.value)); };
    box.onchange = () => {
      const typed = parseNumber(box.value);
      if (!Number.isFinite(typed)) return drawParams();
      const lo = slider.min === '' ? -Infinity : +slider.min, hi = slider.max === '' ? Infinity : +slider.max;
      commit(clean(Math.min(hi, Math.max(lo, typed))));
    };
    const play = icon('play', `Sweep ${spec.name} through its range`, () => sweep(spec.name, slider, show, node, play));
    acts.append(play);
    inputs = [el('span', { className: 'value' }, box, spec.unit), slider];
    set = p => {
      const span = Math.max(Math.abs(p.value) * 2, 1);
      slider.min = Math.min(p.min ?? Math.min(0, p.value - span), p.value);
      slider.max = Math.max(p.max ?? p.value + span, p.value);
      slider.step = p.step ?? (p.kind === 'int' ? 1 : 'any');
      slider.value = p.value;
      box.value = p.value;
    };
  }
  const node = el('div', { className: 'param' }, label, ...inputs, marks, hint, error);
  hoverHighlight(label, spec.name);
  rows.set(spec.name, {
    set: p => { set(p); error.hidden = true; },
    lock: on => {
      node.classList.toggle('locked', on);
      pressed(lockButton, on);
      node.querySelectorAll('input, select').forEach(i => { i.disabled = on; });
    },
    marks: (p, tests) => {
      const bad = tests?.filter(t => t.error) || [];
      marks.hidden = !tests || !slider;
      hint.hidden = !bad.length;
      if (!tests) return;
      const lo = +slider?.min, hi = +slider?.max;
      if (slider) marks.replaceChildren(...tests.map(t => el('i', { className: t.error ? 'bad' : '', title: `${t.value}: ${t.error || 'builds'}`, style: `left:${((t.value - lo) / (hi - lo || 1)) * 100}%` })));
      hint.textContent = bad.length ? `Breaks at ${bad.map(t => (typeof t.value === 'boolean' ? (t.value ? 'on' : 'off') : t.value)).join(', ')}` : '';
      hint.title = bad.map(t => t.error).join('\n');
    },
    fail: (value, message) => {
      const ask = button('Ask Claude to fix this', () => app.send(`Setting "${spec.name}" to ${value} doesn't build:\n${message}\n\nMake the model handle that value, then set it.`));
      error.replaceChildren(`${value} doesn't build. ${message.split('\n')[0]}`, ask);
      error.hidden = false;
    },
  });
  return node;
}

// ---------------------------------------------------------------- previews

let wanted = null, running = null;
/** Build only the newest value; skip the ones in between. */
function preview(name, value) {
  wanted = { base: S.view, values: { [name]: value } };
  running ??= (async () => {
    while (wanted) {
      const job = wanted;
      wanted = null;
      try {
        const r = await api('preview', job);
        if ((dragging || sweeping) && S.view === job.base) { app.viewer.diff = null; app.viewer.setModel(parseMesh(r.mesh), r.steps); drawFacts(r); }
      } catch { /* reported when the slider is released */ }
    }
    running = null;
  })();
  return running;
}

export async function commitParam(name, value) {
  wanted = null;
  const base = S.view;
  try {
    const v = await api('params', { base, values: { [name]: value } });
    app.upsert(v);
    if (S.view === base) await app.view(v.id);
  } catch (e) {
    if (S.view !== base) return;
    await app.view(base);
    rows.get(name)?.fail(value, e.message);
  }
}

/** Move a slider across its range and back, without recording anything. */
async function sweep(name, slider, show, node, play) {
  if (sweeping) { sweeping = null; return; }
  sweeping = name;
  node.classList.add('playing');
  pressed(play, true);
  const from = +slider.value, lo = +slider.min, hi = +slider.max, base = S.view;
  const path = [[from, hi], [hi, lo], [lo, from]];
  for (const [a, b] of path) {
    const n = Math.max(2, Math.round((Math.abs(b - a) / (hi - lo || 1)) * 22));
    for (let i = 1; i <= n && sweeping === name && S.view === base; i++) {
      await Promise.all([show(a + ((b - a) * i) / n), new Promise(r => setTimeout(r, 45))]);
    }
  }
  sweeping = null;
  node.classList.remove('playing');
  pressed(play, false);
  if (S.view === base) app.view(base);
}

/** Resting on a name lights up the faces that parameter moves. */
const touched = new Map();
function hoverHighlight(label, name) {
  let timer;
  label.onmouseenter = () => {
    timer = setTimeout(async () => {
      if (S.busy || dragging || sweeping) return;
      const v = version(), p = v.params.find(q => q.name === name), k = key(v) + name;
      let value = null;
      if (p.kind === 'bool') value = !p.value;
      else if (p.kind === 'choice') value = p.choices.find(c => c !== p.value);
      else if (p.kind !== 'text') {
        const step = p.kind === 'int' ? 1 : p.step || Math.max(Math.abs(p.value) * 0.02, 0.05);
        value = p.max != null && p.value + step > p.max ? p.value - step : p.value + step;
      }
      if (value == null) return;
      if (!touched.has(k)) touched.set(k, api('affects', { base: v.id, values: { [name]: value } }).catch(() => null));
      const r = await touched.get(k);
      if (r && timer && version() === v && !dragging && !sweeping) app.viewer.setAffected(r.parts);
    }, 280);
  };
  label.onmouseleave = () => { clearTimeout(timer); timer = null; if (app.viewer.affected) app.viewer.setAffected(null); };
}

// ------------------------------------------------------------------- facts

let moving = null, showStep = () => {};
/** Move the parts smoothly from one point of the assembly to another. */
async function moveParts(from, to, seconds) {
  const me = moving = {}, start = performance.now(), base = S.view;
  for (let k = 0; k < 1;) {
    await new Promise(requestAnimationFrame);
    if (moving !== me || S.view !== base) return false;
    k = Math.min(1, (performance.now() - start) / 1000 / seconds);
    app.viewer.setExplode(from + (to - from) * k);
    showStep();
  }
  return true;
}

/** The building instructions, or a way to get them. */
function assembly(r, slide) {
  const steps = r.steps || [], n = steps.length, viewer = app.viewer;
  showStep = () => { slide.value = viewer.explode; };
  if (!n) {
    return el('div', { className: 'wide' }, button('Ask Claude for assembly steps', () => app.send('Add assembly steps for every part, in the order and directions they really go together. Don\'t change the shape of any part. If something can\'t be put together, tell me.'),
      { disabled: S.busy, title: 'Parts then move the way they really go together' }));
  }
  const rows = steps.map((s, i) => el('li', {}, button(s.note || `Add ${s.parts.join(', ')}`, () => moveParts((n - i) / n, (n - 1 - i) / n, 1.2), { title: 'Show this step' })));
  const play = button('Play assembly', async () => {
    if (await moveParts(viewer.explode, 1, 0.8)) await moveParts(1, 0, n * 1.2);
  });
  showStep = () => {
    slide.value = viewer.explode;
    const left = viewer.explode * n, now = left > 1e-6 ? n - Math.ceil(left - 1e-6) : -1;
    rows.forEach((row, i) => (i === now ? row.setAttribute('aria-current', 'step') : row.removeAttribute('aria-current')));
  };
  showStep();
  return el('div', { className: 'wide assembly' }, el('ol', {}, ...rows), play);
}

const DENSITY = { PLA: 1.24, ABS: 1.04 };
export function drawFacts(r = version()) {
  const facts = [], viewer = app.viewer;
  const add = (k, v) => facts.push(el('span', {}, k), el('span', {}, v));
  if (r.bbox) {
    add('Size', r.bbox.size.map(n => num(n, 1)).join(' × ') + ' mm');
    add('Volume', `${num(r.volume / 1000)} cm³`);
    const m = S.setup?.material || 'PLA';
    add(`Weight if solid ${m}`, `${num((r.volume / 1000) * DENSITY[m], 1)} g`);
    const prop = el('select', { ariaLabel: 'Object for scale' }, ...[['', 'None'], ['battery', 'AA battery'], ['coin', '1 euro coin'], ['card', 'Bank card']].map(([v, t]) => el('option', { value: v, textContent: t, selected: v === (viewer.prop || '') })));
    prop.onchange = () => viewer.setProp(prop.value);
    add('Show for scale', prop);
  }
  if (r.parts.length > 1) {
    const slide = el('input', { type: 'range', min: 0, max: 1, step: 0.01, value: viewer.explode, ariaLabel: 'Pull parts apart' });
    slide.oninput = () => { moving = null; viewer.setExplode(+slide.value); showStep(); };
    add('Pull parts apart', slide);
    facts.push(assembly(r, slide));
    r.parts.forEach((p, i) => {
      const box = el('input', { type: 'checkbox', checked: !viewer.hidden.has(p.name) });
      box.onchange = () => { box.checked ? viewer.hidden.delete(p.name) : viewer.hidden.add(p.name); viewer.rebuild(); };
      facts.push(el('label', { className: 'wide' }, box, viewer.parts[i]?.name === p.name ? swatch(viewer.parts[i].color) : null, p.name + (p.reference ? ' (not printed)' : '')));
    });
  }
  if (r.hardware?.length) {
    facts.push(el('h3', { className: 'wide', textContent: 'To buy' }));
    for (const h of r.hardware) add(h.name, `${h.count} ×`);
  }
  if (r.parts.length) for (const w of r.warnings) facts.push(el('p', { className: 'wide error', textContent: w }));
  $('facts').replaceChildren(...facts);
  $('facts').hidden = !facts.length;
}

// ----------------------------------------------------------------- helpers

let helperShape = '';
function drawHelpers() {
  const v = version(), numbers = v.params.filter(p => ['int', 'float'].includes(p.kind) && p.min != null && p.max != null);
  const sig = JSON.stringify([S.slug, S.presets, numbers.map(p => p.name), S.busy]);
  if (sig === helperShape) return;
  helperShape = sig;
  $('helpers').hidden = !v.params.length;
  const name = el('input', { type: 'text', className: 'wide', placeholder: 'Name', ariaLabel: 'Preset name', maxLength: 60 });
  const saveIt = button('Save these values', () => name.value.trim() ? api('presets', { base: S.view, name: name.value }).catch(e => app.flash(e.message)) : name.focus());
  name.onkeydown = e => { if (e.key === 'Enter') saveIt.click(); };
  const names = Object.keys(S.presets);
  const all = button('Download all as 3MF', () => working(all, 'Preparing', () => download(`batch/${S.view}.zip`)), { title: 'One print-ready file per preset, plus a table' });
  const presets = el('section', {}, el('h3', { textContent: 'Presets' }),
    el('div', { className: 'wrap' }, ...names.map(n => el('span', { className: 'preset' },
      button(n, e => working(e.target, n, () => usePreset(n)), { disabled: S.busy }),
      button('×', () => api('presets/delete', { text: n }), { title: `Delete ${n}`, ariaLabel: `Delete preset ${n}` })))),
    el('div', { className: 'wrap', style: names.length ? 'margin-top:8px' : '' }, name, saveIt, names.length ? all : null));

  const which = el('select', { ariaLabel: 'Parameter to change' }, ...numbers.map(p => el('option', { textContent: p.name })));
  const metric = el('select', { ariaLabel: 'Goal' }, ...[['weight', 'printed weight, g'], ['volume', 'volume, cm³'], ['x', 'size in X, mm'], ['y', 'size in Y, mm'], ['z', 'size in Z, mm']].map(([value, textContent]) => el('option', { value, textContent })));
  const target = el('input', { type: 'text', inputMode: 'decimal', ariaLabel: 'Target value' });
  const said = el('p', { className: 'quiet', role: 'status' });
  const find = button('Find it', () => working(find, 'Finding', async () => {
    const goal = parseNumber(target.value), base = S.view;
    if (!Number.isFinite(goal)) { target.focus(); return; }
    const r = await api('solve', { base, param: which.value, metric: metric.value, target: goal });
    said.textContent = r.near ? `${which.value} set to ${r.value}, which gives ${r.reached}.` : `Out of reach. ${which.value} can only give ${r.low} to ${r.high}.`;
    if (r.near && S.view === base) await commitParam(which.value, r.value);
  }), { disabled: S.busy });
  const solve = numbers.length ? el('section', {}, el('h3', { textContent: 'Hit a target' }),
    el('div', { className: 'wrap' }, 'Change', which, 'until', metric, 'is', target, find), said) : null;

  const testing = el('p', { className: 'quiet', id: 'range-status', role: 'status', textContent: 'Builds the part across every slider, and marks values that break it.' });
  const test = button('Test all sliders', () => working(test, 'Testing', async () => {
    const at = version(), r = await api(`ranges/${at.id}`, {});
    ranges.set(key(at), r);
    const tests = Object.values(r).flat(), bad = Object.entries(r).flatMap(([n, ts]) => ts.filter(t => t.error).map(t => `${n} = ${t.value}: ${t.error}`));
    testing.replaceChildren(bad.length ? `${bad.length} of ${tests.length} values break the part.` : `All ${tests.length} values build.`);
    if (bad.length) testing.append(' ', button('Ask Claude to fix them', () => app.send(`These slider values break the model. Make it work across the full range of every slider without changing the current shape, or tighten limits that make no sense:\n${bad.slice(0, 25).join('\n')}`)));
    if (version() === at) drawParams();
  }));
  $('helpers').replaceChildren(presets, ...(solve ? [solve] : []), el('section', {}, el('h3', { textContent: 'Slider limits' }), testing, el('div', { className: 'wrap' }, test)));
}

async function usePreset(n) {
  const known = new Set(version().params.map(p => p.name));
  const values = Object.fromEntries(Object.entries(S.presets[n]).filter(([k]) => known.has(k) && !S.locks.includes(k)));
  const v = await api('params', { base: S.view, values, label: `Preset ${n}` });
  app.upsert(v);
  await app.view(v.id);
}

export const rangeProgress = ({ done, total }) => { const p = $('range-status'); if (p) p.textContent = `Tested ${done} of ${total} values.`; };

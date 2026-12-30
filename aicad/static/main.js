import { $, S, api, app, button, el, isPressed, num, pressed, save, swatch, version, versionUrl } from './core.js';
import { drawFacts, drawParams, rangeProgress } from './params.js';
import { drawPrint, scheduleCheck } from './print.js';
import { Viewer, parseMesh } from './viewer.js';

// ------------------------------------------------------------------ viewer

const viewer = app.viewer = new Viewer($('canvas'), {
  onHover: h => { $('hover').hidden = !h; if (h) $('hover').textContent = describe(h); },
  onPick: p => { S.picked = p; drawRefs(); if (p.length) $('text').focus({ preventScroll: true }); },
});

const KINDS = { plane: 'Flat face', cylinder: 'Cylindrical face', cone: 'Conical face', sphere: 'Spherical face', torus: 'Rounded face', line: 'Straight edge', circle: 'Circular edge' };
function describe({ kind, info }) {
  const name = KINDS[info.kind] || (kind === 'edge' ? 'Curved edge' : 'Curved face');
  if (info.radius) return `${name}, ⌀${num(info.radius * 2)} mm`;
  if (info.length != null) return `${name}, ${num(info.length)} mm`;
  return info.area != null ? `${name}, ${num(info.area)} mm²` : name;
}
function refText({ kind, info, name }) {
  const at = info.center ? `, centre (${info.center.join(', ')})` : '';
  const more = Object.entries(info).filter(([k]) => !['kind', 'center'].includes(k)).map(([k, v]) => `${k} ${Array.isArray(v) ? `(${v.join(', ')})` : v}`).join(', ');
  return `${info.kind} ${kind} on "${name}"${at}, ${more}`;
}

const meshes = new Map();
function loadMesh(v) {
  const key = versionUrl(v, 'mesh');
  if (!meshes.has(key)) {
    const p = api(key).then(parseMesh);
    p.catch(() => meshes.delete(key));
    meshes.set(key, p);
    if (meshes.size > 60) meshes.delete(meshes.keys().next().value);
  }
  return meshes.get(key);
}

let framed = null; // size the camera was last fitted to
async function view(id) {
  if (!S.versions[id - 1]) return;
  S.view = id;
  const v = version();
  drawHistory();
  drawParams();
  drawFacts();
  markViewing();
  loadSource();
  scheduleCheck();
  if (!$('print').hidden) drawPrint();
  $('side').querySelector('footer').classList.toggle('off', !v.bbox);
  document.querySelectorAll('[data-fmt]').forEach(a => { a.href = `/api/export/${v.id}.${a.dataset.fmt}`; });
  $('drawing').href = `/api/drawing/${v.id}`;
  const parts = await loadMesh(v);
  if (version() !== v) return; // scrubbed on while loading
  viewer.diff = null;
  viewer.setModel(parts, v.steps);
  drawFacts();
  S.picked = [];
  drawRefs();
  $('empty').hidden = parts.length > 0;
  const size = v.bbox && Math.hypot(...v.bbox.size);
  if (size && (!framed || size / framed > 1.5 || size / framed < 0.6)) { viewer.look(framed ? null : 'iso'); framed = size; }
  updateSection();
  if (isPressed($('compare'))) compare();
  if (isPressed($('walls'))) walls();
  for (const n of [id - 1, id + 1]) if (S.versions[n - 1]) loadMesh(S.versions[n - 1]).catch(() => {});
}

document.querySelectorAll('[data-view]').forEach(b => { b.onclick = () => viewer.look(b.dataset.view); });
$('fit').onclick = () => viewer.look();

let flip = false;
function updateSection() {
  const on = isPressed($('section'));
  $('section-bar').hidden = !on;
  const at = viewer.setSection(on ? { axis: $('section-axis').value, pos: +$('section-pos').value, flip } : null);
  $('section-out').textContent = at == null ? '' : `${num(at, 1)} mm`;
}
$('section').onclick = () => { pressed($('section'), !isPressed($('section'))); updateSection(); };
$('section-axis').onchange = $('section-pos').oninput = updateSection;
$('section-flip').onclick = () => { flip = !flip; updateSection(); };

/** Compare and Walls both take over the surface and the legend, so only one is on. */
function only(id) {
  const on = !isPressed($(id));
  for (const other of ['compare', 'walls']) pressed($(other), other === id && on);
  viewer.painted = null;
  viewer.setDiff(null);
  $('legend').hidden = !on;
  return on;
}

const against = v => (S.against && S.against !== v.id && S.versions[S.against - 1] ? S.against : v.parent);
async function compare() {
  const v = version(), legend = $('legend'), other = against(v);
  const pick = el('select', { ariaLabel: 'Compare with version' }, el('option', { value: '', textContent: v.parent ? `version ${v.parent}, where it came from` : 'choose a version' }),
    ...S.versions.filter(o => o.id !== v.id).map(o => el('option', { value: o.id, textContent: `version ${o.id}, ${o.star || o.label}`.slice(0, 48), selected: o.id === S.against })));
  pick.onchange = () => { S.against = +pick.value || null; compare(); if (isPressed($('changes'))) drawPatch(); };
  const say = (...bits) => legend.replaceChildren(...bits, pick);
  if (!other) { viewer.setDiff(null); return say('Compare with'); }
  say('Comparing with');
  try {
    const d = await api(`diff?a=${other}&b=${v.id}`);
    if (version() !== v || !isPressed($('compare')) || against(v) !== other) return;
    viewer.setDiff(d);
    const size = mm3 => (mm3 < 1000 ? `${num(mm3, 0)} mm³` : `${num(mm3 / 1000)} cm³`);
    if (!d.added.length && !d.removed.length) say('Same shape as');
    else say(...(d.added.length ? [swatch('#2f5fd0'), `Added ${size(d.addedVolume)}`] : []), ...(d.removed.length ? [swatch('#d9531e'), `Removed ${size(d.removedVolume)}`] : []), ' since');
  } catch (e) { if (version() === v) say(`Couldn't compare. ${e.message.split('\n')[0]}`); }
}
$('compare').onclick = () => { if (only('compare')) compare(); };

const WALL = { thin: [0.76, 0.2, 0.06], slim: [0.9, 0.6, 0.08], fine: [0.52, 0.66, 0.74], thick: [0.24, 0.37, 0.47] };
async function walls() {
  const v = version(), legend = $('legend'), lw = S.setup.nozzle * 1.125, limits = [lw * 1.9, lw * 2.9, 8];
  if (!v.bbox) { legend.textContent = 'Nothing to measure yet'; return; }
  legend.textContent = 'Measuring walls';
  try {
    const r = await api(`thickness/${v.id}`);
    if (version() !== v || !isPressed($('walls'))) return;
    const floats = b64 => new Float32Array(Uint8Array.from(atob(b64), c => c.charCodeAt(0)).buffer);
    viewer.setPaint(r.parts.map(p => {
      const t = floats(p.thickness), colors = new Float32Array(t.length * 9);
      t.forEach((mm, i) => {
        const k = Math.min(1, Math.max(0, (mm - limits[1]) / (limits[2] - limits[1])));
        const c = mm < limits[0] ? WALL.thin : mm < limits[1] ? WALL.slim : WALL.fine.map((a, j) => a + (WALL.thick[j] - a) * k);
        for (let j = 0; j < 9; j++) colors[i * 9 + j] = c[j % 3] ** 2.2;
      });
      return { name: p.name, positions: floats(p.positions), normals: floats(p.normals), colors };
    }));
    const css = c => `rgb(${c.map(x => x * 255).join(' ')})`;
    legend.replaceChildren(swatch(css(WALL.thin)), `Under 2 lines (${num(limits[0], 1)} mm)`, swatch(css(WALL.slim)), `Under 3 lines (${num(limits[1], 1)} mm)`, swatch(css(WALL.fine)), 'Good', swatch(css(WALL.thick)), '8 mm or more');
  } catch (e) { legend.textContent = `Couldn't measure the walls. ${e.message.split('\n')[0]}`; }
}
$('walls').onclick = () => { if (only('walls')) walls(); };

// ------------------------------------------------------- drawing on the view

const ink = $('ink'), pen = ink.getContext('2d');
let strokes = [];
function inkMode(on) {
  pressed($('draw'), on);
  ink.hidden = $('draw-bar').hidden = !on;
  strokes = [];
  if (on) {
    $('section-bar').hidden = true;
    ink.width = ink.clientWidth * devicePixelRatio;
    ink.height = ink.clientHeight * devicePixelRatio;
    Object.assign(pen, { strokeStyle: '#d9481c', lineWidth: 4 * devicePixelRatio, lineCap: 'round', lineJoin: 'round' });
  } else updateSection();
}
$('draw').onclick = () => inkMode(!isPressed($('draw')));
ink.onpointerdown = e => { ink.setPointerCapture(e.pointerId); strokes.push([[e.clientX, e.clientY]]); pen.beginPath(); pen.moveTo(e.offsetX * devicePixelRatio, e.offsetY * devicePixelRatio); };
ink.onpointermove = e => {
  if (!ink.hasPointerCapture(e.pointerId)) return;
  strokes.at(-1).push([e.clientX, e.clientY]);
  pen.lineTo(e.offsetX * devicePixelRatio, e.offsetY * devicePixelRatio);
  pen.stroke();
};
$('ink-clear').onclick = () => inkMode(true);
$('ink-done').onclick = () => {
  if (strokes.length) {
    S.images.push(viewer.snapshot(ink));
    // Say where on the part each stroke lies, so the picture can be matched to coordinates.
    S.ink = strokes.map((s, i) => {
      const spots = [0, 0.2, 0.4, 0.6, 0.8, 1].map(k => viewer.hit({ clientX: s[Math.round(k * (s.length - 1))][0], clientY: s[Math.round(k * (s.length - 1))][1] })).filter(Boolean);
      const mid = s.reduce((a, p) => [a[0] + p[0] / s.length, a[1] + p[1] / s.length], [0, 0]), inside = viewer.hit({ clientX: mid[0], clientY: mid[1] });
      const at = h => `(${h.point.toArray().map(x => x.toFixed(1)).join(', ')}) on "${h.name}"`;
      return `red stroke ${i + 1} drawn on the attached view${spots.length ? `, crossing ${spots.map(at).join('; ')}` : ', beside the part'}${inside ? `; the middle of the stroke is over ${at(inside)}` : ''}`;
    });
  }
  inkMode(false);
  drawRefs();
  $('text').focus();
};

// -------------------------------------------------------------------- code

let saved = '';
const dirty = () => $('source').value !== saved;
function codeButtons() { $('build').disabled = !dirty() || S.busy; $('revert').disabled = !dirty(); }
async function loadSource(force) {
  const v = version();
  if ($('code').hidden) return;
  if (isPressed($('changes'))) drawPatch();
  if (dirty() && !force) return;
  const text = await api(versionUrl(v, 'source'));
  if (version() !== v) return;
  const top = $('source').scrollTop;
  $('source').value = text;
  saved = $('source').value;
  $('source').scrollTop = top;
  $('code-error').hidden = true;
  codeButtons();
}
$('source').oninput = codeButtons;
$('source').onkeydown = e => {
  if ((e.metaKey || e.ctrlKey) && (e.key === 's' || e.key === 'Enter')) { e.preventDefault(); if (!$('build').disabled) $('build').click(); }
};
$('revert').onclick = () => loadSource(true);
$('build').onclick = async () => {
  $('build').disabled = true;
  try {
    const v = await api('code', { base: S.view, source: $('source').value });
    saved = $('source').value;
    upsert(v);
    await view(v.id);
  } catch (e) { $('code-error').textContent = e.message; $('code-error').hidden = false; }
  codeButtons();
};
const chosen = () => { const t = $('source'); return t.value.slice(t.selectionStart, t.selectionEnd).trim(); };
document.addEventListener('selectionchange', () => { $('promote').disabled = S.busy || dirty() || !/^-?\d*\.?\d+$/.test(chosen()); });
$('promote').onclick = () => {
  const t = $('source'), before = t.value.slice(0, t.selectionStart).split('\n'), line = t.value.split('\n')[before.length - 1];
  send(`On line ${before.length} of model.py, \`${line.trim()}\`, turn the value ${chosen()} into an adjustable parameter with a clear name and sensible limits. Keep the shape as it is now.`);
};
$('changes').onclick = () => {
  const on = !isPressed($('changes'));
  pressed($('changes'), on);
  $('patch').hidden = !on;
  $('source').hidden = on;
  if (on) drawPatch(); else loadSource();
};

async function drawPatch() {
  const v = version(), other = S.versions[(against(v) || 0) - 1];
  if (!other) { $('patch').replaceChildren(el('span', { className: 'skip', textContent: 'This is a starting point, so there is nothing to compare it with.' })); return; }
  const [a, b] = (await Promise.all([api(versionUrl(other, 'source')), api(versionUrl(v, 'source'))])).map(t => t.replace(/\n$/, '').split('\n'));
  if (version() !== v) return;
  // Longest common subsequence, after trimming what is equal at both ends.
  let start = 0, end = 0;
  while (start < Math.min(a.length, b.length) && a[start] === b[start]) start++;
  while (end < Math.min(a.length, b.length) - start && a.at(-1 - end) === b.at(-1 - end)) end++;
  const x = a.slice(start, a.length - end), y = b.slice(start, b.length - end);
  const t = Array.from({ length: x.length + 1 }, () => new Uint16Array(y.length + 1));
  for (let i = x.length - 1; i >= 0; i--) for (let j = y.length - 1; j >= 0; j--) t[i][j] = x[i] === y[j] ? t[i + 1][j + 1] + 1 : Math.max(t[i + 1][j], t[i][j + 1]);
  const out = a.slice(0, start).map(l => [' ', l]);
  for (let i = 0, j = 0; i < x.length || j < y.length;) {
    if (i < x.length && j < y.length && x[i] === y[j]) { out.push([' ', x[i]]); i++; j++; }
    else if (i < x.length && (j >= y.length || t[i + 1][j] >= t[i][j + 1])) out.push(['-', x[i++]]);
    else out.push(['+', y[j++]]);
  }
  out.push(...a.slice(a.length - end).map(l => [' ', l]));
  const near = i => out.slice(Math.max(0, i - 2), i + 3).some(([k]) => k !== ' ');
  const lines = [el('span', { className: 'skip', textContent: `Version ${other.id} to version ${v.id}` })];
  let gap = false;
  out.forEach(([k, l], i) => {
    if (!near(i)) { if (!gap) lines.push(el('span', { className: 'skip', textContent: '⋯' })); gap = true; return; }
    gap = false;
    lines.push(el('span', { className: k === '+' ? 'add' : k === '-' ? 'del' : '', textContent: `${k} ${l}` }));
  });
  $('patch').replaceChildren(...lines);
}

function tab(name) {
  for (const t of ['params', 'print', 'code']) {
    $('tab-' + t).setAttribute('aria-selected', t === name);
    $(t).hidden = t !== name;
  }
  document.body.classList.toggle('coding', name === 'code');
  if (name === 'code') loadSource();
  if (name === 'print') drawPrint();
}
for (const t of ['params', 'print', 'code']) $('tab-' + t).onclick = () => tab(t);

// ----------------------------------------------------------------- history

const WHO = { claude: 'by Claude', param: 'by you, with a slider', code: 'by you, in code', start: 'the starting point' };
const svg = (tag, attrs) => { const n = document.createElementNS('http://www.w3.org/2000/svg', tag); for (const k in attrs) n.setAttribute(k, attrs[k]); return n; };
let gap = 92;

function drawHistory() {
  const rule = $('rule'), n = S.versions.length, width = rule.clientWidth;
  gap = Math.min(92, (width - 80) / Math.max(n - 1, 1));
  const x = id => 40 + (id - 1) * gap;
  const s = svg('svg', { 'aria-hidden': 'true' });
  const every = Math.max(1, Math.ceil(26 / gap));
  const shots = [];
  for (const v of S.versions) {
    const on = v.id === S.view, big = v.kind === 'claude' || v.kind === 'start';
    s.append(svg('line', { class: `tick by-${v.kind}`, x1: x(v.id), x2: x(v.id), y1: 0, y2: big ? 26 : 12 }));
    if (v.star && !on) s.append(svg('path', { class: 'flag', d: `M${x(v.id)} 1h11l-3 4 3 4h-11z` }));
    if (on || (v.id % every === 0 && Math.abs(v.id - S.view) * gap > 22) || (v.id === 1 && every > 1 && (S.view - 1) * gap > 22)) {
      const t = svg('text', { x: x(v.id) + 11, y: 24, class: on ? 'on' : '' });
      t.textContent = v.id;
      s.append(t);
    }
    if (v.parent && v.parent !== v.id - 1) { // continued from an earlier version
      const a = x(v.parent), b = x(v.id), h = Math.min(18, 6 + (b - a) / 12);
      s.append(svg('path', { class: 'arc', d: `M${a} 28 C${a} ${28 + h}, ${b} ${28 + h}, ${b} 28` }));
    }
    if (on || gap >= 78 || (Math.abs(v.id - S.view) * gap >= 78 && Math.round((v.id - S.view) % Math.ceil(78 / gap)) === 0))
      shots.push(el('img', { className: 'shot' + (on ? ' on' : ''), alt: '', src: versionUrl(v, 'thumb'), style: `left:${x(v.id)}px` }));
  }
  rule.replaceChildren(s, ...shots, el('div', { className: 'head', style: `left:${x(S.view)}px` }));
  const v = version();
  rule.ariaValueNow = v.id;
  rule.ariaValueMax = n;
  rule.ariaValueText = `Version ${v.id}, ${v.star || v.label}`;
  const when = new Date(v.time * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  const older = v.id < n && !S.playing ? ' Changes made here continue from this version. Later ones are kept.' : '';
  if (!$('now').querySelector('input')) $('now').replaceChildren(el('b', { textContent: v.star || v.label }), el('span', { textContent: ` ${v.star ? `${v.label}, ` : ''}${WHO[v.kind]}, ${when}.${older}` }));
  $('star').textContent = v.star ? 'Rename version' : 'Name this version';
}

$('star').onclick = () => {
  const v = version(), box = el('input', { type: 'text', value: v.star || '', placeholder: 'Sent to print', ariaLabel: 'Name for this version', maxLength: 60 });
  $('now').replaceChildren(box);
  box.focus();
  let done = false;
  const finish = keep => {
    if (done) return;
    done = true;
    box.remove();
    if (keep && box.value.trim() !== (v.star || '')) api(`versions/${v.id}/star`, { text: box.value }).then(u => { upsert(u); drawHistory(); }).catch(e => flash(e.message));
    drawHistory();
  };
  box.onblur = () => finish(true);
  box.onkeydown = e => { if (e.key === 'Enter') finish(true); if (e.key === 'Escape') finish(false); };
};

/** Step through the versions that led here, turning slowly. */
async function play() {
  if (S.playing) { S.playing = false; return; }
  const last = S.view, path = [];
  for (let v = version(); v; v = S.versions[v.parent - 1]) path.unshift(v);
  if (path.length < 2) return;
  S.playing = true;
  $('play').textContent = 'Stop';
  await Promise.all(path.map(v => loadMesh(v).catch(() => {})));
  viewer.controls.autoRotate = true;
  viewer.controls.autoRotateSpeed = 5;
  const pause = Math.max(350, Math.min(900, 14000 / path.length));
  const spin = () => { if (S.playing) { viewer.controls.update(); requestAnimationFrame(spin); } };
  spin();
  for (const v of path) {
    if (!S.playing) break;
    await view(v.id);
    await new Promise(r => setTimeout(r, v === path.at(-1) ? pause + 900 : pause));
  }
  viewer.controls.autoRotate = false;
  S.playing = false;
  $('play').textContent = 'Play history';
  await view(last);
}
$('play').onclick = play;
$('film').onclick = async () => {
  if (S.playing) return;
  const type = ['video/mp4', 'video/webm'].find(t => MediaRecorder.isTypeSupported(t)), chunks = [];
  const recorder = new MediaRecorder($('canvas').captureStream(30), { mimeType: type, videoBitsPerSecond: 8e6 });
  recorder.ondataavailable = e => chunks.push(e.data);
  recorder.onstop = () => save(new Blob(chunks, { type }), `${S.name.replace(/\W+/g, '-').toLowerCase()}-history.${type.split('/')[1]}`);
  recorder.start();
  $('film').disabled = true;
  $('film').textContent = 'Recording';
  await play();
  recorder.stop();
  $('film').disabled = false;
  $('film').textContent = 'Save video';
};

function scrub(e) {
  const r = $('rule').getBoundingClientRect();
  const id = Math.min(S.versions.length, Math.max(1, Math.round((e.clientX - r.left - 40) / gap) + 1));
  if (id !== S.view) view(id);
}
$('rule').onpointerdown = e => { S.playing = false; $('rule').setPointerCapture(e.pointerId); scrub(e); };
$('rule').onpointermove = e => { if ($('rule').hasPointerCapture(e.pointerId)) scrub(e); };
new ResizeObserver(() => S.view && drawHistory()).observe($('rule'));

addEventListener('keydown', e => {
  if (e.key === 'Escape' && isPressed($('draw'))) inkMode(false);
  if ($('gallery').open || e.target.matches('textarea, select, input:not([type=checkbox])')) return;
  const mod = e.metaKey || e.ctrlKey;
  const go = !mod && e.key === 'ArrowLeft' ? S.view - 1 : !mod && e.key === 'ArrowRight' ? S.view + 1
    : e.key === 'Home' ? 1 : e.key === 'End' ? S.versions.length : mod && !e.shiftKey && e.key === 'z' ? version()?.parent : 0;
  if (go) { e.preventDefault(); view(go); } else if (!mod && e.key === 'f') viewer.look();
});

// -------------------------------------------------------------------- chat

const IDEAS = {
  part: ['Split the housing into a base and a bolted cap', 'Lighten the base with pockets underneath', 'Add a second bearing seat on the back'],
  blank: ['A wall hook for headphones, two screw holes', 'A snap-lid box for a 60 × 40 mm circuit board', 'A knurled knob for a 6 mm D-shaft'],
};
const TOOLS = {
  Read: 'Read the model', Edit: 'Edited the model', Write: 'Wrote the model', look: 'Looked from', inspect_model: 'Measured', api_help: 'Checked build123d for',
  read_version: 'Looked at version', test_ranges: 'Tested the sliders', save_print_result: 'Set clearance to',
};

function rich(text) {
  const p = el('p');
  for (const bit of text.trim().split(/(\*\*[^*]+\*\*|`[^`]+`)/)) {
    if (/^\*\*.+\*\*$/.test(bit)) p.append(el('strong', { textContent: bit.slice(2, -2) }));
    else if (/^`.+`$/.test(bit)) p.append(el('code', { textContent: bit.slice(1, -1) }));
    else p.append(bit);
  }
  return p;
}

function message(m) {
  if (m.role === 'note') return el('p', { className: 'note', textContent: m.text });
  if (m.role === 'user') {
    const refs = m.refs.length ? el('small', { textContent: `With ${m.refs.length} ${m.refs.length > 1 ? 'references' : 'reference'} on version ${m.base}` }) : null;
    const state = m.state === 'waiting' ? el('div', { className: 'row' }, 'Next in line', button('Cancel', () => api('unsend', { text: m.id }))) : m.state === 'cancelled' ? el('div', { className: 'row' }, 'Not sent') : null;
    return el('div', { className: `user ${m.state || ''}` }, m.text, ...m.images.map(src => el('img', { src, alt: 'Attached image' })), refs, m.variants ? el('small', { textContent: `${m.variants} options` }) : null, state);
  }
  const node = el('div', { className: 'claude' }), steps = [];
  for (const b of m.blocks) {
    if (b.type === 'text' && b.text.trim()) node.append(rich(b.text));
    else if (b.type === 'error') node.append(el('p', { className: 'error', textContent: b.text }));
    else if (b.type === 'note') node.append(el('p', { className: 'note', textContent: b.text }));
    else if (b.type === 'tool') steps.push(`${TOOLS[b.name] || b.name}${b.input ? ' ' + b.input : ''}`);
    else if (b.type === 'version') {
      const btn = el('button', { type: 'button', className: 'made', onclick: () => view(b.id) },
        el('img', { src: versionUrl({ id: b.id, rev: 0 }, 'thumb'), alt: '' }), el('div', {}, b.label, el('span', { textContent: `Version ${b.id}` })));
      btn.dataset.version = b.id;
      if (!b.variant) node.append(btn);
      else {
        let grid = node.querySelector('.options');
        if (!grid) node.append(grid = el('div', { className: 'options' }));
        grid.append(btn);
      }
    }
  }
  if (m.done && steps.length) node.append(el('details', {}, el('summary', { textContent: `${steps.length} ${steps.length > 1 ? 'steps' : 'step'}` }), ...steps.map(t => el('p', { textContent: t }))));
  return node;
}

const nodes = new Map();
function putMessage(m, move) {
  const log = $('log'), stick = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
  const i = S.chat.findIndex(c => c.id === m.id);
  if (move && i >= 0) { S.chat.splice(i, 1); nodes.get(m.id)?.remove(); nodes.delete(m.id); }
  if (i < 0 || move) S.chat.push(m); else S.chat[i] = m;
  const node = message(m), old = nodes.get(m.id);
  if (old) old.replaceWith(node); else log.append(node);
  nodes.set(m.id, node);
  drawIdeas();
  markViewing();
  if (stick || m.role === 'user') log.scrollTop = log.scrollHeight;
}

function drawIdeas() {
  $('log').querySelector('.ideas')?.remove();
  const last = S.chat.at(-1);
  if (last && last.role !== 'note') return;
  const ideas = S.versions.at(-1)?.parts.length ? IDEAS.part : IDEAS.blank;
  $('log').append(el('div', { className: 'ideas' }, el('p', { textContent: 'Try one of these, or describe your own.' }),
    ...ideas.map(t => button(t, () => { $('text').value = t; $('text').focus(); }))));
}

function markViewing() {
  document.querySelectorAll('.made').forEach(b => b.classList.toggle('viewing', +b.dataset.version === S.view));
}

function drawRefs() {
  const chip = (onclick, ...kids) => el('button', { type: 'button', className: 'chip', title: 'Remove', onclick }, ...kids, ' ×');
  $('refs').replaceChildren(
    ...S.picked.map((h, i) => chip(() => viewer.unpick(i), describe(h))),
    ...S.images.map((src, i) => chip(() => { S.images.splice(i, 1); S.ink = null; drawRefs(); }, el('img', { src, alt: 'Attached image' }))),
    ...S.files.map((f, i) => chip(() => { S.files.splice(i, 1); drawRefs(); }, f)));
  $('pointing').hidden = !S.picked.length;
  measure();
}

let measuring = 0;
async function measure() {
  const turn = ++measuring, [a, b] = S.picked;
  $('measured').textContent = S.picked.length === 1 ? 'Click a second one to measure' : '';
  if (viewer.measure) viewer.setMeasure(null);
  if (S.picked.length !== 2) return;
  try {
    const pick = ({ part, kind, index }) => ({ part, kind, index });
    const m = await api('measure', { base: S.view, a: pick(a), b: pick(b) });
    if (turn !== measuring) return;
    const bits = [`${num(m.distance)} mm apart`];
    if (m.centres != null) bits.push(`${num(m.centres)} mm between centres`);
    if (m.angle) bits.push(`${num(m.angle, 1)}°`);
    $('measured').textContent = bits.join(', ');
    if (m.distance > 0) viewer.setMeasure(m.points);
  } catch { if (turn === measuring) $('measured').textContent = ''; }
}
$('explain').onclick = () => send('Explain what this is for, and which parameters control it. Don\'t change anything.');

async function addFiles(files) {
  for (const f of files) {
    if (/\.(step|stp)$/i.test(f.name)) {
      try { S.files.push((await api(`import?name=${encodeURIComponent(f.name)}`, f)).name); } catch (e) { flash(e.message); }
    } else if (f.type.startsWith('image/')) {
      const bmp = await createImageBitmap(f), k = Math.min(1, 1568 / Math.max(bmp.width, bmp.height));
      const c = el('canvas', { width: Math.round(bmp.width * k), height: Math.round(bmp.height * k) });
      c.getContext('2d').drawImage(bmp, 0, 0, c.width, c.height);
      S.images.push(c.toDataURL('image/jpeg', 0.9));
    } else flash(`${f.name} can't be attached. Use an image or a STEP file.`);
  }
  drawRefs();
}
$('attach').onclick = () => $('file').click();
$('file').onchange = () => { addFiles([...$('file').files]); $('file').value = ''; };
$('text').onpaste = e => { if (e.clipboardData.files.length) { e.preventDefault(); addFiles([...e.clipboardData.files]); } };
for (const zone of [$('chat'), $('stage')]) {
  zone.ondragover = e => e.preventDefault();
  zone.ondrop = e => { e.preventDefault(); addFiles([...e.dataTransfer.files]); };
}

async function send(text) {
  if (S.switching || !text.trim()) return;
  try {
    const refs = [...S.picked.map(refText), ...(S.ink || []), ...S.files.map(f => `the attached STEP file "${f}"`)];
    await api('chat', { base: S.view, text, refs, images: S.images, camera: viewer.cameraState(), variants: isPressed($('takes')) ? 3 : 0 });
    if ($('text').value === text) $('text').value = '';
    pressed($('takes'), false);
    S.images = [];
    S.files = [];
    S.ink = null;
    viewer.picked = S.picked = [];
    viewer.drawMarks();
    drawRefs();
  } catch (e) { flash(e.message); }
}
function flash(text) { $('log').append(el('p', { className: 'error', role: 'alert', textContent: text })); $('log').scrollTop = $('log').scrollHeight; }
$('composer').onsubmit = e => { e.preventDefault(); send($('text').value); };
$('text').onkeydown = e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send($('text').value); } };
$('takes').onclick = () => pressed($('takes'), !isPressed($('takes')));
$('stop').onclick = () => { $('status').textContent = 'Stopping'; api('stop', {}).catch(e => flash(e.message)); };
$('model').onchange = () => api('model', { text: $('model').value }).catch(e => flash(e.message));

// ------------------------------------------------------------------- parts

async function switchPart(path) {
  if (S.switching) return;
  S.switching = true;
  $('new').disabled = $('send').disabled = true;
  $('gallery').close();
  try { await api(path, {}); await load(); $('text').focus(); } catch (e) { flash(e.message); }
  S.switching = false;
  $('new').disabled = S.busy;
  $('send').disabled = false;
}
$('new').onclick = () => switchPart('parts');
$('project').onclick = async () => {
  $('new-name').value = S.name;
  $('gallery').showModal();
  const parts = await api('parts');
  $('shelf').replaceChildren(...parts.map(p => el('button', { type: 'button', className: p.slug === S.slug ? 'open' : '', disabled: S.busy && p.slug !== S.slug, onclick: () => (p.slug === S.slug ? $('gallery').close() : switchPart(`parts/${p.slug}/open`)) },
    el('img', { src: `/api/versions/${p.last}/thumb?p=${p.slug}&rev=${p.rev}`, alt: '' }), p.name, el('small', { textContent: `${p.versions} ${p.versions > 1 ? 'versions' : 'version'}, ${new Date(p.time * 1000).toLocaleDateString()}` }))));
};
$('gallery-close').onclick = () => $('gallery').close();
$('rename').onsubmit = e => { e.preventDefault(); api('name', { text: $('new-name').value }).then(() => $('gallery').close()).catch(x => flash(x.message)); };
function setName(name) { S.name = name; $('name').textContent = name; document.title = `${name}, aicad`; }

function setBusy(busy) {
  if (busy && !S.busy) $('status').textContent = 'Starting';
  S.busy = busy;
  $('stop').hidden = !busy;
  $('model').hidden = busy;
  $('send').textContent = busy ? 'Queue' : 'Send';
  $('new').disabled = busy;
  $('status').hidden = !busy;
  codeButtons();
  if (S.view) drawParams();
}

// ------------------------------------------------------------- live updates

function upsert(v) { S.versions[v.id - 1] = v; }

const EVENTS = {
  version({ version: v }) {
    const follow = S.view === v.parent || S.view === v.id;
    upsert(v);
    if (follow && !S.playing) view(v.id); else drawHistory();
  },
  update({ version: v }) { upsert(v); drawHistory(); },
  chat({ item, move }) { putMessage(item, move); },
  delta({ id, block, text }) {
    const m = S.chat.find(c => c.id === id);
    if (m?.blocks[block]) { m.blocks[block].text += text; putMessage(m); }
  },
  status({ text }) { $('status').textContent = text; },
  busy({ busy }) { setBusy(busy); },
  name({ name }) { setName(name); },
  locks({ locks }) { S.locks = locks; drawParams(); },
  presets({ presets }) { S.presets = presets; drawParams(); },
  imports({ imports }) { S.imports = imports; },
  setup({ setup }) { S.setup = setup; scheduleCheck(); if (!$('print').hidden) drawPrint(); },
  ranges: rangeProgress,
  reload() { if (!S.switching) load(); },
};

Object.assign(app, { view, send, flash, upsert });

async function load() {
  const s = await api('state');
  const same = s.slug === S.slug && S.view;
  Object.assign(S, { slug: s.slug, versions: s.versions, chat: [], locks: s.locks, presets: s.presets, imports: s.imports, setup: s.setup, slicers: s.slicers, brief: s.brief });
  if (!same) {
    framed = null;
    Object.assign(S, { against: null, images: [], files: [], ink: null, view: 0 });
    Object.assign(viewer, { explode: 0 });
    viewer.hidden.clear();
    saved = $('source').value = '';
  }
  setName(s.name);
  nodes.clear();
  $('log').replaceChildren();
  s.chat.forEach(m => putMessage(m));
  drawIdeas();
  $('model').replaceChildren(...s.models.map(m => el('option', { value: m, textContent: m[0].toUpperCase() + m.slice(1), selected: m === s.model })));
  setBusy(s.busy);
  await view(S.versions[S.view - 1] ? S.view : S.versions.length);
  $('log').scrollTop = $('log').scrollHeight;
}

const events = new EventSource('/api/events');
events.onopen = () => load().catch(e => flash(e.message)); // also after a reconnect
events.onmessage = e => { const d = JSON.parse(e.data); EVENTS[d.type]?.(d); };

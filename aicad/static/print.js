// The Print tab: checks, estimates, printer setup and handing over to a slicer.
import { $, S, api, app, button, download, el, num, parseNumber, version, working } from './core.js';

const PRINTERS = {
  'Bambu P1, X1 or A1': [256, 256, 256], 'Bambu A1 mini': [180, 180, 180], 'Prusa MK4 or MK3': [250, 210, 220],
  'Prusa Mini': [180, 180, 180], 'Creality Ender 3': [220, 220, 250], 'Creality K1': [220, 220, 250], 'Voron 300': [300, 300, 280],
};
let look = false, timer, shown = null;

const open = () => !$('print').hidden;
const hoursText = h => (h < 1 ? `${Math.max(5, Math.round(h * 12) * 5)} min` : `${num(h, h < 10 ? 1 : 0)} h`);

/** Check the version on screen once scrubbing settles. */
export function scheduleCheck() {
  clearTimeout(timer);
  S.check = null;
  shown = null;
  if (open()) drawVerdict();
  timer = setTimeout(async () => {
    const v = version();
    if (!v) return;
    let r = { parts: [], issues: [] };
    if (v.bbox) try { r = await api(`check/${v.id}`); } catch (e) { r = { parts: [], issues: [], error: e.message }; }
    if (version() !== v) return;
    S.check = r;
    const bad = r.issues.filter(i => i.level === 'bad').length, warn = r.issues.filter(i => i.level === 'warn').length;
    $('badge').hidden = !(bad + warn);
    $('badge').textContent = bad + warn;
    $('badge').classList.toggle('calm', !bad);
    if (open()) drawVerdict();
    if (look) printLook();
  }, 350);
}

function drawVerdict() {
  const r = S.check, box = $('verdict');
  if (!version()?.bbox) return box.replaceChildren(el('p', { textContent: 'Make something first, then check here how it will print.' }));
  if (!r) return box.replaceChildren(el('h2', { textContent: 'Checking' }));
  if (r.error) return box.replaceChildren(el('p', { className: 'error', textContent: r.error }));
  const real = r.issues.filter(i => i.level !== 'info');
  const issue = i => {
    const node = el('div', { className: `issue ${i.level}` }, el('div', {}, el('b', { textContent: i.title }), r.parts.length > 1 ? ` on ${i.part}` : '', el('p', { textContent: i.detail })));
    if (i.show === 'overhang') node.append(button(shown === i ? 'Hide' : 'Show where', () => {
      shown = shown === i ? null : i;
      app.viewer.setProblem(shown && { [i.part]: r.parts.find(p => p.name === i.part).overhang });
      drawVerdict();
    }));
    if (i.show === 'thin') node.append(button('Show where', () => { if ($('walls').getAttribute('aria-pressed') !== 'true') $('walls').click(); }));
    return node;
  };
  box.replaceChildren(
    el('h2', { textContent: real.length ? `${real.length} ${real.length > 1 ? 'things' : 'thing'} to look at` : 'Ready to print' }),
    el('p', { className: 'numbers', textContent: `About ${num(r.grams, 0)} g of ${S.setup.material}, ${hoursText(r.hours)}, costs ${num(r.cost)}${r.plates > 1 ? `, ${r.plates} plates` : ''}` }),
    ...r.parts.filter(p => p.label !== 'as modelled').map(p => el('p', { className: 'quiet', textContent: `${r.parts.length > 1 ? `${p.name} prints` : 'Prints'} best ${p.label}.` })),
    ...r.issues.map(issue),
    ...(real.length ? [button('Ask Claude to fix these', () => app.send(`Make this easier to print. The print check found:\n${real.map(i => `- ${i.part}: ${i.title}. ${i.detail}`).join('\n')}\n\nKeep the look and function. Tell me which ones you left and why.`), { className: 'primary', disabled: S.busy })] : []));
}

// ----------------------------------------------------------------- handoff

export function drawPrint() {
  drawVerdict();
  const row = el('div', { className: 'wrap' });
  S.slicers.forEach((s, i) => row.append(button(`Open in ${s.replace('BambuStudio', 'Bambu Studio').replace('UltiMaker ', '')}`,
    e => working(e.target, 'Opening', () => api('slice', { base: S.view, app: s })), { className: i ? '' : 'primary' })));
  row.append(button('Download 3MF', e => working(e.target, 'Preparing', () => download(`plate/${S.view}.3mf`))));
  $('handoff').replaceChildren(el('p', { className: 'quiet', textContent: 'Parts are turned to their print side and laid out on the bed.' }), row);
  $('handoff').hidden = !version()?.bbox;
  drawSetup();
  drawAfter();
}

async function change(values) {
  try { S.setup = await api('setup', values); scheduleCheck(); drawSetup(); } catch (e) { app.flash(e.message); drawSetup(); }
}

function drawSetup() {
  if ($('setup').contains(document.activeElement) && document.activeElement.type === 'text') return;
  const s = S.setup, rows = [];
  const add = (text, input) => { input.id = 's-' + rows.length; rows.push(el('label', { textContent: text, htmlFor: input.id }), input); };
  const pick = (options, value, set) => { const e = el('select', {}, ...options.map(([v, t]) => el('option', { value: v, textContent: t, selected: v === value }))); e.onchange = () => set(e.value); return e; };
  const number = (k, whole) => { const e = el('input', { type: 'text', inputMode: 'decimal', value: s[k] }); e.onchange = () => { const v = parseNumber(e.value); e.blur(); Number.isFinite(v) ? change({ [k]: whole ? Math.round(v) : v }) : drawSetup(); }; return e; };
  add('Material', pick([['PLA', 'PLA'], ['ABS', 'ABS']], s.material, material => change({ material })));
  const bed = s.bed.join(' × '), known = Object.entries(PRINTERS).find(([, b]) => b.join(' × ') === bed)?.[0];
  add('Printer', pick([...Object.keys(PRINTERS).map(n => [n, n]), ...(known ? [] : [['', 'Custom']])], known || '', n => n && change({ bed: PRINTERS[n] })));
  const size = el('input', { type: 'text', value: bed });
  size.onchange = () => { const b = size.value.split(/[^\d.]+/).filter(Boolean).map(Number); size.blur(); b.length === 3 ? change({ bed: b }) : drawSetup(); };
  add('Bed, mm', size);
  add('Nozzle, mm', number('nozzle'));
  add('Layer height, mm', number('layer'));
  add('Wall lines', number('walls', true));
  add('Infill, %', number('infill'));
  add('Clearance per side, mm', number('clearance'));
  add('Speed', pick([['quality', 'Quality'], ['standard', 'Standard'], ['fast', 'Fast printer']], s.speed, speed => change({ speed })));
  add('Filament price per kg', number('price'));
  add('Print side', pick([['auto', 'Choose for me'], ['modelled', 'As modelled']], s.orient, orient => change({ orient })));
  const color = el('input', { type: 'color', value: s.color });
  color.onchange = () => change({ color: color.value }).then(() => look && printLook());
  add('Filament colour', color);
  const box = el('input', { type: 'checkbox', checked: look });
  box.onchange = () => { look = box.checked; printLook(); };
  add('Preview as printed', box);
  $('setup').replaceChildren(el('h3', { textContent: 'Printer and filament' }), ...rows);
}
$('setup').onsubmit = e => e.preventDefault();

function printLook() {
  const downs = Object.fromEntries((S.check?.parts || []).map(p => [p.name, p.down]));
  app.viewer.setPrintLook(look ? { color: S.setup.color, layer: S.setup.layer, downs } : null);
}

const PROBLEMS = {
  'Too tight': 'the parts are too tight', 'Too loose': 'the parts are too loose', 'Corners lifted': 'the corners lifted off the bed',
  'Broke or cracked': 'it broke or cracked', 'Drooping underside': 'an underside drooped', 'Bottom edge flared': 'the bottom edge flared out', 'Holes too small': 'the holes came out too small',
};
let afterFor = null;
function drawAfter() {
  if (afterFor === S.slug) return;
  afterFor = S.slug;
  const pin = el('input', { type: 'text', inputMode: 'decimal', value: 8, ariaLabel: 'Pin diameter in mm' });
  const said = el('p', { className: 'quiet', role: 'status' });
  const fit = el('section', {}, el('h3', { textContent: 'Find your clearance' }),
    el('p', { className: 'quiet', textContent: 'Print a small block of holes and a pin. Then pick the smallest hole the pin slides into, and Claude will use that gap.' }),
    el('div', { className: 'wrap' }, 'Pin, mm', pin, button('Download test', e => working(e.target, 'Preparing', () => download(`coupon.3mf?d=${parseNumber(pin.value) || 8}`)))),
    el('div', { className: 'wrap', style: 'margin-top:8px' }, ...[0.1, 0.2, 0.3, 0.4, 0.5, 0.6].map(c => button(String(c), async () => { await change({ clearance: c / 2 }); said.textContent = `Clearance set to ${c / 2} mm per side.`; }, { title: `The hole marked ${c} fits` }))), said);
  const report = el('section', {}, el('h3', { textContent: 'How did it print?' }),
    el('p', { className: 'quiet', textContent: 'Pick what went wrong, add a photo if you can, and send it.' }),
    el('div', { className: 'wrap' }, ...Object.entries(PROBLEMS).map(([t, what]) => button(t, () => {
      const box = $('text'), start = `I printed version ${S.view} in ${S.setup.material}: `;
      box.value = box.value.startsWith(start) ? `${box.value.replace(/\.$/, '')}, and ${what}.` : `${start}${what}.`;
      box.focus();
    }))));
  const notes = el('textarea', { rows: 3, value: S.brief, placeholder: 'It hangs outdoors. Use M3 screws only.', ariaLabel: 'Notes for Claude' });
  notes.onchange = () => { S.brief = notes.value; api('brief', { text: notes.value }).catch(e => app.flash(e.message)); };
  $('after').replaceChildren(fit, report, el('section', {}, el('h3', { textContent: 'Notes Claude always follows' }), notes));
}

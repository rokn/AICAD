import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';
import { LineSegments2 } from 'three/addons/lines/LineSegments2.js';
import { LineSegmentsGeometry } from 'three/addons/lines/LineSegmentsGeometry.js';
import { LineMaterial } from 'three/addons/lines/LineMaterial.js';

const COLORS = { bg: '#c5d1c8', ink: '#17251f', amber: '#f0a818', hover: '#ffd97a', added: '#2f5fd0', removed: '#d9531e', cut: '#6d7d74', affected: '#8e9be0', problem: '#d9481c' };
const VIEWS = { iso: [1, -1.2, 0.9], front: [0, -1, 0], right: [1, 0, 0], top: [0, -0.0001, 1] };

function decode(b64, Type) {
  const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
  return new Type(bytes.buffer);
}

/** Turn the server's part list into typed arrays once, so scrubbing is only a swap. */
export function parseMesh(parts) {
  return parts.map(p => ({
    ...p,
    positions: decode(p.positions, Float32Array), normals: decode(p.normals, Float32Array),
    indices: decode(p.indices, Uint32Array), faceOf: decode(p.faceOf, Uint32Array),
    edges: decode(p.edges, Float32Array), edgeOf: decode(p.edgeOf, Uint32Array),
  }));
}

export class Viewer {
  constructor(canvas, { onHover, onPick }) {
    this.canvas = canvas;
    this.onHover = onHover;
    this.onPick = onPick;
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, stencil: true });
    this.renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    this.renderer.localClippingEnabled = true;
    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(COLORS.bg);
    this.scene.environment = new THREE.PMREMGenerator(this.renderer).fromScene(new RoomEnvironment(), 0.04).texture;
    this.scene.environmentIntensity = 0.7;
    this.camera = new THREE.PerspectiveCamera(26, 1, 0.1, 10000);
    this.camera.up.set(0, 0, 1);
    this.camera.position.set(200, -240, 180);
    const sun = new THREE.DirectionalLight('#ffffff', 1.5);
    sun.position.set(-0.6, 0.9, 1.4);
    this.camera.add(sun);
    this.scene.add(this.camera);
    this.controls = new OrbitControls(this.camera, canvas);
    this.controls.addEventListener('change', () => this.draw());

    this.model = new THREE.Group();
    this.overlay = new THREE.Group();
    this.marks = new THREE.Group();
    this.props = new THREE.Group(); // everyday objects for scale
    this.scene.add(this.model, this.overlay, this.marks, this.props);
    this.plane = new THREE.Plane(new THREE.Vector3(0, 1, 0), 0);
    this.section = null;
    this.hidden = new Set();
    this.parts = [];
    this.picked = [];
    this.explode = 0; // 0 is assembled, 1 is fully apart
    this.steps = []; // [{ parts, start, note }] in building order
    this.affected = null;
    this.problem = null;
    this.measure = null;
    this.look3d = null; // { color, layer, downs } to preview the printed surface
    this.layerUniform = { value: 0.2 };
    this.ray = new THREE.Raycaster();
    this.ray.params.Line2 = { threshold: 5 };

    new ResizeObserver(() => this.resize()).observe(canvas.parentElement);
    this.pointer();
    this.resize();
  }

  resize() {
    const { clientWidth: w, clientHeight: h } = this.canvas.parentElement;
    if (!w || !h) return;
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.draw();
  }

  draw() {
    if (this.pending) return;
    this.pending = requestAnimationFrame(() => {
      this.pending = null;
      if (this.look3d) {
        // Draw layer lines no finer than the screen can show.
        const mm = (this.camera.position.distanceTo(this.controls.target) * 2 * Math.tan(THREE.MathUtils.degToRad(this.camera.fov / 2))) / this.canvas.clientHeight;
        this.layerUniform.value = this.look3d.layer * Math.max(1, Math.ceil((2.6 * mm) / this.look3d.layer));
      }
      this.renderer.render(this.scene, this.camera);
    });
  }

  clear(group) {
    for (const o of [...group.children]) {
      group.remove(o);
      o.geometry?.dispose();
      o.material?.dispose();
    }
  }

  clips() { return this.section ? [this.plane] : []; }

  mesh(p, options, Material = THREE.MeshStandardMaterial) {
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(p.positions, 3));
    g.setAttribute('normal', new THREE.BufferAttribute(p.normals, 3));
    g.setIndex(new THREE.BufferAttribute(p.indices, 1));
    return new THREE.Mesh(g, new Material({ clippingPlanes: this.clips(), polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1, ...options }));
  }

  lines(points, color, width, options = {}) {
    const g = new LineSegmentsGeometry().setPositions(points);
    return new LineSegments2(g, new LineMaterial({ color, linewidth: width, clippingPlanes: this.clips(), ...options }));
  }

  setModel(parts, steps = [], keepPicks = false) {
    this.parts = parts;
    this.steps = steps;
    if (!keepPicks) this.picked = [];
    this.affected = this.problem = this.measure = this.painted = null;
    this.rebuild();
    this.placeProp();
  }

  /** ghost: show the model faintly, because a comparison is drawn over it. */
  rebuild() {
    this.clear(this.model);
    const ghost = !!this.diff;
    this.offsets = this.spread();
    this.parts.forEach((p, i) => {
      if (this.hidden.has(p.name)) return;
      const first = this.model.children.length;
      const printed = this.look3d && this.look3d.downs[p.name];
      const m = this.mesh(p, { color: printed ? this.look3d.color : p.color, metalness: printed ? 0 : 0.25, roughness: printed ? 0.62 : 0.55, transparent: ghost, opacity: ghost ? 0.28 : 1, depthWrite: !ghost });
      if (printed) this.addLayers(m.material, this.look3d.downs[p.name]);
      m.userData = { part: i, kind: 'face' };
      const paint = this.painted?.find(q => q.name === p.name);
      if (paint) {
        m.visible = false;
        this.model.add(this.paintedMesh(paint));
      }
      this.model.add(m);
      if (this.section && !ghost) {
        this.addCap(p, i);
      }
      if (p.edges.length) {
        const l = this.lines(p.edges, COLORS.ink, ghost ? 0.8 : 1.4, { transparent: ghost, opacity: ghost ? 0.4 : 1 });
        l.userData = { part: i, kind: 'edge' };
        this.model.add(l);
      }
      for (const o of this.model.children.slice(first)) if (!o.userData.cap) o.position.copy(this.offsets[i]);
    });
    this.drawDiff();
    this.drawMarks();
  }

  /**
   * Fill the cut face. Back faces count up and front faces count down in the
   * stencil buffer, so what is left marks where the plane passes through solid.
   */
  addCap(p, i) {
    const count = (side, op) => {
      const m = this.mesh(p, { side, colorWrite: false, depthWrite: false, depthTest: false, stencilWrite: true, stencilFunc: THREE.AlwaysStencilFunc, stencilFail: op, stencilZFail: op, stencilZPass: op }, THREE.MeshBasicMaterial);
      m.renderOrder = -100 + i * 2;
      m.userData = { kind: 'inside' };
      this.model.add(m);
    };
    count(THREE.BackSide, THREE.IncrementWrapStencilOp);
    count(THREE.FrontSide, THREE.DecrementWrapStencilOp);
    const size = this.bounds().getSize(new THREE.Vector3()).length() * 3;
    const cap = new THREE.Mesh(new THREE.PlaneGeometry(size, size), new THREE.MeshBasicMaterial({
      color: COLORS.cut, side: THREE.DoubleSide, stencilWrite: true, stencilRef: 0, stencilFunc: THREE.NotEqualStencilFunc,
      stencilFail: THREE.ZeroStencilOp, stencilZFail: THREE.ZeroStencilOp, stencilZPass: THREE.ZeroStencilOp,
    }));
    cap.renderOrder = -99 + i * 2;
    cap.userData = { kind: 'inside', cap: true };
    this.model.add(cap);
    this.placeCaps();
  }

  placeCaps() {
    for (const c of this.model.children) {
      if (!c.userData.cap) continue;
      this.plane.coplanarPoint(c.position);
      c.quaternion.setFromUnitVectors(new THREE.Vector3(0, 0, 1), this.plane.normal);
    }
  }

  /** How far each part is from its place: along its assembly steps, or else away from the middle. */
  spread() {
    if (this.steps.length) {
      const left = this.explode * this.steps.length; // steps still to do; the last one comes apart first
      return this.parts.map(p => this.steps.reduce((sum, s, i) => (s.parts.includes(p.name)
        ? sum.addScaledVector(new THREE.Vector3(...s.start), THREE.MathUtils.clamp(left - (this.steps.length - 1 - i), 0, 1)) : sum), new THREE.Vector3()));
    }
    const boxes = this.parts.map(p => new THREE.Box3().setFromArray(p.positions));
    const all = boxes.reduce((a, b) => a.union(b), new THREE.Box3());
    if (!this.explode || all.isEmpty()) return boxes.map(() => new THREE.Vector3());
    const mid = all.getCenter(new THREE.Vector3()), size = all.getSize(new THREE.Vector3()).length();
    return boxes.map((b, i) => {
      const d = b.getCenter(new THREE.Vector3()).sub(mid);
      if (d.length() < size * 0.01) d.set(0, 0, i); // concentric parts: lift them apart
      return d.normalize().multiplyScalar(this.explode * size * 0.5);
    });
  }

  setExplode(k) {
    if (this.steps.length && !this.explode && k) { // step back far enough to see everything apart
      this.explode = 1;
      this.offsets = this.spread();
      this.look(null, true);
    }
    this.explode = k;
    this.rebuild();
  }

  addLayers(material, down) {
    const up = { value: new THREE.Vector3(...down).negate() };
    material.onBeforeCompile = shader => {
      Object.assign(shader.uniforms, { uUp: up, uLayer: this.layerUniform });
      shader.vertexShader = shader.vertexShader.replace('#include <common>', '#include <common>\nvarying vec3 vAt;').replace('#include <begin_vertex>', '#include <begin_vertex>\nvAt = position;');
      shader.fragmentShader = shader.fragmentShader.replace('#include <common>', '#include <common>\nvarying vec3 vAt; uniform vec3 uUp; uniform float uLayer;')
        .replace('#include <normal_fragment_maps>', `#include <normal_fragment_maps>
          float hAt = dot(vAt, uUp) / uLayer;
          float bump = (fract(hAt) - 0.5) * clamp(1.4 - fwidth(hAt) * 2.0, 0.0, 1.0);
          normal = normalize(normal + normalize((viewMatrix * vec4(uUp, 0.0)).xyz) * bump * 1.1);`);
    };
  }

  setPrintLook(look) { this.look3d = look; this.rebuild(); }

  /** parts: [{name, positions, normals, colors}], drawn instead of the plain surface. */
  setPaint(parts) { this.painted = parts; this.rebuild(); }

  paintedMesh(p) {
    const g = new THREE.BufferGeometry();
    for (const k of ['position', 'normal', 'color']) g.setAttribute(k, new THREE.BufferAttribute(p[k + 's'], 3));
    const m = new THREE.Mesh(g, new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.8, clippingPlanes: this.clips(), polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 }));
    m.userData = { kind: 'inside' };
    return m;
  }

  setAffected(parts) { this.affected = parts; this.drawMarks(); }
  setProblem(problem) { this.problem = problem; this.drawMarks(); } // { part name: [triangle] }
  setMeasure(points) { this.measure = points; this.drawMarks(); }

  setProp(kind) { this.prop = kind; this.placeProp(); }
  placeProp() {
    this.clear(this.props);
    const box = this.bounds();
    if (this.prop && !box.isEmpty()) {
      const add = (geometry, color, x, y, z, metalness = 0) => {
        const m = new THREE.Mesh(geometry, new THREE.MeshStandardMaterial({ color, roughness: 0.45, metalness }));
        m.position.set(box.max.x + 12 + x, box.min.y + y, box.min.z + z);
        this.props.add(m);
      };
      const cyl = (r, h) => new THREE.CylinderGeometry(r, r, h, 48).rotateX(Math.PI / 2);
      if (this.prop === 'battery') {
        add(cyl(7.25, 35), '#2c3531', 7.25, 7.25, 17.5);
        add(cyl(7.25, 14), '#c08a3e', 7.25, 7.25, 42, 0.5);
        add(cyl(2.75, 1.5), '#c9cfcc', 7.25, 7.25, 49.75, 0.6);
      } else if (this.prop === 'coin') {
        add(cyl(11.6, 2.3), '#c9a24a', 11.6, 11.6, 1.15, 0.6);
        add(cyl(8.5, 2.4), '#c9cfcc', 11.6, 11.6, 1.2, 0.6);
      } else if (this.prop === 'card') add(new THREE.BoxGeometry(85.6, 54, 0.8), '#3c5a72', 42.8, 27, 0.4);
    }
    this.draw();
  }

  /** The current view as an image, with an optional canvas of ink drawn over it. */
  snapshot(ink) {
    this.renderer.render(this.scene, this.camera);
    const k = Math.min(1, 1400 / this.canvas.width), c = document.createElement('canvas');
    c.width = this.canvas.width * k;
    c.height = this.canvas.height * k;
    const g = c.getContext('2d');
    g.drawImage(this.canvas, 0, 0, c.width, c.height);
    if (ink) g.drawImage(ink, 0, 0, c.width, c.height);
    return c.toDataURL('image/png');
  }

  setDiff(diff) {
    this.diff = diff && { added: parseMesh(diff.added), removed: parseMesh(diff.removed) };
    this.rebuild();
  }

  drawDiff() {
    this.clear(this.overlay);
    if (!this.diff) return;
    for (const [key, opacity] of [['added', 0.95], ['removed', 0.5]]) {
      for (const p of this.diff[key]) {
        this.overlay.add(this.mesh(p, { color: COLORS[key], transparent: true, opacity, roughness: 0.6, polygonOffsetFactor: -1, polygonOffsetUnits: -1, side: THREE.DoubleSide }));
        if (p.edges.length) this.overlay.add(this.lines(p.edges, COLORS[key], 1.6));
      }
    }
  }

  bounds(spread = false) {
    return this.parts.reduce((box, p, i) => {
      const b = new THREE.Box3().setFromArray(p.positions);
      return box.union(spread && !b.isEmpty() ? b.translate(this.offsets[i]) : b);
    }, new THREE.Box3());
  }

  /** onlyOut: leave the camera alone if everything already fits. */
  look(view, onlyOut = false) {
    const box = this.bounds(true);
    if (box.isEmpty()) return;
    const sphere = box.getBoundingSphere(new THREE.Sphere());
    const dir = view ? new THREE.Vector3(...VIEWS[view]) : this.camera.position.clone().sub(this.controls.target);
    const half = THREE.MathUtils.degToRad(this.camera.fov / 2);
    const fit = Math.min(half, Math.atan(Math.tan(half) * this.camera.aspect));
    const dist = (sphere.radius * 1.08) / Math.sin(fit);
    if (onlyOut && this.controls.target.distanceTo(sphere.center) + sphere.radius < dir.length() * Math.sin(fit)) return;
    this.controls.target.copy(sphere.center);
    this.camera.position.copy(sphere.center).add(dir.normalize().multiplyScalar(dist));
    this.camera.near = dist / 100;
    this.camera.far = dist * 20;
    this.camera.updateProjectionMatrix();
    this.controls.update();
    this.draw();
  }

  /** Direction towards the camera, and its up vector, for Claude's "user" view. */
  cameraState() {
    const e = this.camera.matrixWorld.elements;
    return [[e[8], e[9], e[10]], [e[4], e[5], e[6]]];
  }

  setSection(section) {
    const toggled = !!section !== !!this.section;
    this.section = section;
    let at = null;
    if (section) {
      const box = this.bounds();
      if (!box.isEmpty()) {
        at = THREE.MathUtils.lerp(box.min[section.axis], box.max[section.axis], section.pos);
        const s = section.flip ? -1 : 1; // by default remove the half nearest the front, right or top
        const keep = section.axis === 'y' ? s : -s;
        this.plane.normal.set(0, 0, 0)[section.axis] = keep;
        this.plane.constant = -keep * at;
      }
    }
    if (toggled) this.rebuild();
    this.placeCaps();
    this.draw();
    return at;
  }

  // ---------------------------------------------------------- pointing at geometry

  hit(event) {
    const r = this.canvas.getBoundingClientRect();
    this.ray.setFromCamera(new THREE.Vector2(((event.clientX - r.left) / r.width) * 2 - 1, 1 - ((event.clientY - r.top) / r.height) * 2), this.camera);
    const hits = this.ray.intersectObjects(this.model.children, false)
      .filter(h => h.object.userData.kind !== 'inside' && (!this.section || this.plane.distanceToPoint(h.point) >= -1e-3));
    const face = hits.find(h => h.object.userData.kind === 'face');
    const slack = this.camera.position.distanceTo(this.controls.target) * 0.004;
    const edge = hits.find(h => h.object.userData.kind === 'edge' && (!face || h.distance <= face.distance + slack));
    const h = edge || face;
    if (!h) return null;
    const { part, kind } = h.object.userData;
    const p = this.parts[part];
    const index = (kind === 'edge' ? p.edgeOf : p.faceOf)[h.faceIndex];
    return { part, kind, index, name: p.name, point: h.point.clone().sub(this.offsets[part]), info: (kind === 'edge' ? p.edgeInfo : p.faces)[index] };
  }

  pointer() {
    let down = null;
    const same = (a, b) => a?.part === b?.part && a?.kind === b?.kind && a?.index === b?.index;
    this.canvas.addEventListener('pointerdown', e => { down = [e.clientX, e.clientY]; });
    this.canvas.addEventListener('pointermove', e => {
      if (e.buttons || this.diff) return;
      const h = this.hit(e);
      if (same(h, this.hovered)) return;
      this.hovered = h;
      this.canvas.style.cursor = h ? 'pointer' : '';
      this.onHover(h);
      this.drawMarks();
    });
    this.canvas.addEventListener('pointerleave', () => { if (!this.hovered) return; this.hovered = null; this.onHover(null); this.drawMarks(); });
    this.canvas.addEventListener('pointerup', e => {
      if (!down || e.button || this.diff || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 4) return;
      const h = this.hit(e);
      if (!h) this.picked = [];
      else if (this.picked.some(p => same(p, h))) this.picked = this.picked.filter(p => !same(p, h));
      else this.picked = [...this.picked, h];
      this.onPick(this.picked);
      this.drawMarks();
    });
  }

  unpick(i) {
    this.picked = this.picked.filter((_, k) => k !== i);
    this.onPick(this.picked);
    this.drawMarks();
  }

  drawMarks() {
    this.clear(this.marks);
    const surface = (part, triangles, color, opacity = 0.85, through = false) => {
      const p = this.parts[part];
      if (!p || !triangles.length || this.hidden.has(p.name) || this.diff) return;
      const idx = new Uint32Array(triangles.length * 3);
      triangles.forEach((k, i) => idx.set(p.indices.subarray(k * 3, k * 3 + 3), i * 3));
      const m = this.mesh({ ...p, indices: idx }, { color, transparent: true, opacity, polygonOffsetFactor: 0, polygonOffsetUnits: -1, depthTest: !through }, THREE.MeshBasicMaterial);
      m.position.copy(this.offsets[part]);
      this.marks.add(m);
    };
    const faces = (part, ids) => {
      const want = new Set(ids), out = [];
      this.parts[part]?.faceOf.forEach((id, k) => { if (want.has(id)) out.push(k); });
      return out;
    };
    const mark = (h, color) => {
      const p = this.parts[h.part];
      if (!p || this.hidden.has(p.name) || this.diff) return;
      if (h.kind === 'face') return surface(h.part, faces(h.part, [h.index]), color);
      const pts = [];
      p.edgeOf.forEach((id, k) => { if (id === h.index) pts.push(...p.edges.subarray(k * 6, k * 6 + 6)); });
      if (!pts.length) return;
      const l = this.lines(pts, color, 5);
      l.position.copy(this.offsets[h.part]);
      this.marks.add(l);
    };
    this.affected?.forEach((ids, part) => surface(part, faces(part, ids), COLORS.affected, 0.7));
    if (this.problem) this.parts.forEach((p, i) => surface(i, this.problem[p.name] || [], COLORS.problem, 0.55, true)); // seen through the part
    if (this.hovered) mark(this.hovered, COLORS.hover);
    if (!this.painted) this.picked.forEach(h => mark(h, COLORS.amber)); // amber means thin there
    if (this.measure && !this.explode) {
      const l = this.lines(this.measure.flat(), '#17251f', 3, { depthTest: false });
      l.renderOrder = 10;
      this.marks.add(l);
    }
    this.draw();
  }
}

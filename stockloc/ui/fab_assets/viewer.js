(() => {
  'use strict';

  const T = window.THREE;

  function boardGeometry({ width, height, thickness, outline, holes, drills }) {
    const rim = outline.length ? outline : [[0, 0], [width, 0], [width, height], [0, height]];
    const cuts = holes.filter(ring => ring.length >= 3).map(ring => [ring]);
    const centers = new Map();
    for (const drill of drills) {
      const [x, y, d] = drill;
      if (!(d > 0)) continue;
      const key = `${Math.round(x * 1000)},${Math.round(y * 1000)}`;
      if (!centers.has(key) || centers.get(key)[2] < d) centers.set(key, drill);
    }
    for (const [x, y, d] of centers.values()) {
      const r = d / 2;
      // Aim for 0.01 mm chord error; small vias need far fewer vertices than mounting holes.
      const n = Math.min(96, Math.max(12, Math.ceil(Math.PI / Math.acos(1 - Math.min(0.01 / r, 1)))));
      cuts.push([Array.from({ length: n }, (_, i) => {
        const a = 2 * Math.PI * i / n;
        return [x + r * Math.cos(a), y + r * Math.sin(a)];
      })]);
    }

    // One MultiPolygon operand handles overlaps, repeated cutouts and edge drills together.
    const polygons = cuts.length ? T.polygonClipping.difference([rim], cuts) : [[rim]];
    if (!polygons.length) throw new Error('Empty board after cutouts');
    const vectors = ring => ring.map(([x, y]) => new T.Vector2(x, y));
    const shapes = polygons.map(([outer, ...inner]) => {
      const shape = new T.Shape(vectors(outer));
      shape.holes = inner.map(ring => new T.Path(vectors(ring)));
      return shape;
    });
    const geometry = new T.ExtrudeGeometry(shapes, { depth: thickness, bevelEnabled: false });
    // r187 emits bottom then top in each cap group, followed by a separate wall group.
    const groups = geometry.groups.slice();
    geometry.clearGroups();
    for (const { start, count, materialIndex } of groups) {
      if (materialIndex === 0) {
        geometry.addGroup(start, count / 2, 1);
        geometry.addGroup(start + count / 2, count / 2, 0);
      } else {
        geometry.addGroup(start, count, 2);
      }
    }
    geometry.translate(0, 0, -thickness / 2);
    return geometry;
  }

  // One draw per populated side. Borders stay legible in screen pixels at any zoom.
  function placementLayer(items, sign, z, weldedRefs) {
    const geometry = new T.PlaneGeometry(1, 1);
    const selected = new T.InstancedBufferAttribute(new Float32Array(items.length), 1);
    const hovered = new T.InstancedBufferAttribute(new Float32Array(items.length), 1);
    const welded = new T.InstancedBufferAttribute(new Float32Array(items.length), 1);
    geometry.setAttribute('selectedMark', selected);
    geometry.setAttribute('hoveredMark', hovered);
    geometry.setAttribute('weldedMark', welded);
    const mesh = new T.InstancedMesh(geometry, new T.ShaderMaterial({
      transparent: true, depthWrite: false,
      uniforms: { unwelded: { value: new T.Color(0xff4d4f) }, done: { value: new T.Color(0x2fbf71) }, hot: { value: new T.Color(0xffd34d) } },
      vertexShader: `
        attribute float selectedMark;
        attribute float hoveredMark;
        attribute float weldedMark;
        varying float vMarkSelected;
        varying float vMarkHovered;
        varying float vMarkWelded;
        varying vec2 localUV;
        void main() {
          vMarkSelected = selectedMark;
          vMarkHovered = hoveredMark;
          vMarkWelded = weldedMark;
          localUV = uv;
          gl_Position = projectionMatrix * modelViewMatrix * instanceMatrix * vec4(position, 1.0);
        }`,
      fragmentShader: `
        uniform vec3 unwelded, done, hot;
        varying float vMarkSelected;
        varying float vMarkHovered;
        varying float vMarkWelded;
        varying vec2 localUV;
        void main() {
          vec2 dist = min(localUV, 1.0 - localUV) / max(fwidth(localUV), vec2(0.000001));
          float active = max(vMarkSelected, vMarkHovered);
          float edge = 1.0 - smoothstep(0.6 + active, 1.6 + active, min(dist.x, dist.y));
          vec3 statusColor = mix(unwelded, done, vMarkWelded);
          vec3 markColor = mix(statusColor, hot, vMarkSelected);
          gl_FragColor = vec4(markColor, mix(0.07 + 0.23 * active, 1.0, edge));
          #include <colorspace_fragment>
        }`,
    }), items.length);
    const transform = new T.Object3D();
    const marks = items.map((p, i) => {
      const angle = T.MathUtils.degToRad(p.rotation);
      transform.position.set(p.x, p.y, sign * z);
      transform.rotation.set(sign < 0 ? Math.PI : 0, 0, angle, 'ZXY');
      transform.scale.set(p.width, p.height, 1);
      transform.updateMatrix();
      mesh.setMatrixAt(i, transform.matrix);
      const key = p.ref.toUpperCase();
      welded.setX(i, +weldedRefs.has(key));
      return { ...p, key, cos: Math.cos(angle), sin: Math.sin(angle) };
    });
    return { mesh, marks, selected, hovered, welded };
  }

  let failed = false, renderer, controls, observer, label;
  function fail(error) {
    if (failed) return;
    failed = true;
    console.warn('Fab viewer:', error);
    observer?.disconnect();
    controls?.dispose();
    if (renderer) {
      renderer.domElement.remove();
      renderer.dispose();
    }
    if (label) label.style.display = 'none';
    window.fabReady?.(false);
  }

  async function start() {
    const data = window.fabData;
    const { width, height, thickness } = data;
    if (![width, height, thickness].every(n => Number.isFinite(n) && n > 0)) {
      throw new Error('Invalid board dimensions');
    }
    if (![data.top, data.bottom].every(url => typeof url === 'string' && /^data:image\/png;base64,/i.test(url))) {
      throw new Error('Both faces require inline PNGs');
    }
    const viewport = document.getElementById('viewport');
    label = document.getElementById('ref-label');
    const scene = new T.Scene();
    renderer = new T.WebGLRenderer({ antialias: true, alpha: true });
    renderer.debug.onShaderError = (gl, program, vertex, fragment) => {
      throw new Error(`Program: ${gl.getProgramInfoLog(program)}\nVertex: ${gl.getShaderInfoLog(vertex)}\nFragment: ${gl.getShaderInfoLog(fragment)}`);
    };
    const canvas = renderer.domElement;
    canvas.addEventListener('webglcontextlost', () => fail('WebGL context lost'), { once: true });
    canvas.style.cssText = 'display:block;width:100%;height:100%;';
    canvas.setAttribute('aria-label', data.caption || 'PCB');
    viewport.appendChild(canvas);
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    if (label) Object.assign(label.style, { position: 'fixed', pointerEvents: 'none', display: 'none' });

    const span = Math.hypot(width, height, thickness);
    const center = new T.Vector3(width / 2, height / 2, 0);
    const camera = new T.OrthographicCamera(-1, 1, 1, -1, span * 0.01, span * 8);
    camera.position.copy(center).add(new T.Vector3(0, 0, span * 2));
    controls = new T.OrbitControls(camera, canvas); // Y up: a horizontal orbit can reach -Z.
    controls.target.copy(center);
    controls.minZoom = 0.15;
    controls.maxZoom = 40;

    const weldedRefs = new Set((data.welded || []).map(ref => String(ref).toUpperCase()));
    const z = thickness / 2 + Math.max(thickness * 0.002, span * 0.00001);
    const layers = [1, -1].map(sign => {
      const items = data.placements.filter(p => (p.side === 'bottom' ? -1 : 1) === sign);
      if (!items.length) return null;
      const layer = placementLayer(items, sign, z, weldedRefs);
      scene.add(layer.mesh);
      return layer;
    });
    const face = () => camera.position.z >= controls.target.z ? 0 : 1;
    let selected = new Set(), hover = null, loaded = false, ready = false, frame = 0;

    function draw() {
      frame = 0;
      if (failed || !loaded || !viewport.clientWidth || !viewport.clientHeight) return;
      try {
        layers.forEach((layer, i) => { if (layer) layer.mesh.visible = i === face(); });
        renderer.render(scene, camera);
        if (renderer.getContext().isContextLost()) throw new Error('WebGL context lost');
      } catch (error) {
        fail(error);
        return;
      }
      if (!ready) {
        ready = true;
        window.fabReady?.(true);
      }
    }
    function invalidate() {
      if (!failed && loaded && !frame) frame = requestAnimationFrame(draw);
    }
    function recolor() {
      for (const layer of layers) {
        if (!layer) continue;
        layer.marks.forEach((mark, i) => {
          layer.selected.setX(i, +selected.has(mark.key));
          layer.hovered.setX(i, +(mark === hover));
        });
        layer.selected.needsUpdate = true;
        layer.hovered.needsUpdate = true;
      }
      invalidate();
    }
    function showHover(mark, event) {
      if (mark !== hover) {
        hover = mark;
        recolor();
      }
      canvas.style.cursor = mark ? 'pointer' : '';
      if (!label) return;
      label.style.display = mark ? 'block' : 'none';
      if (mark) {
        label.hidden = false;
        label.textContent = `${mark.ref} · ${mark.detail || '未提供元件值'}`;
        label.style.left = `${Math.max(0, Math.min(event.clientX + 12, innerWidth - label.offsetWidth))}px`;
        label.style.top = `${Math.max(0, Math.min(event.clientY + 12, innerHeight - label.offsetHeight))}px`;
      }
    }
    function resize() {
      const w = viewport.clientWidth, h = viewport.clientHeight;
      if (!w || !h) return;
      renderer.setSize(w, h, false);
      const mmPerPixel = 1.12 * Math.max(width / w, height / h, openingSize.x / w, openingSize.y / h);
      camera.top = h * mmPerPixel / 2;
      camera.right = w * mmPerPixel / 2;
      camera.bottom = -camera.top;
      camera.left = -camera.right;
      camera.updateProjectionMatrix();
      invalidate();
    }
    function setSide(side) {
      if (failed || !['iso', 'top', 'bottom'].includes(side)) return;
      const orbit = side === 'iso';
      controls.enableRotate = orbit;
      controls.mouseButtons.LEFT = orbit ? T.MOUSE.ROTATE : T.MOUSE.PAN;
      controls.touches.ONE = orbit ? T.TOUCH.ROTATE : T.TOUCH.PAN;
      const direction = orbit ? new T.Vector3(0.42, -0.42, 1.30) : new T.Vector3(0, 0, side === 'top' ? 1 : -1);
      camera.position.copy(controls.target).addScaledVector(direction.normalize(), span * 2);
      controls.update();
      showHover(null);
      invalidate();
    }
    function highlight(refs) {
      selected = new Set(refs.map(ref => String(ref).toUpperCase()));
      recolor();
    }
    function setWelded(refs) {
      weldedRefs.clear();
      refs.forEach(ref => weldedRefs.add(String(ref).toUpperCase()));
      for (const layer of layers) {
        if (!layer) continue;
        layer.marks.forEach((mark, i) => layer.welded.setX(i, +weldedRefs.has(mark.key)));
        layer.welded.needsUpdate = true;
      }
      invalidate();
    }
    window.fabView = { setSide, highlight, setWelded };
    setSide('iso');
    // Measure the opening pose once; later orbit angles never drive the frustum.
    camera.updateMatrixWorld();
    const openingSize = new T.Box3(new T.Vector3(0, 0, -thickness / 2), new T.Vector3(width, height, thickness / 2))
      .applyMatrix4(camera.matrixWorldInverse).getSize(new T.Vector3());
    resize();
    observer = new ResizeObserver(resize);
    observer.observe(viewport);
    controls.addEventListener('change', () => { showHover(null); invalidate(); });

    const ray = new T.Raycaster(), pointer = new T.Vector2(), hit = new T.Vector3();
    function pick(event) {
      const side = face(), layer = layers[side];
      if (!layer || !ready || failed) return null;
      const rect = canvas.getBoundingClientRect();
      pointer.set(2 * (event.clientX - rect.left) / rect.width - 1, 1 - 2 * (event.clientY - rect.top) / rect.height);
      camera.updateMatrixWorld();
      ray.setFromCamera(pointer, camera);
      const { origin, direction } = ray.ray;
      if (Math.abs(direction.z) < 0.00001) return null;
      ray.ray.at(((side ? -z : z) - origin.z) / direction.z, hit);
      const slop = event.pointerType === 'touch' ? 8 * (camera.top - camera.bottom) / (camera.zoom * rect.height) : 0;
      let best = null, nearest = Infinity, area = Infinity;
      for (const mark of layer.marks) {
        const dx = hit.x - mark.x, dy = hit.y - mark.y;
        const u = Math.abs(dx * mark.cos + dy * mark.sin) - mark.width / 2;
        const v = Math.abs(dy * mark.cos - dx * mark.sin) - mark.height / 2;
        const d = Math.max(u, 0) ** 2 + Math.max(v, 0) ** 2;
        const size = mark.width * mark.height;
        if (d <= slop * slop && (d < nearest || (d === nearest && size < area))) {
          best = mark; nearest = d; area = size;
        }
      }
      return best;
    }
    let tap = null;
    canvas.addEventListener('pointerdown', e => {
      tap = e.button === 0 && e.isPrimary ? { id: e.pointerId, x: e.clientX, y: e.clientY } : null;
      showHover(null);
    });
    const moved = e => Math.hypot(e.clientX - tap.x, e.clientY - tap.y) > (e.pointerType === 'touch' ? 8 : 4);
    canvas.addEventListener('pointermove', e => {
      if (tap && moved(e)) tap = null;
      if (!e.buttons && e.pointerType !== 'touch') showHover(pick(e), e);
    });
    canvas.addEventListener('pointerup', e => {
      const mark = tap && tap.id === e.pointerId && !moved(e) ? pick(e) : null;
      tap = null;
      if (!mark) return;
      highlight([mark.ref]);
      showHover(mark, e);
      window.fabPicked?.(mark.ref);
    });
    canvas.addEventListener('pointercancel', () => { tap = null; showHover(null); });
    canvas.addEventListener('pointerleave', () => showHover(null));

    const loader = new T.TextureLoader();
    const textures = await Promise.all([data.top, data.bottom].map(url => loader.loadAsync(url)));
    if (failed) return;
    const materials = textures.map(texture => {
      // ExtrudeGeometry uses millimetres for face UVs. Both PNGs use the SAME XY frame.
      texture.repeat.set(1 / width, 1 / height);
      texture.colorSpace = T.SRGBColorSpace;
      texture.anisotropy = Math.min(4, renderer.capabilities.getMaxAnisotropy());
      renderer.initTexture(texture);
      return new T.MeshBasicMaterial({ map: texture });
    });
    materials.push(new T.MeshLambertMaterial({ color: 0x997b4c }));
    scene.add(new T.Mesh(boardGeometry(data), materials));
    scene.add(new T.AmbientLight(0xffffff, 1.3));
    const light = new T.DirectionalLight(0xffffff, 2);
    light.position.set(-1, 2, 3);
    scene.add(light);
    loaded = true;
    invalidate();
  }

  start().catch(fail);
})();

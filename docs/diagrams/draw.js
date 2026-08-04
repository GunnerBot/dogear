/**
 * @fileoverview Hand-drawn diagram primitives on top of rough.js.
 *
 * Everything is drawn into an SVG so the render stays crisp at any device
 * scale factor; `build.sh` screenshots the page at 2x. Every shape passes an
 * explicit `seed`, taken from a counter that resets per scene, so the same
 * scene always produces the same wobble - a rebuild has to be a no-op diff.
 */

const SVG_NS = 'http://www.w3.org/2000/svg';

/** Palettes. The accent is the product's yellow, used sparingly. */
const THEMES = {
  light: {
    bg: '#fffcf4',
    ink: '#22252c',
    soft: '#6b6e77',
    frame: '#bdb6a4',
    node: '#ffffff',
    store: '#fdf6e3',
    accent: '#fcd535',
    accentInk: '#7a5a00',
    // Whether panel titles get a highlighter swipe; see `panel`.
    marker: true,
  },
  dark: {
    bg: '#14161b',
    ink: '#ece8e1',
    soft: '#9ba1ac',
    frame: '#4b515d',
    node: '#1d2027',
    store: '#26241d',
    accent: '#fcd535',
    accentInk: '#c79f00',
    marker: false,
  },
};

/** Counter behind every shape's `seed`; reset by `render`. */
let seedCounter = 0;

/** @return {number} the next deterministic rough.js seed. */
function seed() {
  return ++seedCounter;
}

/**
 * @param {string} name SVG element name.
 * @param {!Object<string, string|number>} attrs Attributes to set.
 * @return {!Element}
 */
function el(name, attrs) {
  const node = document.createElementNS(SVG_NS, name);
  for (const [key, value] of Object.entries(attrs)) {
    node.setAttribute(key, String(value));
  }
  return node;
}

/**
 * Draws centred, line-broken text.
 *
 * @param {!Element} g Parent group.
 * @param {number} cx Centre x.
 * @param {number} cy Centre y of the whole block.
 * @param {!Array<string>} lines One entry per rendered line.
 * @param {{size: number, fill: string, anchor: (string|undefined),
 *     weight: (string|undefined)}} opts Text options.
 */
function label(g, cx, cy, lines, opts) {
  const lead = opts.size * 1.22;
  const top = cy - ((lines.length - 1) * lead) / 2;
  lines.forEach((line, i) => {
    const text = el('text', {
      x: cx,
      y: top + i * lead + opts.size * 0.35,
      'text-anchor': opts.anchor || 'middle',
      'font-size': opts.size,
      fill: opts.fill,
    });
    text.textContent = line;
    g.appendChild(text);
  });
}

/** Shared rough.js character for every stroke in the diagrams. */
function sketch(extra) {
  return Object.assign(
      {roughness: 1.35, bowing: 1.6, strokeWidth: 1.9, seed: seed()}, extra);
}

/**
 * A dashed frame with a highlighter-marked title: the `subgraph` box.
 *
 * @param {!Object} ctx Scene context.
 * @param {{x: number, y: number, w: number, h: number, title: string,
 *     titleSize: (number|undefined)}} spec Frame spec.
 */
function panel(ctx, spec) {
  const t = ctx.theme;
  ctx.g.appendChild(ctx.rc.rectangle(spec.x, spec.y, spec.w, spec.h, sketch({
    stroke: t.frame,
    strokeWidth: 1.6,
    strokeLineDash: [11, 9],
    roughness: 1.1,
  })));
  const size = spec.titleSize || 27;
  const x = spec.x + 26;
  const y = spec.y + 8 + size;
  // On paper the title is inked over a highlighter swipe. On a dark page the
  // same swipe would put light ink on yellow, so the accent moves into the
  // lettering instead and the marker goes away.
  if (t.marker) {
    ctx.g.appendChild(ctx.rc.line(
        x - 4, y + 4, x + spec.title.length * size * 0.46, y + 4,
        sketch({stroke: t.accent, strokeWidth: size * 0.62, roughness: 2.4})));
  }
  label(ctx.g, x, y - size * 0.32, [spec.title], {
    size: size,
    fill: t.marker ? t.ink : t.accent,
    anchor: 'start',
  });
}

/**
 * A process node.
 *
 * @param {!Object} ctx Scene context.
 * @param {{x: number, y: number, w: number, h: number,
 *     lines: !Array<string>, size: (number|undefined),
 *     accent: (boolean|undefined)}} spec Node spec.
 * @return {!Object} the same spec, for anchoring arrows.
 */
function box(ctx, spec) {
  const t = ctx.theme;
  ctx.g.appendChild(ctx.rc.rectangle(spec.x, spec.y, spec.w, spec.h, sketch({
    stroke: spec.accent ? t.accentInk : t.ink,
    fill: spec.accent ? t.accent : t.node,
    fillStyle: spec.accent ? 'hachure' : 'solid',
    fillWeight: 2.2,
    hachureGap: 7,
  })));
  label(ctx.g, spec.x + spec.w / 2, spec.y + spec.h / 2, spec.lines, {
    size: spec.size || 17,
    fill: t.ink,
  });
  return spec;
}

/**
 * A datastore node - the `[( )]` cylinder.
 *
 * @param {!Object} ctx Scene context.
 * @param {{x: number, y: number, w: number, h: number,
 *     lines: !Array<string>, size: (number|undefined)}} spec Node spec.
 * @return {!Object} the same spec, for anchoring arrows.
 */
function cylinder(ctx, spec) {
  const t = ctx.theme;
  const ry = Math.min(16, spec.h * 0.18);
  const rx = spec.w / 2;
  const cx = spec.x + rx;
  const top = spec.y + ry;
  const bottom = spec.y + spec.h - ry;
  const right = spec.x + spec.w;
  // One closed silhouette - sides, bottom bulge, and the ellipse's back edge -
  // so the fill can never wander off the outline the way separate shapes did.
  const silhouette = [
    `M ${spec.x} ${top}`,
    `L ${spec.x} ${bottom}`,
    `A ${rx} ${ry} 0 0 0 ${right} ${bottom}`,
    `L ${right} ${top}`,
    `A ${rx} ${ry} 0 0 0 ${spec.x} ${top}`,
    'Z',
  ].join(' ');
  const opts = {stroke: t.ink, roughness: 1, bowing: 1};
  ctx.g.appendChild(ctx.rc.path(
      silhouette,
      sketch(Object.assign({fill: t.store, fillStyle: 'solid'}, opts))));
  // The lip: the front half of the same ellipse, on the same two endpoints.
  ctx.g.appendChild(ctx.rc.path(
      `M ${spec.x} ${top} A ${rx} ${ry} 0 0 0 ${right} ${top}`, sketch(opts)));
  label(ctx.g, cx, spec.y + spec.h / 2 + ry * 0.5, spec.lines,
        {size: spec.size || 17, fill: t.ink});
  return spec;
}

/**
 * A decision node - the `{ }` diamond. Accent-filled: the gate is the point
 * of both diagrams.
 *
 * @param {!Object} ctx Scene context.
 * @param {{cx: number, cy: number, w: number, h: number,
 *     lines: !Array<string>, size: (number|undefined)}} spec Node spec.
 * @return {!Object} the same spec, for anchoring arrows.
 */
function diamond(ctx, spec) {
  const t = ctx.theme;
  const points = [
    [spec.cx, spec.cy - spec.h / 2],
    [spec.cx + spec.w / 2, spec.cy],
    [spec.cx, spec.cy + spec.h / 2],
    [spec.cx - spec.w / 2, spec.cy],
  ];
  // Opaque backing first: the hachure alone leaves the label sitting on the
  // page background, which is unreadable once the page is dark.
  ctx.g.appendChild(ctx.rc.polygon(
      points, sketch({stroke: 'none', fill: t.node, fillStyle: 'solid'})));
  ctx.g.appendChild(ctx.rc.polygon(points, sketch({
    stroke: t.accentInk,
    fill: t.accent,
    fillStyle: 'hachure',
    fillWeight: 1.7,
    hachureGap: 14,
  })));
  const size = spec.size || 17;
  const width =
      Math.max(...spec.lines.map((line) => line.length)) * size * 0.5 + 16;
  const height = spec.lines.length * size * 1.22 + 8;
  ctx.g.appendChild(el('rect', {
    x: spec.cx - width / 2,
    y: spec.cy - height / 2,
    width: width,
    height: height,
    rx: 7,
    fill: t.node,
  }));
  label(ctx.g, spec.cx, spec.cy, spec.lines, {size: size, fill: t.ink});
  return spec;
}

/**
 * A sketchy arrow. Two points draw a straight shaft, more draw a curve.
 *
 * @param {!Object} ctx Scene context.
 * @param {!Array<!Array<number>>} points Shaft path, start to tip.
 * @param {{color: (string|undefined), head: (number|undefined)}=} opts Options.
 */
function arrow(ctx, points, opts) {
  const t = ctx.theme;
  const stroke = (opts && opts.color) || t.ink;
  const shaft = points.length > 2 ?
      ctx.rc.curve(points, sketch({stroke: stroke})) :
      ctx.rc.line(points[0][0], points[0][1], points[1][0], points[1][1],
                  sketch({stroke: stroke}));
  ctx.g.appendChild(shaft);

  const tip = points[points.length - 1];
  const prev = points[points.length - 2];
  const angle = Math.atan2(tip[1] - prev[1], tip[0] - prev[0]);
  const len = (opts && opts.head) || 15;
  const spread = 0.42;
  for (const side of [-1, 1]) {
    const a = angle + Math.PI + side * spread;
    ctx.g.appendChild(ctx.rc.line(
        tip[0], tip[1], tip[0] + Math.cos(a) * len, tip[1] + Math.sin(a) * len,
        sketch({stroke: stroke, roughness: 0.9})));
  }
}

/**
 * An edge label, on a background patch so it never collides with its shaft.
 *
 * @param {!Object} ctx Scene context.
 * @param {number} cx Centre x.
 * @param {number} cy Centre y.
 * @param {!Array<string>} lines One entry per rendered line.
 * @param {number=} size Font size.
 */
function edgeLabel(ctx, cx, cy, lines, size) {
  const t = ctx.theme;
  const fontSize = size || 15;
  const width =
      Math.max(...lines.map((line) => line.length)) * fontSize * 0.46 + 12;
  const height = lines.length * fontSize * 1.22 + 6;
  ctx.g.appendChild(el('rect', {
    x: cx - width / 2,
    y: cy - height / 2,
    width: width,
    height: height,
    rx: 6,
    fill: t.bg,
  }));
  label(ctx.g, cx, cy, lines, {size: fontSize, fill: t.soft});
}

/** Reads `?scene=&theme=`, draws it, and sizes the page to match. */
function render() {
  const params = new URLSearchParams(location.search);
  const scene = SCENES[params.get('scene') || 'readme'];
  const theme = THEMES[params.get('theme') || 'light'];
  seedCounter = 0;

  const svg = el('svg', {
    width: scene.w,
    height: scene.h,
    viewBox: `0 0 ${scene.w} ${scene.h}`,
  });
  document.body.style.background = theme.bg;
  document.body.appendChild(svg);
  svg.appendChild(el('rect', {
    x: 0,
    y: 0,
    width: scene.w,
    height: scene.h,
    fill: theme.bg,
  }));

  const g = el('g', {});
  svg.appendChild(g);
  scene.draw({rc: rough.svg(svg), g: g, theme: theme});
}

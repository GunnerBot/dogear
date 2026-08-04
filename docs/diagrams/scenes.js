/**
 * @fileoverview The three diagram scenes, laid out by hand.
 *
 * Node labels, edges and edge labels are copied verbatim from the mermaid
 * source kept beside each image in the markdown - line breaks are the `<br/>`
 * the mermaid carried. If a scene and its mermaid ever disagree, the mermaid
 * is the record of what the system does; fix the scene.
 *
 * Coordinates are CSS pixels. GitHub renders README body content at roughly
 * 900px, so every scene is 940 wide and every label is sized to stay readable
 * once the browser scales it down to that.
 */

const SCENES = {
  /** README: the ingest/query overview (`flowchart TB`, two subgraphs). */
  readme: {
    w: 940,
    h: 928,
    draw(ctx) {
      panel(ctx, {x: 20, y: 46, w: 420, h: 690, title: '📥 Ingest'});
      panel(ctx, {x: 470, y: 46, w: 420, h: 690, title: '❓ Query'});

      // Ingest: a single chain that forks into the tree and the page rows.
      const u = box(ctx,
                    {x: 60, y: 124, w: 340, h: 48,
                     lines: ['PDF or .docx upload']});
      const api = box(ctx, {
        x: 60, y: 202, w: 340, h: 64,
        lines: ['api: store file,', 'enqueue job'],
      });
      const w = box(ctx, {
        x: 60, y: 296, w: 340, h: 64,
        lines: ['worker claims job', '(SKIP LOCKED)'],
      });
      const e = box(ctx,
                    {x: 60, y: 390, w: 340, h: 48, lines: ['engine /index']});
      const norm = box(ctx, {
        x: 60, y: 468, w: 340, h: 64,
        lines: ['normalise to a', 'text-bearing PDF'],
      });
      const ocr = box(ctx, {
        x: 60, y: 562, w: 340, h: 64,
        lines: ['per-page OCR', 'only where text is missing'],
        size: 16,
      });
      box(ctx, {
        x: 42, y: 656, w: 198, h: 64, size: 15,
        lines: ['structure:', 'titles + page ranges'],
      });
      box(ctx, {x: 258, y: 656, w: 160, h: 64, lines: ['per-page text'],
                size: 15});

      // Query: the gate is the whole point - no evidence, no model call.
      const q = box(ctx,
                    {x: 500, y: 124, w: 360, h: 48, lines: ['your question']});
      const lex = box(ctx, {
        x: 486, y: 202, w: 388, h: 64, size: 16,
        lines: ['api: literal probe +', 'full-text, ranked by rarity'],
      });
      diamond(ctx, {
        cx: 680, cy: 340, w: 216, h: 100, size: 16,
        lines: ['evidence', 'found?'],
      });
      box(ctx, {
        x: 476, y: 432, w: 192, h: 68, size: 15,
        lines: ["'nothing matched'", 'no model call'],
      });
      const ret = box(ctx, {
        x: 694, y: 432, w: 192, h: 68, size: 15,
        lines: ['engine /retrieve', 'trees + proven passages'],
      });
      const ans = box(ctx, {
        x: 556, y: 542, w: 306, h: 64, size: 16,
        lines: ['answer with inline', 'citation markers'],
      });
      box(ctx, {
        x: 520, y: 638, w: 342, h: 64, size: 16,
        lines: ['web: answer, sources,', 'PDF open at the page'],
      });

      // One store, written by ingest and read by query.
      cylinder(ctx, {x: 330, y: 794, w: 260, h: 88, lines: ['Postgres'],
                     size: 20});

      const chain = [u, api, w, e, norm, ocr];
      for (let i = 0; i < chain.length - 1; i++) {
        arrow(ctx, [[230, chain[i].y + chain[i].h], [230, chain[i + 1].y - 4]]);
      }
      arrow(ctx, [[210, 626], [160, 640], [141, 652]]);
      arrow(ctx, [[255, 626], [310, 640], [332, 652]]);
      arrow(ctx, [[141, 720], [220, 780], [336, 828]]);
      arrow(ctx, [[344, 720], [400, 760], [452, 796]]);

      arrow(ctx, [[680, q.y + q.h], [680, lex.y - 4]]);
      arrow(ctx, [[680, lex.y + lex.h], [680, 286]]);
      arrow(ctx, [[600, 372], [585, 400], [580, 428]]);
      edgeLabel(ctx, 556, 396, ['no']);
      arrow(ctx, [[760, 372], [775, 400], [782, 428]]);
      edgeLabel(ctx, 810, 396, ['yes']);
      arrow(ctx, [[ret.x + 90, ret.y + ret.h], [740, 522], [716, 538]]);
      arrow(ctx, [[709, ans.y + ans.h], [700, 634]]);

      // Query reads the same Postgres; routed outside the frame to stay clear.
      arrow(ctx, [
        [874, 228], [906, 244], [914, 470], [906, 760], [800, 844], [598, 840],
      ]);
    },
  },

  /** docs/architecture.md, first half of `flowchart LR`. */
  archIngest: {
    w: 940,
    h: 690,
    draw(ctx) {
      panel(ctx, {
        x: 20, y: 44, w: 900, h: 610, titleSize: 24,
        title: 'Ingest - once per document, off the request path',
      });

      const u = box(ctx, {
        x: 45, y: 130, w: 200, h: 56, size: 16,
        lines: ['Upload PDF', 'or .docx'],
      });
      const api = box(ctx, {
        x: 285, y: 120, w: 300, h: 76, size: 16,
        lines: ['api: store original,', 'insert document,', 'enqueue job'],
      });
      const queue = cylinder(ctx, {
        x: 640, y: 120, w: 250, h: 80, size: 16,
        lines: ['ingestion_job queue'],
      });
      const worker =
          box(ctx, {x: 700, y: 262, w: 150, h: 50, lines: ['worker']});
      const engine =
          box(ctx, {x: 470, y: 262, w: 150, h: 50, lines: ['engine']});
      const norm = box(ctx, {
        x: 45, y: 250, w: 380, h: 74, size: 16,
        lines: ['normalise to a text-bearing PDF', 'docx to PDF, per-page OCR'],
      });
      const tree = box(ctx, {
        x: 45, y: 410, w: 270, h: 74, size: 16,
        lines: ['structure inference', 'titles + page ranges'],
      });
      const pages = box(ctx, {
        x: 345, y: 410, w: 235, h: 74, size: 16,
        lines: ['per-page text', 'one row per page'],
      });
      cylinder(ctx, {
        x: 650, y: 402, w: 250, h: 90, size: 15,
        lines: ['object storage', 'original + viewable PDF'],
      });
      cylinder(ctx, {
        x: 140, y: 532, w: 350, h: 92, size: 15,
        lines: ['Postgres', 'document_tree + document_page'],
      });

      arrow(ctx, [[u.x + u.w, 158], [api.x - 4, 158]]);
      arrow(ctx, [[api.x + api.w, 158], [queue.x - 4, 158]]);
      arrow(ctx, [[706, queue.y + queue.h], [716, worker.y - 4]]);
      edgeLabel(ctx, 636, 228, ['SELECT ... FOR UPDATE', 'SKIP LOCKED'], 14);
      arrow(ctx, [[worker.x, 287], [engine.x + engine.w + 4, 287]]);
      edgeLabel(ctx, 660, 275, ['POST /index'], 14);
      arrow(ctx, [[engine.x, 287], [norm.x + norm.w + 4, 287]]);
      arrow(ctx, [[150, norm.y + norm.h], [160, tree.y - 4]]);
      arrow(ctx, [[330, norm.y + norm.h], [420, 370], [452, tree.y - 4]]);
      arrow(ctx, [[390, norm.y + norm.h], [520, 366], [612, 396], [648, 424]]);
      arrow(ctx, [[190, tree.y + tree.h], [230, 512], [262, 546]]);
      arrow(ctx, [[450, pages.y + pages.h], [420, 512], [396, 544]]);
    },
  },

  /** docs/architecture.md, second half of `flowchart LR`. */
  archQuery: {
    w: 940,
    h: 538,
    draw(ctx) {
      panel(ctx, {
        x: 20, y: 44, w: 900, h: 458, titleSize: 24,
        title: 'Query - every question, no LLM in retrieval',
      });

      const question =
          box(ctx, {x: 45, y: 138, w: 165, h: 52, lines: ['Question']});
      const lexical = box(ctx, {
        x: 250, y: 118, w: 375, h: 92, size: 16,
        lines: [
          'api: lexical search',
          'exact literal probe + full-text,',
          'ranked by measured rarity',
        ],
      });
      diamond(ctx, {
        cx: 772, cy: 164, w: 230, h: 108, size: 16,
        lines: ['any evidence?'],
      });
      const abstain = box(ctx, {
        x: 632, y: 258, w: 288, h: 74, size: 15,
        lines: ["abstain: 'nothing matched'",
                'no engine call, no citations'],
      });
      cylinder(ctx, {
        x: 230, y: 262, w: 330, h: 90, size: 15,
        lines: ['Postgres', 'document_tree + document_page'],
      });
      const retrieve = box(ctx, {
        x: 632, y: 398, w: 288, h: 74, size: 15,
        lines: ['engine POST /retrieve', 'trees + proven passages'],
      });
      const answer = box(ctx, {
        x: 306, y: 408, w: 275, h: 54, size: 15,
        lines: ['answer with [[cite:node]] markers'],
      });
      box(ctx, {
        x: 40, y: 398, w: 240, h: 74, size: 15,
        lines: ['web: answer, source list,', 'PDF open at the cited page'],
      });

      arrow(ctx, [[question.x + question.w, 164], [lexical.x - 4, 164]]);
      arrow(ctx, [[lexical.x + lexical.w, 164], [653, 164]]);
      arrow(ctx, [[400, lexical.y + lexical.h], [398, 268]]);
      arrow(ctx, [[772, 220], [776, 254]]);
      edgeLabel(ctx, 806, 238, ['no']);
      arrow(ctx, [[706, 197], [600, 258], [582, 344], [628, 412]]);
      edgeLabel(ctx, 578, 250, ['yes']);
      arrow(ctx, [[retrieve.x, 435], [answer.x + answer.w + 4, 435]]);
      arrow(ctx, [[answer.x, 435], [284, 435]]);
    },
  },
};

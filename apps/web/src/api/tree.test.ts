import {describe, expect, it} from 'vitest';
import {mapTreeNode, toTreeNodes} from './documents';

/** A wire node builder, so each test states only what it cares about. */
function wire(over: Record<string, unknown> = {}) {
  return {
    node_id: 'n',
    title: 'Section',
    start_index: 1,
    end_index: 1,
    ...over,
  } as Parameters<typeof mapTreeNode>[0];
}

describe('mapTreeNode (wire tree -> domain outline)', () => {
  it('maps ids, title, summary, and 1-based page range', () => {
    expect(
      mapTreeNode(
        wire({
          node_id: 'intro',
          title: 'Introduction',
          summary: 'Sets up the problem.',
          start_index: 3,
          end_index: 7,
        }),
      ),
    ).toEqual({
      id: 'intro',
      title: 'Introduction',
      summary: 'Sets up the problem.',
      startPage: 3,
      endPage: 7,
      children: [],
    });
  });

  it('drops a null/absent summary to undefined', () => {
    expect(mapTreeNode(wire({summary: null})).summary).toBeUndefined();
    expect(mapTreeNode(wire()).summary).toBeUndefined();
  });

  it('preserves nesting depth and per-level page ranges', () => {
    const node = mapTreeNode(
      wire({
        title: 'Part I',
        start_index: 1,
        end_index: 20,
        nodes: [
          wire({
            title: 'Chapter 1',
            start_index: 1,
            end_index: 10,
            nodes: [wire({title: '1.1', start_index: 2, end_index: 4})],
          }),
          wire({title: 'Chapter 2', start_index: 11, end_index: 20}),
        ],
      }),
    );

    expect(node.children).toHaveLength(2);
    expect(node.children[0].title).toBe('Chapter 1');
    expect(node.children[0].children).toHaveLength(1);
    expect(node.children[0].children[0]).toMatchObject({
      title: '1.1',
      startPage: 2,
      endPage: 4,
    });
    expect(node.children[1]).toMatchObject({startPage: 11, endPage: 20});
  });

  it('clamps a backwards range so endPage is never before startPage', () => {
    expect(mapTreeNode(wire({start_index: 9, end_index: 4}))).toMatchObject({
      startPage: 9,
      endPage: 9,
    });
  });
});

describe('toTreeNodes (tree response -> domain outline)', () => {
  it('reads nodes from the real {document_id, tree: {nodes}} shape', () => {
    const nodes = toTreeNodes({
      document_id: 'doc-1',
      tree: {
        nodes: [
          {
            node_id: '0002',
            title: 'Overview',
            summary: 'The gist.',
            start_index: 1,
            end_index: 4,
            nodes: [
              {
                node_id: '0003',
                title: 'Details',
                summary: null,
                start_index: 2,
                end_index: 3,
              },
            ],
          },
        ],
      },
    });

    expect(nodes).toEqual([
      {
        id: '0002',
        title: 'Overview',
        summary: 'The gist.',
        startPage: 1,
        endPage: 4,
        children: [
          {
            id: '0003',
            title: 'Details',
            summary: undefined,
            startPage: 2,
            endPage: 3,
            children: [],
          },
        ],
      },
    ]);
  });

  it('yields an empty outline for a missing/empty tree (still indexing)', () => {
    expect(toTreeNodes({document_id: 'doc-1'})).toEqual([]);
    expect(toTreeNodes({document_id: 'doc-1', tree: null})).toEqual([]);
    expect(toTreeNodes({document_id: 'doc-1', tree: {nodes: []}})).toEqual([]);
    expect(toTreeNodes(null)).toEqual([]);
  });

  it('tolerates a bare array shape defensively', () => {
    const nodes = toTreeNodes([
      {node_id: 'n', title: 'Section', start_index: 1, end_index: 1},
    ]);
    expect(nodes).toMatchObject([{id: 'n', startPage: 1, endPage: 1}]);
  });
});

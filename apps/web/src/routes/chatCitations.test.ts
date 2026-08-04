import {describe, expect, it} from 'vitest';
import type {Reference} from '../api';
import {mapMessage} from '../api/sessions';
import {
  CITE_SCHEME,
  remarkCitations,
  splitCiteMarkers,
  stripPartialMarker,
} from './chatCitations';

function ref(nodeId: string, page = 1): Reference {
  return {
    id: nodeId,
    nodeId,
    documentId: 'doc-1',
    page,
    label: `p.${page}`,
  };
}

describe('splitCiteMarkers', () => {
  it('splits prose around a single marker', () => {
    expect(splitCiteMarkers('Revenue grew.[[cite:n1]] Next.')).toEqual([
      {type: 'text', value: 'Revenue grew.'},
      {type: 'cite', nodeId: 'n1'},
      {type: 'text', value: ' Next.'},
    ]);
  });

  it('keeps adjacent markers as adjacent chips with no empty text between', () => {
    expect(splitCiteMarkers('Claim[[cite:a]][[cite:b]]done')).toEqual([
      {type: 'text', value: 'Claim'},
      {type: 'cite', nodeId: 'a'},
      {type: 'cite', nodeId: 'b'},
      {type: 'text', value: 'done'},
    ]);
  });

  it('returns plain text unchanged when there are no markers', () => {
    expect(splitCiteMarkers('just words')).toEqual([
      {type: 'text', value: 'just words'},
    ]);
  });

  it('is re-entrant (global regex lastIndex is reset each call)', () => {
    const input = 'x[[cite:n]]y';
    expect(splitCiteMarkers(input)).toEqual(splitCiteMarkers(input));
  });
});

describe('marker -> chip mapping', () => {
  // The render maps a marker's node id to its reference; an unmatched node is
  // dropped. This mirrors what the `cite:` link component does at render time.
  const byNode = new Map([ref('n1', 12), ref('n2', 4)].map((r) => [r.nodeId, r]));
  const resolve = (nodeId: string) => byNode.get(nodeId) ?? null;

  it('maps each marker to the right reference', () => {
    const chips = splitCiteMarkers('A[[cite:n1]] B[[cite:n2]]')
      .filter((s) => s.type === 'cite')
      .map((s) => resolve((s as {nodeId: string}).nodeId));
    expect(chips.map((r) => r?.page)).toEqual([12, 4]);
  });

  it('drops a marker whose node has no matching reference', () => {
    const chips = splitCiteMarkers('A[[cite:n1]] B[[cite:missing]]')
      .filter((s) => s.type === 'cite')
      .map((s) => resolve((s as {nodeId: string}).nodeId))
      .filter(Boolean);
    expect(chips).toHaveLength(1);
    expect(chips[0]?.nodeId).toBe('n1');
  });
});

describe('session-loaded message -> chips (regression)', () => {
  // A message reloaded from history must carry its references so the same
  // marker->chip transform used on a live answer produces the same chips.
  // Regression: history responses without references dropped every marker.
  it('resolves a loaded assistant message markers to its references', () => {
    const message = mapMessage({
      id: 'm1',
      role: 'assistant',
      content: 'Revenue grew 18%[[cite:n1]] on strong Q3 sales[[cite:n2]].',
      references: [
        {node_id: 'n1', document_id: 'doc-1', page_start: 12},
        {node_id: 'n2', document_id: 'doc-1', page_start: 4},
      ],
      created_at: '2026-01-01T00:00:00Z',
    });

    // Mirror AnswerMarkdown: build the node->reference map from the loaded
    // message and resolve each marker in its content.
    const byNode = new Map(message.references.map((r) => [r.nodeId, r]));
    const chips = splitCiteMarkers(message.content)
      .filter((s) => s.type === 'cite')
      .map((s) => byNode.get((s as {nodeId: string}).nodeId) ?? null);

    expect(chips.map((r) => r?.label)).toEqual(['p.12', 'p.4']);
  });
});

describe('stripPartialMarker', () => {
  it('removes an unterminated trailing marker', () => {
    expect(stripPartialMarker('Revenue grew [[cite:ab')).toBe('Revenue grew ');
  });

  it('leaves a complete marker in place', () => {
    expect(stripPartialMarker('Revenue grew [[cite:ab]]')).toBe(
      'Revenue grew [[cite:ab]]',
    );
  });
});

describe('remarkCitations', () => {
  it('rewrites markers in text nodes into cite:-scheme link nodes', () => {
    const tree = {
      type: 'root',
      children: [
        {
          type: 'paragraph',
          children: [{type: 'text', value: 'Grew.[[cite:n1]] Flat.'}],
        },
      ],
    };
    remarkCitations()(tree);
    const para = tree.children[0] as {children: Array<{type: string; url?: string}>};
    expect(para.children.map((c) => c.type)).toEqual(['text', 'link', 'text']);
    expect(para.children[1].url).toBe(`${CITE_SCHEME}n1`);
  });

  it('leaves marker-free trees untouched', () => {
    const tree = {
      type: 'root',
      children: [
        {type: 'paragraph', children: [{type: 'text', value: 'no cites here'}]},
      ],
    };
    remarkCitations()(tree);
    const para = tree.children[0] as {children: Array<{type: string}>};
    expect(para.children).toEqual([{type: 'text', value: 'no cites here'}]);
  });

  // Defensive trimming so an over-citing model never yields a spammy cluster.
  function cited(markers: string): {children: Array<{type: string; url?: string}>} {
    const tree = {
      type: 'root',
      children: [{type: 'paragraph', children: [{type: 'text', value: markers}]}],
    };
    remarkCitations({keyOf})(tree);
    return tree.children[0] as {children: Array<{type: string; url?: string}>};
  }

  // n1 and n3 share doc-1/p.12; n2 is doc-1/p.4. Same page -> same key.
  const pages = new Map([
    ['n1', 'doc-1|12|'],
    ['n2', 'doc-1|4|'],
    ['n3', 'doc-1|12|'],
  ]);
  const keyOf = (nodeId: string) => pages.get(nodeId) ?? nodeId;

  it('renders a page cited by adjacent markers only once', () => {
    // n1 and n3 both resolve to doc-1/p.12, so the second chip collapses away.
    const para = cited('Claim[[cite:n1]][[cite:n3]] done');
    const links = para.children.filter((c) => c.type === 'link');
    expect(links).toHaveLength(1);
    expect(links[0].url).toBe(`${CITE_SCHEME}n1`);
  });

  it('caps an adjacent group at exactly one chip by default', () => {
    // Three distinct pages stacked on one claim -> keep only the first.
    const distinct = new Map([
      ['a', 'doc-1|1|'],
      ['b', 'doc-1|2|'],
      ['c', 'doc-1|3|'],
    ]);
    const tree = {
      type: 'root',
      children: [
        {
          type: 'paragraph',
          children: [{type: 'text', value: 'X[[cite:a]][[cite:b]][[cite:c]]'}],
        },
      ],
    };
    remarkCitations({keyOf: (id: string) => distinct.get(id) ?? id})(tree);
    const para = tree.children[0] as {children: Array<{type: string; url?: string}>};
    const urls = para.children.filter((c) => c.type === 'link').map((c) => c.url);
    expect(urls).toEqual([`${CITE_SCHEME}a`]);
  });

  it('honors an explicit max above the default', () => {
    const distinct = new Map([
      ['a', 'doc-1|1|'],
      ['b', 'doc-1|2|'],
      ['c', 'doc-1|3|'],
    ]);
    const tree = {
      type: 'root',
      children: [
        {
          type: 'paragraph',
          children: [{type: 'text', value: 'X[[cite:a]][[cite:b]][[cite:c]]'}],
        },
      ],
    };
    remarkCitations({keyOf: (id: string) => distinct.get(id) ?? id, max: 2})(tree);
    const para = tree.children[0] as {children: Array<{type: string; url?: string}>};
    const urls = para.children.filter((c) => c.type === 'link').map((c) => c.url);
    expect(urls).toEqual([`${CITE_SCHEME}a`, `${CITE_SCHEME}b`]);
  });

  it('keeps chips on separate claims (prose breaks the group)', () => {
    // Same page cited on two different claims: prose between breaks the run, so
    // each claim keeps its own chip rather than deduping across the sentence.
    const para = cited('First[[cite:n1]] then second[[cite:n1]].');
    const links = para.children.filter((c) => c.type === 'link');
    expect(links).toHaveLength(2);
  });

  it('respects an explicit max of one', () => {
    const tree = {
      type: 'root',
      children: [
        {type: 'paragraph', children: [{type: 'text', value: 'Y[[cite:n1]][[cite:n2]]'}]},
      ],
    };
    remarkCitations({keyOf, max: 1})(tree);
    const para = tree.children[0] as {children: Array<{type: string}>};
    expect(para.children.filter((c) => c.type === 'link')).toHaveLength(1);
  });
});

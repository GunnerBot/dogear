import {describe, expect, it} from 'vitest';
import type {ChatStreamEvent, Reference, TraceStep} from '../api';
import {
  distinctSources,
  EMPTY_ANSWER,
  evidenceLabel,
  groupTraceSteps,
  queryLiterals,
  questionBefore,
  reduceAnswer,
  referenceToSource,
  sourceEvidence,
  summarizeReferences,
  summarizeTrace,
} from './chat';

function ref(id: string, documentId: string, page = 1): Reference {
  return {
    id,
    nodeId: id,
    documentId,
    documentName: `Doc ${documentId}`,
    page,
    label: `p.${page}`,
  };
}

/** Fold a whole event sequence, mirroring how the stream is consumed. */
function fold(events: ChatStreamEvent[]) {
  return events.reduce(reduceAnswer, EMPTY_ANSWER);
}

describe('reduceAnswer (stream accumulation)', () => {
  it('appends token text in order', () => {
    const state = fold([
      {type: 'token', text: 'Rev'},
      {type: 'token', text: 'enue '},
      {type: 'token', text: 'grew.'},
    ]);
    expect(state.content).toBe('Revenue grew.');
    expect(state.done).toBe(false);
  });

  it('collects references and de-duplicates by id', () => {
    const state = fold([
      {type: 'reference', reference: ref('r1', 'doc-1')},
      {type: 'reference', reference: ref('r1', 'doc-1')},
      {type: 'reference', reference: ref('r2', 'doc-2')},
    ]);
    expect(state.references.map((r) => r.id)).toEqual(['r1', 'r2']);
  });

  it('marks done and records the message id on the done event', () => {
    const state = fold([
      {type: 'token', text: 'Hi'},
      {type: 'done', messageId: 'm1', references: []},
    ]);
    expect(state).toMatchObject({content: 'Hi', done: true, messageId: 'm1'});
  });

  it('collects references delivered on the done event', () => {
    const state = fold([
      {type: 'token', text: 'Hi'},
      {type: 'done', messageId: 'm1', references: [ref('n1', 'doc-1', 3)]},
    ]);
    expect(state.references.map((r) => r.nodeId)).toEqual(['n1']);
  });

  it('unions done references with any streamed earlier, de-duplicating by id', () => {
    const state = fold([
      {type: 'reference', reference: ref('n1', 'doc-1')},
      {
        type: 'done',
        messageId: 'm1',
        references: [ref('n1', 'doc-1'), ref('n2', 'doc-2')],
      },
    ]);
    expect(state.references.map((r) => r.id)).toEqual(['n1', 'n2']);
  });

  it('accumulates trace steps in arrival order', () => {
    const state = fold([
      {type: 'trace', step: {type: 'read_structure', label: 'Read structure'}},
      {type: 'trace', step: {type: 'read_pages', label: 'Read pages 5, 12'}},
    ]);
    expect(state.trace.map((s) => s.label)).toEqual([
      'Read structure',
      'Read pages 5, 12',
    ]);
  });

  it('records follow-ups from the done event', () => {
    const state = fold([
      {type: 'token', text: 'Hi'},
      {type: 'done', messageId: 'm1', references: [], followUps: ['Why?']},
    ]);
    expect(state.followUps).toEqual(['Why?']);
  });

  it('defaults follow-ups to an empty list when the done event omits them', () => {
    const state = fold([{type: 'done', messageId: 'm1', references: []}]);
    expect(state.followUps).toEqual([]);
  });

  it('captures a terminal error', () => {
    const state = fold([{type: 'error', message: 'boom'}]);
    expect(state).toMatchObject({error: 'boom', done: true});
  });

  it('does not mutate the input state', () => {
    const next = reduceAnswer(EMPTY_ANSWER, {type: 'token', text: 'x'});
    expect(EMPTY_ANSWER.content).toBe('');
    expect(next).not.toBe(EMPTY_ANSWER);
  });
});

describe('summarizeReferences', () => {
  it('counts references and distinct documents', () => {
    expect(
      summarizeReferences([
        ref('r1', 'doc-1'),
        ref('r2', 'doc-1'),
        ref('r3', 'doc-2'),
      ]),
    ).toEqual({references: 3, documents: 2});
  });

  it('is zero for no references', () => {
    expect(summarizeReferences([])).toEqual({references: 0, documents: 0});
  });
});

function step(type: string, label: string, detail?: string): TraceStep {
  return {type, label, ...(detail ? {detail} : {})};
}

describe('groupTraceSteps (trace grouping)', () => {
  it('groups consecutive steps by document detail', () => {
    const groups = groupTraceSteps([
      step('read_structure', 'Structure', 'a.pdf'),
      step('read_pages', 'Pages 1-3', 'a.pdf'),
      step('read_pages', 'Pages 4-5', 'b.pdf'),
    ]);
    expect(groups.map((g) => [g.document, g.steps.length])).toEqual([
      ['a.pdf', 2],
      ['b.pdf', 1],
    ]);
  });

  it('opens a fresh group when the document recurs after another', () => {
    const groups = groupTraceSteps([
      step('read_pages', 'p1', 'a.pdf'),
      step('read_pages', 'p2', 'b.pdf'),
      step('read_pages', 'p3', 'a.pdf'),
    ]);
    expect(groups.map((g) => g.document)).toEqual(['a.pdf', 'b.pdf', 'a.pdf']);
  });

  it('carries detail-less steps as a null-document group', () => {
    const groups = groupTraceSteps([step('thought', 'Thinking about it')]);
    expect(groups).toEqual([
      {document: null, steps: [{type: 'thought', label: 'Thinking about it'}]},
    ]);
  });
});

describe('summarizeTrace (collapsed one-liner)', () => {
  it('counts distinct documents and steps', () => {
    expect(
      summarizeTrace([
        step('read_structure', 's', 'a.pdf'),
        step('read_pages', 'p', 'a.pdf'),
        step('read_pages', 'p', 'b.pdf'),
      ]),
    ).toBe('Read 2 documents · 3 steps');
  });

  it('singularizes and drops the document count when there is none', () => {
    expect(summarizeTrace([step('thought', 'x')])).toBe('Reasoning · 1 step');
  });
});

describe('distinctSources (one row per cited location)', () => {
  it('collapses references that land on the same document and page', () => {
    const refs = [
      {...ref('a', 'doc-1', 1), nodeId: '0000'},
      {...ref('b', 'doc-1', 1), nodeId: '0001'},
      {...ref('c', 'doc-1', 2), nodeId: '0002'},
      {...ref('d', 'doc-2', 1), nodeId: '0000'},
    ];
    expect(distinctSources(refs).map((r) => r.id)).toEqual(['a', 'c', 'd']);
  });

  it('keeps page ranges distinct from their first page', () => {
    const refs = [ref('a', 'doc-1', 1), {...ref('b', 'doc-1', 1), endPage: 2}];
    expect(distinctSources(refs)).toHaveLength(2);
  });

  it('is empty for no references', () => {
    expect(distinctSources([])).toEqual([]);
  });
});

describe('queryLiterals (rare strings a question is hunting for)', () => {
  it('picks out code-like tokens and drops ordinary words', () => {
    expect(
      queryLiterals('Which document mentions QS-209-F1, and what is it for?'),
    ).toEqual(['QS-209-F1']);
  });

  it('keeps a quoted span verbatim and orders longest first', () => {
    expect(queryLiterals('Find "cold chain excursion" in REV.01')).toEqual([
      'cold chain excursion',
      'REV.01',
    ]);
  });

  it('ignores short tokens and plain prose', () => {
    expect(queryLiterals('What is the return policy?')).toEqual([]);
  });
});

describe('sourceEvidence (proof, never a guess)', () => {
  const structural = ref('r1', 'doc-1', 3);

  it('reports a filename hit it can prove itself', () => {
    const evidence = sourceEvidence(
      structural,
      'QS-209-F1 Return Goods Log.pdf',
      'What is QS-209-F1 for?',
    );
    expect(evidence).toEqual({where: 'filename', literal: 'QS-209-F1'});
    expect(evidenceLabel(evidence!)).toBe(
      'Exact match for "QS-209-F1" in the filename',
    );
  });

  it('reports a page hit when the API proved one', () => {
    const evidence = sourceEvidence(
      {...structural, match: 'lexical'},
      'Unrelated Name.pdf',
      'Where does QS-209-F1 appear?',
    );
    expect(evidence).toEqual({where: 'page', literal: 'QS-209-F1'});
    expect(evidenceLabel(evidence!)).toBe(
      'Exact match for "QS-209-F1" on this page',
    );
  });

  it('names no literal for a page hit when the question had several', () => {
    const evidence = sourceEvidence(
      {...structural, match: 'lexical'},
      'Unrelated Name.pdf',
      'Compare QS-209-F1 with QS-302-F1',
    );
    expect(evidence).toEqual({where: 'page', literal: undefined});
    expect(evidenceLabel(evidence!)).toBe('Exact text match on this page');
  });

  it('stays silent for a structural pick with no proven literal', () => {
    expect(
      sourceEvidence(structural, 'Some Report.pdf', 'What is QS-209-F1 for?'),
    ).toBeNull();
    expect(
      sourceEvidence(structural, 'Some Report.pdf', 'Summarize the policy'),
    ).toBeNull();
  });
});

describe('questionBefore (the question an answer replies to)', () => {
  const thread = [
    {role: 'user', content: 'first'},
    {role: 'assistant', content: 'a1'},
    {role: 'user', content: 'second'},
    {role: 'assistant', content: 'a2'},
  ];

  it('finds the nearest preceding user message', () => {
    expect(questionBefore(thread, 3)).toBe('second');
    expect(questionBefore(thread, 1)).toBe('first');
  });

  it('is empty when nothing precedes it', () => {
    expect(questionBefore(thread, 0)).toBe('');
  });
});

describe('referenceToSource (chip -> viewer wiring)', () => {
  it('targets the reference document file and cited page', () => {
    const source = referenceToSource(ref('r1', 'doc-42', 12));
    expect(source.documentId).toBe('doc-42');
    expect(source.page).toBe(12);
    expect(source.title).toBe('Doc doc-42');
    expect(source.fileUrl).toMatch(/\/documents\/doc-42\/file$/);
    expect(source.referenceId).toBe('r1');
  });

  it('carries the cited page range through', () => {
    const source = referenceToSource({...ref('r1', 'doc-1', 5), endPage: 8});
    expect(source).toMatchObject({page: 5, endPage: 8});
  });
});

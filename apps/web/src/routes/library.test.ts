import {describe, expect, it} from 'vitest';
import type {Document, DocumentStatus} from '../api';
import {
  detectCompletions,
  filterDocuments,
  hasIndexing,
  removeDocuments,
} from './library';

function doc(filename: string, status: DocumentStatus): Document {
  return {id: filename, filename, status, pageCount: null, createdAt: ''};
}

describe('hasIndexing (poll gate)', () => {
  it('is true while any document is indexing or uploading', () => {
    expect(hasIndexing([doc('a', 'ready'), doc('b', 'indexing')])).toBe(true);
    expect(hasIndexing([doc('a', 'uploading')])).toBe(true);
  });

  it('is false once every document is settled (ready/failed)', () => {
    expect(hasIndexing([doc('a', 'ready'), doc('b', 'failed')])).toBe(false);
  });

  it('is false for an empty list, so polling never starts', () => {
    expect(hasIndexing([])).toBe(false);
  });
});

describe('detectCompletions (status-change → toast)', () => {
  it('reports indexing → ready as a success transition', () => {
    const prev = [doc('a', 'indexing')];
    const next = [doc('a', 'ready')];
    expect(detectCompletions(prev, next)).toEqual([
      {id: 'a', filename: 'a', to: 'ready'},
    ]);
  });

  it('reports indexing/uploading → failed as a failed transition', () => {
    expect(detectCompletions([doc('a', 'indexing')], [doc('a', 'failed')])).toEqual([
      {id: 'a', filename: 'a', to: 'failed'},
    ]);
    expect(detectCompletions([doc('b', 'uploading')], [doc('b', 'failed')])).toEqual([
      {id: 'b', filename: 'b', to: 'failed'},
    ]);
  });

  it('stays silent while a document is still indexing', () => {
    expect(detectCompletions([doc('a', 'indexing')], [doc('a', 'indexing')])).toEqual([]);
  });

  it('ignores a document that was already ready (no in-progress → done edge)', () => {
    expect(detectCompletions([doc('a', 'ready')], [doc('a', 'ready')])).toEqual([]);
  });

  it('ignores documents absent from the previous snapshot (first sighting)', () => {
    // A fresh upload appears as indexing; it must not toast until it settles.
    expect(detectCompletions([], [doc('a', 'indexing')])).toEqual([]);
    expect(detectCompletions([], [doc('a', 'ready')])).toEqual([]);
  });

  it('returns nothing when there is no prior snapshot to diff against', () => {
    expect(detectCompletions(null, [doc('a', 'ready')])).toEqual([]);
  });

  it('reports each finished document once across a mixed batch', () => {
    const prev = [doc('a', 'indexing'), doc('b', 'indexing'), doc('c', 'ready')];
    const next = [doc('a', 'ready'), doc('b', 'failed'), doc('c', 'ready')];
    expect(detectCompletions(prev, next)).toEqual([
      {id: 'a', filename: 'a', to: 'ready'},
      {id: 'b', filename: 'b', to: 'failed'},
    ]);
  });
});

describe('filterDocuments (search)', () => {
  const docs = [
    doc('Annual Report.pdf', 'ready'),
    doc('invoice-2024.pdf', 'ready'),
    doc('Meeting Notes.pdf', 'indexing'),
  ];

  it('matches case-insensitively on a filename substring', () => {
    expect(filterDocuments(docs, 'REPORT').map((d) => d.filename)).toEqual([
      'Annual Report.pdf',
    ]);
  });

  it('returns the full list for a blank or whitespace query', () => {
    expect(filterDocuments(docs, '   ')).toHaveLength(3);
    expect(filterDocuments(docs, '')).toHaveLength(3);
  });

  it('returns an empty list when nothing matches', () => {
    expect(filterDocuments(docs, 'zzz')).toEqual([]);
  });
});

describe('removeDocuments (list update after delete)', () => {
  const docs = [doc('a', 'ready'), doc('b', 'ready'), doc('c', 'indexing')];

  it('drops the deleted ids from the list', () => {
    expect(removeDocuments(docs, new Set(['b']))).toEqual([
      doc('a', 'ready'),
      doc('c', 'indexing'),
    ]);
  });

  it('removes several at once and leaves the rest untouched', () => {
    expect(removeDocuments(docs, new Set(['a', 'c']))).toEqual([
      doc('b', 'ready'),
    ]);
  });

  it('returns an equal list when nothing matches', () => {
    expect(removeDocuments(docs, new Set(['zzz']))).toEqual(docs);
  });
});

import {describe, expect, it} from 'vitest';
import {mapMessage, mapSession} from './sessions';

describe('mapSession (wire -> domain)', () => {
  it('maps snake_case fields to camelCase', () => {
    expect(
      mapSession({
        id: 's1',
        title: 'Q3 review',
        document_ids: ['doc-1', 'doc-2'],
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-02T00:00:00Z',
      }),
    ).toEqual({
      id: 's1',
      title: 'Q3 review',
      documentIds: ['doc-1', 'doc-2'],
      createdAt: '2026-01-01T00:00:00Z',
      updatedAt: '2026-01-02T00:00:00Z',
    });
  });
});

describe('mapMessage (session load)', () => {
  it('maps a message and its references, defaulting missing refs to []', () => {
    const message = mapMessage({
      id: 'm1',
      role: 'assistant',
      content: 'Revenue grew 18%.',
      references: [
        {
          node_id: 'n1',
          document_id: 'doc-1',
          page_start: 12,
          page_end: 12,
          snippet: 'Revenue grew 18%',
        },
      ],
      created_at: '2026-01-01T00:00:00Z',
    });
    expect(message.role).toBe('assistant');
    expect(message.references).toHaveLength(1);
    expect(message.references[0]).toMatchObject({
      id: 'doc-1#n1',
      nodeId: 'n1',
      documentId: 'doc-1',
      page: 12,
      label: 'p.12',
    });
  });

  it('tolerates a null references field', () => {
    const message = mapMessage({
      id: 'm2',
      role: 'user',
      content: 'What was revenue?',
      references: null,
      created_at: '2026-01-01T00:00:00Z',
    });
    expect(message.references).toEqual([]);
  });
});

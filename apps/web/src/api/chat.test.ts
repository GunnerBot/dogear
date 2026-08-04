import {describe, expect, it} from 'vitest';
import {parseFrame} from './chat';

describe('parseFrame (SSE frame parsing)', () => {
  it('parses a token event', () => {
    expect(parseFrame('data: {"type":"token","text":"Hello"}')).toEqual({
      type: 'token',
      text: 'Hello',
    });
  });

  it('joins multi-line data payloads before parsing', () => {
    const frame = 'event: message\ndata: {"type":"token",\ndata: "text":" world"}';
    expect(parseFrame(frame)).toEqual({type: 'token', text: ' world'});
  });

  it('normalizes a snake_case done reference into the domain shape', () => {
    const frame =
      'data: {"type":"done","message_id":"m9","references":[{' +
      '"node_id":"n1","document_id":"doc-1","page_start":12,' +
      '"page_end":14,"snippet":"Revenue grew"}]}';
    expect(parseFrame(frame)).toEqual({
      type: 'done',
      messageId: 'm9',
      references: [
        {
          id: 'doc-1#n1',
          nodeId: 'n1',
          documentId: 'doc-1',
          documentName: undefined,
          page: 12,
          endPage: 14,
          label: 'p.12-14',
          snippet: 'Revenue grew',
          match: undefined,
        },
      ],
      followUps: [],
    });
  });

  it('reads message_id and an empty reference list off a bare done event', () => {
    expect(parseFrame('data: {"type":"done","message_id":"m9"}')).toEqual({
      type: 'done',
      messageId: 'm9',
      references: [],
      followUps: [],
    });
  });

  it('surfaces a trace step event as-is', () => {
    const frame =
      'data: {"type":"trace","step":{"type":"read_pages",' +
      '"label":"Read pages 5, 12","detail":"report.pdf"}}';
    expect(parseFrame(frame)).toEqual({
      type: 'trace',
      step: {type: 'read_pages', label: 'Read pages 5, 12', detail: 'report.pdf'},
    });
  });

  it('drops a trace step with no label', () => {
    expect(
      parseFrame('data: {"type":"trace","step":{"type":"thought"}}'),
    ).toBeNull();
  });

  it('reads follow_ups off the done event', () => {
    const frame =
      'data: {"type":"done","message_id":"m9","follow_ups":' +
      '["What drove revenue?","How did costs change?"]}';
    expect(parseFrame(frame)).toEqual({
      type: 'done',
      messageId: 'm9',
      references: [],
      followUps: ['What drove revenue?', 'How did costs change?'],
    });
  });

  it('returns null for empty data and the [DONE] sentinel', () => {
    expect(parseFrame('event: ping')).toBeNull();
    expect(parseFrame('data: [DONE]')).toBeNull();
  });

  it('ignores the opening session frame rather than erroring', () => {
    expect(
      parseFrame('data: {"type":"session","session_id":"s1"}'),
    ).toBeNull();
  });

  it('yields an error event for malformed JSON rather than throwing', () => {
    expect(parseFrame('data: {not json')).toEqual({
      type: 'error',
      message: 'malformed stream event',
    });
  });
});

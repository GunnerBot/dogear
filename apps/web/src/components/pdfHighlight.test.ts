import {describe, expect, it} from 'vitest';
import {locatePassage} from './pdfHighlight';

describe('locatePassage', () => {
  it('finds a passage that lives inside a single item', () => {
    const items = ['Intro. ', 'Revenue grew 18% this year.', ' Outlook.'];
    const hit = locatePassage(items, 'Revenue grew 18%');
    expect(hit).not.toBeNull();
    expect(hit!.ranges).toEqual([{item: 1, start: 0, end: 16}]);
    expect(hit!.firstItem).toBe(1);
    expect(items[1].slice(0, 16)).toBe('Revenue grew 18%');
  });

  it('spans a passage across adjacent items', () => {
    const items = ['Revenue grew', 'sharply in', 'the fourth quarter.'];
    const hit = locatePassage(items, 'grew sharply in the fourth');
    expect(hit).not.toBeNull();
    // Highlights the tail of item 0, all of item 1, and the head of item 2.
    expect(hit!.ranges.map((r) => r.item)).toEqual([0, 1, 2]);
    const stitched = hit!.ranges
      .map((r) => items[r.item].slice(r.start, r.end))
      .join(' ');
    expect(stitched).toBe('grew sharply in the fourth');
  });

  it('matches despite differing whitespace and case', () => {
    const items = ['Net income   rose', 'to $4.2M'];
    const hit = locatePassage(items, 'net income rose to $4.2m');
    expect(hit).not.toBeNull();
    expect(hit!.firstItem).toBe(0);
  });

  it('falls back to a leading window when the full snippet is not present', () => {
    const items = ['The board approved a dividend increase for shareholders.'];
    const snippet =
      'The board approved a dividend increase that is not verbatim on the page';
    const hit = locatePassage(items, snippet);
    expect(hit).not.toBeNull();
    // Anchored on the leading words that do appear.
    expect(items[0].slice(hit!.ranges[0].start)).toContain('The board approved');
  });

  it('returns null when nothing matches', () => {
    const hit = locatePassage(['completely unrelated text'], 'quantum entangle');
    expect(hit).toBeNull();
  });

  it('returns null for empty input', () => {
    expect(locatePassage([], 'anything')).toBeNull();
    expect(locatePassage(['text'], '   ')).toBeNull();
  });
});

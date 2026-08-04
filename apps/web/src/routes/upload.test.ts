import {describe, expect, it} from 'vitest';
import {
  isSupportedUpload,
  partitionUploads,
  updateUpload,
  uploadsAllSucceeded,
  uploadsSettled,
  type UploadItem,
} from './upload';

/** A stand-in for File - only name/type are read by the predicate. */
function file(name: string, type = ''): File {
  return {name, type} as File;
}

function item(id: string, over: Partial<UploadItem> = {}): UploadItem {
  return {id, name: `${id}.pdf`, percent: 0, status: 'uploading', ...over};
}

const DOCX_TYPE =
  'application/vnd.openxmlformats-officedocument.wordprocessingml.document';

describe('isSupportedUpload (matches what dogear-api ingests)', () => {
  it('accepts PDF and .docx by extension, case-insensitively', () => {
    expect(isSupportedUpload(file('report.pdf'))).toBe(true);
    expect(isSupportedUpload(file('memo.docx'))).toBe(true);
    expect(isSupportedUpload(file('LOUD.PDF'))).toBe(true);
    expect(isSupportedUpload(file('LOUD.DOCX'))).toBe(true);
  });

  it('accepts by content-type when the name has no extension', () => {
    expect(isSupportedUpload(file('blob', 'application/pdf'))).toBe(true);
    expect(isSupportedUpload(file('blob', DOCX_TYPE))).toBe(true);
  });

  it('rejects formats the backend does not accept', () => {
    expect(isSupportedUpload(file('legacy.doc', 'application/msword'))).toBe(false);
    expect(isSupportedUpload(file('notes.txt', 'text/plain'))).toBe(false);
    expect(isSupportedUpload(file('sheet.xlsx'))).toBe(false);
    expect(isSupportedUpload(file('photo.png', 'image/png'))).toBe(false);
  });
});

describe('partitionUploads', () => {
  it('splits accepted from rejected, preserving order', () => {
    const files = [
      file('a.pdf'),
      file('b.txt'),
      file('c.docx'),
      file('d.png'),
    ];
    const {accepted, rejected} = partitionUploads(files);
    expect(accepted.map((f) => f.name)).toEqual(['a.pdf', 'c.docx']);
    expect(rejected.map((f) => f.name)).toEqual(['b.txt', 'd.png']);
  });
});

describe('updateUpload', () => {
  it('patches only the matching item', () => {
    const items = [item('a'), item('b')];
    expect(updateUpload(items, 'b', {percent: 40})).toEqual([
      item('a'),
      item('b', {percent: 40}),
    ]);
  });

  it('leaves the list unchanged when no id matches', () => {
    const items = [item('a')];
    expect(updateUpload(items, 'zzz', {percent: 99})).toEqual(items);
  });
});

describe('uploadsSettled (any file still uploading?)', () => {
  it('is false while a file is still uploading', () => {
    expect(uploadsSettled([item('a', {status: 'done'}), item('b')])).toBe(false);
  });

  it('is true once every file is done or errored', () => {
    expect(
      uploadsSettled([item('a', {status: 'done'}), item('b', {status: 'error'})]),
    ).toBe(true);
  });

  it('is false for an empty list', () => {
    expect(uploadsSettled([])).toBe(false);
  });
});

describe('uploadsAllSucceeded (auto-dismiss cue)', () => {
  it('is true only when every file uploaded cleanly', () => {
    expect(uploadsAllSucceeded([item('a', {status: 'done'})])).toBe(true);
  });

  it('is false when any file failed', () => {
    expect(
      uploadsAllSucceeded([item('a', {status: 'done'}), item('b', {status: 'error'})]),
    ).toBe(false);
  });

  it('is false while a file is still uploading', () => {
    expect(uploadsAllSucceeded([item('a', {status: 'done'}), item('b')])).toBe(false);
  });
});

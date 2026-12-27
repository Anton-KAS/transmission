import assert from 'node:assert/strict';
import { test } from 'node:test';
import { parseFolders, shortenPath } from '../src/download-folders.js';

const config = {
  display: 'label',
  folders: [{ path: '/Photos' }],
  restricted: true,
  version: 1,
};

test('reject the entire configuration on malformed or empty restricted lists', () => {
  for (const change of [
    { version: 2 },
    { display: 'unknown' },
    { restricted: 'true' },
    { folders: [] },
    { folders: null },
  ]) {
    assert.throws(() => parseFolders({ ...config, ...change }));
  }
  for (const path of [
    null,
    42,
    '',
    'relative',
    'C:relative',
    '/a\0b',
    '/x\ny',
  ]) {
    const folders = [...config.folders, { path }];
    assert.throws(() => parseFolders({ ...config, folders }));
  }
});

test('deduplicate exact paths only, preserving order and the first label', () => {
  const paths = [
    '/Volume/My Movies ',
    '/volume/My Movies ',
    '/媒体/电影',
    String.raw`C:\Data\Movies`,
    String.raw`\\host\share\TV`,
  ];
  const items = paths.map((path) => ({ path }));
  const { folders } = parseFolders({
    ...config,
    folders: [...items, { label: 'ignored', path: paths[2] }],
  });
  assert.deepEqual([...folders.keys()], paths);
  assert.notEqual(folders.get(paths[0]).label, folders.get(paths[1]).label);
  assert.equal(folders.get(paths[2]).label, '电影');
});

test('abbreviate in the middle without splitting a Unicode character', () => {
  const path = '/media/archive/library/Movies';
  const compact = shortenPath(path, (text) => text.length <= 15);
  assert.ok(
    compact.length <= 15 &&
      compact.startsWith('/media/') &&
      compact.endsWith('/Movies'),
  );
  const emoji = shortenPath(`/${'🎞'.repeat(60)}`, (text) => text.length <= 14);
  assert.ok(emoji.length <= 14 && emoji.isWellFormed() && emoji.endsWith('🎞'));
});

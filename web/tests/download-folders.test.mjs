import assert from 'node:assert/strict';
import { test } from 'node:test';
import { parseFolders, shortenPath } from '../src/download-folders.js';

const config = {
  display: 'label',
  folders: [{ path: '/Photos' }],
  restricted: true,
  version: 1,
};

test('reject invalid configurations without keeping a partial list', () => {
  for (const data of [
    null,
    {},
    { ...config, version: 2 },
    { ...config, display: 'unknown' },
    { ...config, restricted: 'true' },
    { ...config, folders: [] },
    { ...config, folders: null },
  ]) {
    assert.throws(() => parseFolders(data));
  }
  for (const item of [
    null,
    {},
    { path: 42 },
    { path: '' },
    { path: 'relative' },
    { path: 'C:relative' },
    { path: '/a\0b' },
    { icon: false, path: '/a' },
    { label: [], path: '/a' },
  ]) {
    assert.throws(() =>
      parseFolders({ ...config, folders: [...config.folders, item] }),
    );
  }
  assert.equal(
    parseFolders({ ...config, folders: [], restricted: false }).folders.size,
    0,
  );
});

test('paths stay exact and ordered, with the first duplicate winning', () => {
  const paths = [
    '/Volume/My Movies ',
    '/volume/My Movies ',
    '/媒体/电影',
    String.raw`C:\Data\Movies`,
    String.raw`\\host\share\TV`,
  ];
  for (const display of ['label', 'path', 'label_and_path']) {
    const { folders } = parseFolders({
      ...config,
      display,
      folders: [
        ...paths.map((path) => ({ path })),
        { label: 'ignored', path: paths[0] },
      ],
    });
    assert.deepEqual([...folders.keys()], paths);
    assert.notEqual(folders.get(paths[0]).label, folders.get(paths[1]).label);
    assert.equal(folders.get(paths[2]).label, '电影');
    assert.equal(folders.get(paths[3]).label, 'Movies');
    assert.equal(folders.get(paths[4]).label, 'TV');
  }
});

test('compact paths retain their endpoints and never split an emoji', () => {
  const path = '/media/archive/library/Movies';
  assert.equal(
    shortenPath(path, () => true),
    path,
  );
  assert.equal(
    shortenPath(path, (text) => text.length <= 15),
    '/media/…/Movies',
  );
  const long = `/${'🎞'.repeat(60)}`;
  const compact = shortenPath(long, (text) => text.length <= 14);
  assert.ok(compact.length <= 14 && compact.isWellFormed());
});

import assert from 'node:assert/strict';
import { Buffer } from 'node:buffer';
import { URL } from 'node:url';
import { test } from 'node:test';
import { chromium } from 'playwright';

const url = 'http://transmission.test/web/';
const folder = '/media/library/Documentary';
const destination = '/media/Video/Фильмы  ';
const folders = [
  { icon: '🎥', label: 'Documentary', path: folder },
  { icon: '🎬', label: 'Movies', path: destination },
];
const config = {
  display: 'label_and_path',
  folders,
  restricted: true,
  version: 1,
};

async function checkLayout(page) {
  await page.evaluate(async () => {
    const nextFrame = () =>
      new Promise((resolve) => {
        globalThis.requestAnimationFrame(resolve);
      });
    await nextFrame();
    await nextFrame();
  });
  const failures = await page
    .locator(
      '.destination-path:visible,.destination-trigger,.destination-option:visible',
    )
    .evaluateAll((nodes) =>
      nodes
        .filter(
          (node) =>
            node.scrollWidth > node.clientWidth + 1 ||
            node.getBoundingClientRect().right > globalThis.innerWidth ||
            node.getBoundingClientRect().left < 0 ||
            (node.matches('.destination-path') && node.clientHeight > 22),
        )
        .map((node) => node.outerHTML),
    );
  assert.deepEqual(failures, []);
}

test('download folders with an isolated 4.1.5 RPC fixture', async (t) => {
  const browser = await chromium.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ hasTouch: true });
  page.setDefaultTimeout(2500);
  let settings = config;
  let webRoot = '../build/web-folders';
  let reads = 0;
  let delayedSpace = null;
  const calls = [];
  const errors = [];
  page.on('pageerror', (error) => {
    errors.push(error);
  });
  await page.route('**/*', (route) => {
    const request = route.request();
    const { pathname } = new URL(request.url());
    if (pathname === '/web/download-folders.json') {
      ++reads;
      if (!settings) {
        return route.fulfill({ status: 404 });
      }
      return route.fulfill({ json: settings });
    }
    if (pathname !== '/rpc') {
      const asset = pathname.slice(5) || 'index.html';
      return route.fulfill({ path: `${webRoot}/${asset}` });
    }
    const { method, params } = request.postDataJSON();
    let result = {};
    if (method === 'session_get') {
      result = {
        download_dir: '/default',
        start_added_torrents: true,
        version: '4.1.5 (004527f)',
      };
    }
    if (method === 'torrent_get') {
      const torrent = {
        download_dir: '/old',
        id: 1,
        labels: [],
        name: 'Example',
        status: 0,
        tracker_stats: [],
        trackers: [],
      };
      result = {
        removed: [],
        torrents: [
          params.fields,
          params.fields.map((field) => torrent[field] ?? 0),
        ],
      };
    }
    if (method === 'free_space') {
      if (delayedSpace) {
        delayedSpace(route);
        delayedSpace = null;
        return null;
      }
      result = { path: params.path, size_bytes: 123_456_789 };
    }
    if (['torrent_add', 'torrent_set_location'].includes(method)) {
      calls.push({ method, params });
    }
    return route.fulfill({ json: { id: 'webui', jsonrpc: '2.0', result } });
  });
  const button = page.locator('.destination-trigger');
  const confirm = page.locator('.dialog-buttons button:last-child');
  const open = () => page.locator('#toolbar-open').click();
  const select = async (index = 0) => {
    await button.click();
    await page
      .getByRole('option')
      .and(page.locator('.destination-option'))
      .nth(index)
      .click();
  };
  const submit = async () => {
    await confirm.click();
    await button.waitFor({ state: 'detached' });
  };
  const hash = 'a'.repeat(40);
  await page.clock.install();
  await page.goto(`${url}?addtorrent=${hash}`);
  await button.waitFor();
  assert.ok(await confirm.isDisabled());
  await button.press('ArrowDown');
  await page.locator('.destination-preview').waitFor();
  await page.keyboard.press('o');
  assert.equal(await button.getAttribute('aria-expanded'), 'true');
  assert.equal(await page.locator('input[type=url]').inputValue(), hash);
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('Enter');
  assert.equal(calls.length, 0);
  await page.locator('.destination-space').getByText(/Free/).waitFor();
  await submit();
  assert.equal(calls[0].params.download_dir, destination);
  assert.equal(calls[0].params.filename, `magnet:?xt=urn:btih:${hash}`);
  await page.locator('#torrent-list li').first().click();
  await page.keyboard.press('l');
  await button.waitFor();
  assert.ok(await confirm.isDisabled());
  await select();
  await submit();
  assert.equal(calls[1].method, 'torrent_set_location');
  assert.equal(calls[1].params.location, folder);
  // Failed configuration reads must not turn a restricted picker into a text field.
  settings = null;
  await open();
  const retry = page.getByRole('button', { name: 'Retry' });
  await retry.waitFor();
  assert.ok(await confirm.isDisabled());
  assert.equal(await page.locator('.destination-field input').count(), 0);
  settings = { ...config, folders: [] };
  await retry.click();
  await page.getByText(/No download folders/).waitFor();
  settings = config;
  await retry.click();
  await select();
  settings = null;
  await page.clock.fastForward(15_100);
  await retry.waitFor();
  assert.ok(await confirm.isDisabled());
  settings = config;
  await retry.click();
  await button.waitFor();
  assert.equal(await button.getAttribute('title'), folder);
  assert.ok(await confirm.isEnabled());
  const files = [
    {
      buffer: Buffer.from('data'),
      mimeType: 'application/x-bittorrent',
      name: 'test.torrent',
    },
  ];
  await page.locator('input[type=file]').setInputFiles(files);
  settings = { ...config, folders: [folders[1]] };
  await confirm.click();
  await button.getByText(/Select destination/).waitFor();
  await page.getByText(/Download folders changed/).waitFor();
  assert.ok(await confirm.isDisabled());
  assert.equal(calls.length, 2);
  await select();
  await submit();
  assert.equal(calls[2].params.download_dir, destination);
  assert.equal(calls[2].params.metainfo, 'ZGF0YQ==');

  settings = config;
  const links = [
    'https://example.test/one.torrent',
    `magnet:?xt=urn:btih:${hash}`,
  ];
  await page.locator('#torrent-container').evaluate((target, urls) => {
    const dataTransfer = new globalThis.DataTransfer();
    dataTransfer.setData('text/uri-list', urls.join('\n'));
    for (const name of ['a', 'b']) {
      dataTransfer.items.add(new globalThis.File([name], `${name}.torrent`));
    }
    target.dispatchEvent(new globalThis.DragEvent('drop', { dataTransfer }));
  }, links);
  await button.waitFor();
  assert.equal(calls.length, 3);
  assert.ok(await confirm.isDisabled());
  await select();
  await submit();
  assert.equal(calls.length, 7);
  const batch = calls.slice(3);
  assert.ok(batch.every((item) => item.params.download_dir === folder));
  assert.deepEqual(
    batch
      .map((item) => item.params.filename)
      .filter(Boolean)
      .toSorted(),
    links,
  );
  assert.deepEqual(
    batch
      .map((item) => item.params.metainfo)
      .filter(Boolean)
      .toSorted(),
    ['YQ==', 'Yg=='],
  );

  settings = { ...config, restricted: false };
  await open();
  const input = page.locator('.destination-field input');
  await input.waitFor();
  assert.equal(await input.inputValue(), '/default');
  await select(1);
  assert.equal(await input.inputValue(), destination);
  await input.fill('/manual folder');
  settings = null;
  await page.clock.fastForward(15_100);
  await retry.waitFor();
  assert.ok(await confirm.isDisabled());
  settings = { ...config, restricted: false };
  await retry.click();
  await input.waitFor();
  assert.equal(await input.inputValue(), '/manual folder');
  await page.locator('input[type=url]').fill(links[0]);
  await submit();
  assert.equal(calls[7].params.download_dir, '/manual folder');
  settings = { ...config, folders: [], restricted: false };
  await open();
  await input.waitFor();
  assert.equal(await button.count(), 0);
  await page.locator('.dialog-dismiss-button').click();
  // A slow response for the previous folder must not replace the current one.
  settings = config;
  await open();
  const firstSpace = Promise.withResolvers();
  delayedSpace = firstSpace.resolve;
  await select();
  const firstRoute = await firstSpace.promise;
  await select(1);
  const space = page.locator('.destination-space');
  await space.getByText('123 MB Free').waitFor();
  await firstRoute.fulfill({
    json: { result: { path: folder, size_bytes: 0 } },
  });
  await checkLayout(page);
  assert.equal(await space.textContent(), '123 MB Free');
  await button.press('Enter');
  await page.keyboard.press('Escape');
  assert.equal(await button.getAttribute('aria-expanded'), 'false');
  await page.locator('.dialog-dismiss-button').click();

  for (const display of ['path', 'label']) {
    settings = { ...config, display };
    await open();
    await button.click();
    const first = page.locator('.destination-option').first();
    assert.equal(
      await first.locator('.destination-name').count(),
      Number(display === 'label'),
    );
    assert.equal(
      await first.locator('.destination-path').count(),
      Number(display === 'path'),
    );
    await first.click();
    await page.getByRole('button', { name: 'Show full path' }).focus();
    await page.locator('.destination-detail').waitFor();
    await page.keyboard.press('Escape');
    await button.waitFor();
    assert.ok(await page.locator('.destination-detail').isHidden());
    await page.locator('.dialog-dismiss-button').click();
  }
  // Path-only rows must remain distinct when their differing segment is hidden.
  const similar = ['one', 'two'].map((part) => ({
    path: `/archive/${'parent/'.repeat(8)}${part}/${'child/'.repeat(8)}Movies`,
  }));
  settings = { ...config, display: 'path', folders: similar };
  await open();
  await button.tap();
  await checkLayout(page);
  const paths = page.locator('.destination-option .destination-path');
  const [firstPath, secondPath] = await paths.allTextContents();
  assert.notEqual(firstPath, secondPath);
  await paths.last().tap();
  await page.getByRole('button', { name: 'Show full path' }).tap();
  await page.locator('.destination-detail').waitFor();
  assert.equal(
    await page.locator('.destination-detail').textContent(),
    similar[1].path,
  );
  await page.locator('.dialog-dismiss-button').click();

  for (const width of [700, 390, 320]) {
    await page.setViewportSize({ height: 760, width });
    for (const colorScheme of ['light', 'dark']) {
      await page.emulateMedia({ colorScheme });
      for (const size of [32, 64, 96]) {
        const path = `/media/${'library/'.repeat((size - 16) / 8)}Example12`;
        assert.equal(path.length, size);
        settings = {
          ...config,
          folders: [
            { ...folders[0], path },
            folders[1],
            { label: 'Series', path: '/Series' },
            { label: 'TV Shows', path: '/TV Shows' },
            { label: 'Animation', path: '/Animation' },
            { label: 'Downloads', path: '/Downloads' },
          ],
        };
        await open();
        await button.tap();
        const option = page.locator('.destination-option').first();
        await option.waitFor();
        assert.equal(
          await option.getAttribute('aria-label'),
          `Documentary, ${path}`,
        );
        await checkLayout(page);
        await option.tap();
        const snapshot = await button.ariaSnapshot();
        assert.ok(snapshot.includes(path));
        if (size === 96) {
          await page.locator('.destination-field > .destination-path').tap();
          await page.locator('.destination-detail').waitFor();
          await button.focus();
        }
        await checkLayout(page);
        await page.locator('.dialog-dismiss-button').click();
      }
    }
  }
  // A normal build never needs an external configuration or new RPC fields.
  const before = reads;
  webRoot = 'public_html';
  await page.goto(url);
  await open();
  await input.waitFor();
  assert.equal(await input.inputValue(), '/default');
  assert.equal(reads, before);
  assert.deepEqual(errors, []);
});

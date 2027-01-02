import assert from 'node:assert/strict';
import { Buffer } from 'node:buffer';
import { after, before, test } from 'node:test';
import { URL } from 'node:url';
import { chromium } from 'playwright';

const url = 'http://transmission.test/web/';
const path = '/media/Фильмы  ';
const folders = [{ path: '/Movies' }, { path }];
const config = { display: 'label', folders, restricted: true, version: 1 };
const hash = 'a'.repeat(40);
const magnet = `magnet:?xt=urn:btih:${hash}`;
const link = 'https://example.test/a.torrent';
const torrent = {
  comment: link,
  download_dir: '/old',
  file_stats: [],
  files: [],
  hash_string: hash,
  id: 7,
  labels: [],
  metadata_percent_complete: 1,
  name: 'Example',
  peers: [],
  status: 0,
  topic_updates: false,
  tracker_stats: [],
  trackers: [],
};
const file = (data) => ({
  buffer: Buffer.from(data),
  mimeType: 'application/x-bittorrent',
  name: 'test.torrent',
});
let browser = null;
before(async () => {
  browser = await chromium.launch();
});
after(() => browser.close());

async function fixture(t, root = '../build/web-folders', topics = false) {
  const page = await browser.newPage({ hasTouch: true });
  page.setDefaultTimeout(4000);
  const errors = [];
  page.on('pageerror', (error) => errors.push(error));
  t.after(async () => {
    await page.close();
    assert.deepEqual(errors, []);
  });
  const state = {
    calls: [],
    reads: 0,
    settings: config,
    torrent: { ...torrent },
  };
  await page.route('**/*', (route) => {
    const request = route.request();
    const { pathname } = new URL(request.url());
    if (pathname === '/web/download-folders.json') {
      ++state.reads;
      if (state.unavailable) {
        return state.unavailable(route);
      }
      return route.fulfill(
        state.settings ? { json: state.settings } : { status: 404 },
      );
    }
    if (pathname !== '/rpc') {
      return route.fulfill({
        path: `${root}/${pathname.slice(5) || 'index.html'}`,
      });
    }
    const { method, params } = request.postDataJSON();
    const reply = (result) =>
      route.fulfill({ json: { id: 'webui', jsonrpc: '2.0', result } });
    switch (method) {
      case 'session_get':
        return reply({
          download_dir: '/default',
          start_added_torrents: true,
          topic_updates: topics,
          version: '4.1.5 (004527f)',
        });
      case 'torrent_get':
        return reply({
          removed: [],
          torrents: [
            params.fields,
            params.fields.map((field) => state.torrent[field] ?? 0),
          ],
        });
      case 'free_space':
        if (state.delay && params.path === folders[0].path) {
          return state.delay.resolve(reply);
        }
        return reply({ path: params.path, size_bytes: 123_456_789 });
      case 'torrent_topic_set': {
        state.calls.push({ method, params });
        if (state.rejectTopic) {
          return route.fulfill({
            json: {
              error: {
                message:
                  state.rejectTopic === true
                    ? 'No topic found'
                    : state.rejectTopic,
              },
            },
          });
        }
        const labels = params.topic_updates ? [`topic/alpha/42/${hash}`] : [];
        state.torrent.labels = labels;
        state.torrent.topic_updates = params.topic_updates;
        return reply({
          hash_string: hash,
          labels,
          topic_updates: params.topic_updates,
        });
      }
      case 'torrent_topic_add':
      case 'torrent_add':
      case 'torrent_set_location':
        state.calls.push({ method, params });
        if (state.resolveOnce) {
          state.resolveOnce = false;
          return reply({
            retry_seconds: 1,
            status: 'resolving',
            timeout_seconds: 30,
          });
        }
        if (state.rejectLink && params.filename) {
          return route.fulfill({
            json: { error: { message: 'Link rejected' } },
          });
        }
        if (state.afterConflict) {
          state.settings = state.afterConflict;
          state.afterConflict = null;
          state.onConflict?.();
          return route.fulfill({
            headers: { 'X-Transmission-Session-Id': 'new' },
            status: 409,
          });
        }
        break;
      default:
        break;
    }
    return reply({});
  });
  const button = page.locator('.destination-trigger');
  const confirm = page.locator('.dialog-buttons button:last-child');
  const options = page.locator('.destination-option');
  const choose = async () => {
    await button.click();
    await options.last().click();
  };
  const open = () => page.locator('#toolbar-open').click();
  await page.clock.install();
  await page.goto(url);
  await page.locator('#torrent-list li').first().waitFor();
  return { button, choose, confirm, open, options, page, state };
}

async function confirmRetry({ confirm, page, state }, method) {
  state.afterConflict = config;
  const retry = page.waitForRequest(
    (request) =>
      request.headers()['x-transmission-session-id'] === 'new' &&
      request.postDataJSON().method === method,
  );
  await confirm.click();
  const request = await retry;
  await page.locator('dialog').waitFor({ state: 'detached' });
  assert.equal(state.calls.length, 2);
  assert.deepEqual(request.postDataJSON().params, state.calls[0].params);
}

test('keyboard selection submits only on confirmation and survives a session retry', async (t) => {
  const { button, confirm, page, state } = await fixture(t);
  await page.goto(`${url}?addtorrent=${hash}`);
  await button.waitFor();
  assert.ok(await confirm.isDisabled());
  await button.press('ArrowDown');
  await page.keyboard.press('o');
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('Enter');
  assert.equal(state.calls.length, 0);
  await confirmRetry({ confirm, page, state }, 'torrent_add');
  assert.equal(state.calls[0].params.download_dir, path);
  assert.equal(state.calls[0].params.filename, magnet);
});

test(
  'late free space replies cannot overwrite the current selection',
  { timeout: 6000 },
  async (t) => {
    const { button, choose, open, options, page, state } = await fixture(t);
    await open();
    state.delay = Promise.withResolvers();
    await button.click();
    await options.first().click();
    const reply = await state.delay.promise;
    await choose();
    const space = page.locator('.destination-space:not(:empty)');
    await space.waitFor();
    const current = await space.textContent();
    const late = page.waitForResponse(
      (response) =>
        response.request().postDataJSON()?.params?.path === folders[0].path,
    );
    await reply({ path: folders[0].path, size_bytes: 0 });
    const response = await late;
    await response.finished();
    assert.equal(await space.textContent(), current);
  },
);

test('failed refresh blocks submission and retry rechecks the selection', async (t) => {
  const { button, choose, confirm, open, page, state } = await fixture(t);
  await open();
  await choose();
  await page.locator('input[type=file]').setInputFiles(file('data'));
  state.settings = null;
  await page.clock.fastForward(15_100);
  const retry = page.locator('.destination-retry');
  await retry.waitFor();
  assert.ok(await confirm.isDisabled());
  state.settings = config;
  await retry.click();
  await button.waitFor();
  assert.ok(await confirm.isEnabled());
  state.settings = { ...config, folders: folders.slice(0, 1) };
  await confirm.click();
  await page.locator('.dialog-workarea:not([inert])').waitFor();
  assert.ok(await confirm.isDisabled());
  assert.equal(state.calls.length, 0);
  await choose();
  await confirm.click();
  await button.waitFor({ state: 'detached' });
  assert.equal(state.calls[0].params.download_dir, folders[0].path);
  assert.equal(
    Buffer.from(state.calls[0].params.metainfo, 'base64').toString(),
    'data',
  );
});

test('a busy daemon keeps the last valid list and the selection', async (t) => {
  const { button, choose, confirm, open, page, state } = await fixture(t);
  await open();
  await choose();
  await page.locator('input[type=url]').fill(link);
  for (const unavailable of [
    (route) => route.abort('timedout'),
    (route) => route.fulfill({ status: 504 }),
  ]) {
    state.unavailable = unavailable;
    const { reads } = state;
    await page.clock.fastForward(15_100);
    await page.waitForTimeout(100);
    assert.equal(state.reads, reads + 1);
    assert.ok(await button.isVisible());
    assert.ok(await confirm.isEnabled());
  }
  // The final check must succeed, so a busy daemon cannot hide a revoked path.
  await confirm.click();
  await page
    .locator('.destination-status', { hasText: 'not responding' })
    .waitFor();
  assert.equal(state.calls.length, 0);
  assert.ok(await confirm.isEnabled());
  state.unavailable = null;
  await confirm.click();
  await button.waitFor({ state: 'detached' });
  assert.equal(state.calls.length, 1);
  assert.equal(state.calls[0].params.download_dir, path);
});

test('a busy daemon after a session change never reuses the old list', async (t) => {
  const { choose, confirm, open, page, state } = await fixture(t);
  await open();
  await choose();
  await page.locator('input[type=url]').fill(link);
  state.afterConflict = config;
  state.onConflict = () => {
    state.unavailable = (route) => route.fulfill({ status: 504 });
  };
  await confirm.click();
  await page
    .locator('.destination-status', { hasText: 'not responding' })
    .waitFor();
  assert.equal(state.calls.length, 1);
  assert.ok(await confirm.isEnabled());
});

test('the first load retries by itself without moving focus', async (t) => {
  const { button, confirm, open, page, state } = await fixture(t);
  state.unavailable = (route) => route.abort('timedout');
  await open();
  await page.locator('.destination-retry').waitFor();
  assert.ok(await confirm.isDisabled());
  const input = page.locator('input[type=url]');
  await input.fill(link);
  state.unavailable = null;
  await page.clock.fastForward(15_100);
  await button.waitFor();
  assert.ok(await input.evaluate((element) => element.matches(':focus')));
  assert.ok(await confirm.isDisabled());
});

test('polling waits for a slow response instead of discarding it', async (t) => {
  const { button, open, page, state } = await fixture(t);
  await open();
  await button.waitFor();
  const slow = Promise.withResolvers();
  state.unavailable = (route) => slow.resolve(route);
  await page.clock.fastForward(15_100);
  const route = await slow.promise;
  const { reads } = state;
  await page.clock.fastForward(15_100);
  await page.waitForTimeout(100);
  assert.equal(state.reads, reads);
  state.unavailable = null;
  await route.fulfill({ json: { ...config, folders: folders.slice(0, 1) } });
  await button.click();
  assert.equal(await page.locator('.destination-option').count(), 1);
});

test('an unreadable batch returns focus to the file picker without submitting', async (t) => {
  const { choose, open, page, state } = await fixture(t);
  await open();
  await choose();
  const files = page.locator('input[type=file]');
  await files.setInputFiles(file(''));
  await page.locator('input[type=url]').press('Enter');
  await page.locator('.dialog-message:not(:empty)').waitFor();
  assert.ok(await files.evaluate((input) => input.matches(':focus')));
  assert.equal(state.calls.length, 0);
});

test('mixed drop uses one explicit destination for every link and readable file', async (t) => {
  const { button, choose, confirm, page, state } = await fixture(t);
  await page.locator('#torrent-container').evaluate(
    (target, urls) => {
      const dataTransfer = new globalThis.DataTransfer();
      dataTransfer.setData('text/uri-list', urls.join('\n'));
      dataTransfer.setData('text/plain', 'Movie title');
      for (const name of ['a', 'b', '']) {
        dataTransfer.items.add(new globalThis.File([name], `${name}.torrent`));
      }
      target.dispatchEvent(new globalThis.DragEvent('drop', { dataTransfer }));
    },
    [link, magnet],
  );
  await button.waitFor();
  assert.ok(await confirm.isDisabled());
  assert.equal(state.calls.length, 0);
  await choose();
  await confirm.click();
  await button.waitFor({ state: 'detached' });
  const sent = state.calls.map(({ params }) => {
    assert.equal(params.download_dir, path);
    return params.filename ?? Buffer.from(params.metainfo, 'base64').toString();
  });
  assert.deepEqual(sent.toSorted(), ['a', 'b', link, magnet].toSorted());
});

test('a removed preset needs a new choice and manual edits survive retry', async (t) => {
  const { button, choose, confirm, open, page, state } = await fixture(t);
  const manual = { ...config, folders: [], restricted: false };
  state.settings = { ...config, restricted: false };
  await open();
  await choose();
  state.settings = manual;
  await page.clock.fastForward(15_100);
  await button.waitFor({ state: 'detached' });
  assert.ok(await confirm.isDisabled());
  await page.locator('.destination-field input').fill('/manual path');
  await page.locator('input[type=url]').fill(link);
  state.settings = null;
  await page.clock.fastForward(15_100);
  const retry = page.locator('.destination-retry');
  await retry.waitFor();
  state.settings = manual;
  await retry.click();
  await confirm.click();
  await page.locator('dialog').waitFor({ state: 'detached' });
  assert.equal(state.calls[0].params.download_dir, '/manual path');
});

test('a standalone install without a folder file blocks submission', async (t) => {
  const { confirm, open, page, state } = await fixture(t);
  state.settings = null;
  await open();
  await page.locator('input[type=url]').fill(link);
  await page.locator('.destination-retry').waitFor();
  assert.ok(await confirm.isDisabled());
  assert.equal(state.calls.length, 0);
});

test('regular build submits without requesting an external configuration', async (t) => {
  const { confirm, open, page, state } = await fixture(t, 'public_html');
  await open();
  await page.locator('input[type=url]').fill(link);
  await confirmRetry({ confirm, page, state }, 'torrent_add');
  assert.equal(state.calls[0].params.download_dir, '/default');
  assert.equal(state.reads, 0);
});

for (const standard of [true, false]) {
  test(`Move preserves the destination after 409 (${standard ? 'standard' : 'folders'})`, async (t) => {
    const ui = standard ? await fixture(t, 'public_html') : await fixture(t);
    const { page, state } = ui;
    await page.locator('#torrent-list li').first().click();
    await page.keyboard.press('l');
    const destination = standard ? '/new location' : path;
    await (standard
      ? page.locator('#torrent-path').fill(destination)
      : ui.choose());
    await confirmRetry(ui, 'torrent_set_location');
    assert.equal(state.calls[0].params.location, destination);
    if (standard) {
      assert.equal(state.reads, 0);
    }
  });
}

for (const method of ['torrent_add', 'torrent_set_location']) {
  test(`${method} never retries a revoked path after a session change`, async (t) => {
    const { button, choose, confirm, open, page, state } = await fixture(t);
    if (method === 'torrent_add') {
      await open();
      await page.locator('input[type=url]').fill(link);
    } else {
      await page.locator('#torrent-list li').first().click();
      await page.keyboard.press('l');
    }
    await button.waitFor();
    assert.ok(await confirm.isDisabled());
    await choose();
    state.afterConflict = { ...config, folders: folders.slice(0, 1) };
    await confirm.click();
    await page.locator('.destination-status:not(:empty)').waitFor();
    assert.ok(await confirm.isDisabled());
    assert.equal(state.calls.length, 1);
    const [call] = state.calls;
    assert.equal(call.method, method);
    assert.equal(call.params.download_dir ?? call.params.location, path);
  });
}

test('a session retry cannot turn a manual path into a restricted selection', async (t) => {
  const { confirm, open, page, state, choose, button } = await fixture(t);
  state.settings = { ...config, restricted: false };
  await open();
  await page.locator('.destination-field input').fill(folders[0].path);
  await page.locator('input[type=url]').fill(link);
  state.afterConflict = config;
  await confirm.click();
  await page.locator('.destination-field input').waitFor({ state: 'detached' });
  await button.waitFor();
  assert.ok(await confirm.isDisabled());
  assert.equal(state.calls.length, 1);
  await choose();
  await confirm.click();
  await button.waitFor({ state: 'detached' });
  assert.equal(state.calls[1].params.download_dir, path);
});

test('retry after a configuration error only resends the rejected part of a batch', async (t) => {
  const { button, choose, confirm, open, page, state } = await fixture(t);
  await open();
  await choose();
  await page
    .locator('input[type=file]')
    .setInputFiles([file('data'), { ...file(''), name: 'empty.torrent' }]);
  await page.locator('input[type=url]').fill(link);
  state.afterConflict = { version: 2 };
  await confirm.click();
  const retry = page.locator('.destination-retry');
  await retry.waitFor();
  assert.ok(await confirm.isDisabled());
  assert.equal(state.calls.length, 2);
  assert.match(
    await page.locator('.dialog-message').textContent(),
    /empty\.torrent/,
  );
  state.settings = config;
  await retry.click();
  await confirm.click();
  await button.waitFor({ state: 'detached' });
  assert.equal(state.calls.length, 3);
  assert.deepEqual(state.calls[2], state.calls[0]);
});

test('a rejected link does not cancel the session retry for a file', async (t) => {
  const { choose, confirm, open, page, state } = await fixture(t);
  await open();
  await choose();
  await page.locator('input[type=file]').setInputFiles(file('data'));
  await page.locator('input[type=url]').fill(link);
  state.rejectLink = true;
  state.afterConflict = config;
  await confirm.click();
  await page.locator('dialog.confirm-dialog').waitFor();
  assert.equal(state.calls.length, 3);
  assert.deepEqual(
    state.calls[2],
    state.calls.find(({ params }) => params.metainfo),
  );
});

test('after Shift+Tab the arrows return to the options in both directions', async (t) => {
  const { button, open, options, page, state } = await fixture(t);
  state.settings = { ...config, restricted: false };
  await open();
  await button.press('ArrowDown');
  for (const key of ['ArrowDown', 'ArrowUp']) {
    await page.keyboard.press('Shift+Tab');
    await page.keyboard.press(key);
    const option = key === 'ArrowDown' ? options.first() : options.last();
    assert.ok(await option.evaluate((n) => n.matches(':focus')));
  }
});

test('a cancelled click never previews a different folder from the keyboard choice', async (t) => {
  const { button, open, options, page } = await fixture(t);
  await open();
  await button.press('ArrowDown');
  const box = await options.last().boundingBox();
  await page.mouse.move(box.x + 10, box.y + 10);
  await page.mouse.down();
  await page.mouse.move(2, 2);
  await page.mouse.up();
  const preview = page.locator('.destination-preview');
  const focused = await page
    .locator('.destination-option:focus')
    .getAttribute('value');
  if (await preview.isVisible()) {
    assert.equal(await preview.textContent(), focused);
  }
  await page.keyboard.press('Enter');
  assert.equal(await button.getAttribute('title'), focused);
});

test('long paths stay distinct and selection does not resize the dialog', async (t) => {
  const { button, open, options, page, state } = await fixture(t);
  const similar = ['A', 'B'].map((part) => ({
    label: `Movies\n${'abc'.repeat(16)}${part}${'xyz'.repeat(10)}`,
    path: `/archive/${'parent/'.repeat(7)}${part}/${'child/'.repeat(7)}Movies`,
  }));
  for (const [width, display, colorScheme] of [
    [320, 'label', 'dark'],
    [390, 'path', 'light'],
    [700, 'label_and_path', 'dark'],
  ]) {
    state.settings = { ...config, display, folders: similar };
    await page.setViewportSize({ height: 760, width });
    await page.emulateMedia({ colorScheme });
    await open();
    await button.waitFor();
    const dialog = page.locator('dialog');
    const initial = await dialog.boundingBox();
    await button.tap();
    // Wait for layout. The distinguishing character would otherwise be clipped.
    await page.waitForFunction(() => {
      const [a, b] = globalThis.document.querySelectorAll(
        '.destination-option',
      );
      return a.textContent.slice(0, 8) !== b.textContent.slice(0, 8);
    });
    await options.last().tap();
    await page.locator('.destination-space:not(:empty)').waitFor();
    const selected = await dialog.boundingBox();
    assert.equal(selected.height, initial.height);
    assert.ok(selected.x >= 0 && selected.x + selected.width <= width);
    await page.locator('.dialog-dismiss-button').click();
  }
});

test('topic subscription is opt-in and survives folder retry', async (t) => {
  const { page, open, choose, confirm, state } = await fixture(
    t,
    '../build/web-folders',
    true,
  );
  await open();
  const checkbox = page.getByLabel('Download updates automatically');
  assert.equal(await checkbox.isChecked(), false);
  await checkbox.check();
  await page.locator('input[type=url]').fill(link);
  await choose();
  state.afterConflict = config;
  await confirm.click();
  await checkbox.waitFor({ state: 'detached' });
  assert.equal(state.calls.length, 2);
  assert.deepEqual(state.calls[0], state.calls[1]);
  assert.equal(state.calls[0].method, 'torrent_topic_add');
  assert.equal(state.calls[0].params.filename, link);
});

test('inspector toggles one saved torrent and restores its state on failure', async (t) => {
  const { page, state } = await fixture(t, '../build/web-folders', true);
  await page.locator('#torrent-list li').first().click();
  await page.locator('#toolbar-inspector').click();
  const checkbox = page.getByLabel('Download updates automatically');
  await checkbox.check();
  await page
    .locator('.inspector-info-page')
    .getByText(/alpha\/42 · Awaiting monitor check/)
    .waitFor();
  assert.equal(await checkbox.isChecked(), true);
  await checkbox.uncheck();
  await page
    .locator('.inspector-info-page')
    .getByText(/alpha\/42 · Awaiting monitor check/)
    .waitFor({ state: 'hidden' });
  assert.equal(await checkbox.isChecked(), false);
  state.rejectTopic = true;
  await checkbox.click();
  await page.getByText('⚠️ No topic found', { exact: true }).waitFor();
  assert.equal(await checkbox.isChecked(), false);
  assert.deepEqual(
    state.calls,
    [true, false, true].map((enabled) => ({
      method: 'torrent_topic_set',
      params: { hash_string: hash, topic_updates: enabled },
    })),
  );
});

test('inspector offers an explicit URL only after a failed automatic lookup', async (t) => {
  const { page, state } = await fixture(t, '../build/web-folders', true);
  await page.locator('#torrent-list li').first().click();
  await page.locator('#toolbar-inspector').click();
  const checkbox = page.getByLabel('Download updates automatically');
  const input = page.getByRole('textbox', { name: 'Topic URL' });
  assert.equal(await input.isVisible(), false);
  state.rejectTopic = 'No unique configured topic found';
  await checkbox.click();
  await page
    .getByText('⚠️ No matching topic found.', { exact: false })
    .waitFor();
  const topic = 'https://forum.example/topics?id=42';
  await input.fill(topic);
  state.rejectTopic = false;
  await page.getByRole('button', { name: 'Link and subscribe' }).click();
  await input.waitFor({ state: 'hidden' });
  assert.equal(await checkbox.isChecked(), true);
  assert.deepEqual(state.calls.at(-1).params, {
    hash_string: hash,
    topic_updates: true,
    topic_url: topic,
  });
});

test('inspector hides topic subscriptions on older daemons', async (t) => {
  const { page } = await fixture(t);
  await page.locator('#torrent-list li').first().click();
  await page.locator('#toolbar-inspector').click();
  await page.locator('.inspector-info-page').waitFor();
  assert.equal(
    await page.getByLabel('Download updates automatically').isVisible(),
    false,
  );
});

for (const cancel of [true, false]) {
  test(`topic URL wait ${cancel ? 'cancels without adding' : 'retries with the original options'}`, async (t) => {
    const { page, open, confirm, state } = await fixture(
      t,
      'public_html',
      true,
    );
    await open();
    await page.getByLabel('Download updates automatically').check();
    await page.locator('input[type=url]').fill(link);
    state.resolveOnce = true;
    await confirm.click();
    await page.getByText('Waiting for topic metadata…').waitFor();
    if (cancel) {
      await page.getByRole('button', { exact: true, name: 'Cancel' }).click();
    }
    await page.clock.fastForward(1500);
    await page
      .getByText('Waiting for topic metadata…')
      .waitFor({ state: 'detached' });
    assert.equal(state.calls.length, cancel ? 1 : 2);
    if (!cancel) {
      assert.deepEqual(state.calls[0], state.calls[1]);
    }
  });
}

test('worker status replaces the pending key in rows and inspector', async (t) => {
  const { page, state } = await fixture(t, '../build/web-folders', true);
  Object.assign(state.torrent, {
    labels: ['family', 'topic/alpha/42/pending'],
    topic_status: 'confirmed',
    topic_updates: true,
  });
  await page.reload();
  const row = page.locator('#torrent-list li').first();
  await row.getByText('alpha/42 · Subscription confirmed').waitFor();
  await row.getByText('family').waitFor();
  await row.click();
  await page.locator('#toolbar-inspector').click();
  const info = page.locator('.inspector-info-page');
  await info.getByText(/Subscription confirmed/).waitFor();
  assert.equal(await page.getByText(/topic\/alpha\/42\/pending/).count(), 0);
  state.torrent.topic_status = 'waiting';
  await page.clock.fastForward(35_000);
  await info.getByText(/Awaiting confirmation/).waitFor();
  await row.getByText(/Awaiting confirmation/).waitFor();
});

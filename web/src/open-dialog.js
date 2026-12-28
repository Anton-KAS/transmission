/* @license This file Copyright © Mnemosyne LLC.
   It may be used under GPLv2 (SPDX: GPL-2.0-only), GPLv3 (SPDX: GPL-3.0-only),
   or any future license endorsed by Mnemosyne LLC.
   License text can be found in the licenses/ folder. */

import { AlertDialog } from './alert-dialog.js';
import { DestinationPicker } from './destination-picker.js';
import { useDownloadFolders } from './download-folders.js';
import { getErrorMessage } from './remote.js';
import { createDialogContainer, makeUUID } from './utils.js';

// iPadOS can report a desktop Mac user agent, so also check for touch support.
const ua = navigator.userAgent;
const is_apple_touch =
  /iPad|iPhone|iPod/.test(ua) ||
  (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1);
// https://github.com/transmission/transmission/pull/6320#issuecomment-1896968904
// https://caniuse.com/input-file-accept
const can_use_input_accept = !is_apple_touch;

function readTorrent(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.addEventListener('error', () =>
      reject(new Error(`Cannot read ${file.name}`)),
    );
    reader.addEventListener('load', () => {
      const [, metainfo] = reader.result.split(',');
      if (!metainfo) {
        reject(new Error(`Empty torrent file: ${file.name}`));
        return;
      }
      resolve({ file, name: file.name, params: { metainfo } });
    });
    reader.readAsDataURL(file);
  });
}

export class OpenDialog extends EventTarget {
  constructor(controller, remote, url = '', files = null) {
    super();

    this.controller = controller;
    this.remote = remote;

    this.elements = this._create(url);
    this.elements.dismiss.addEventListener('click', () => this._onDismiss());
    this.elements.confirm.addEventListener('click', () => this._onConfirm());
    document.body.append(this.elements.root);
    if (files) {
      this.elements.file_input.files = files;
    }

    this.elements.url_input.focus();
  }

  close() {
    if (!this.closed) {
      this.picker.close();

      this.elements.root.remove();
      this.dispatchEvent(new Event('close'));

      for (const key of Object.keys(this)) {
        delete this[key];
      }
      this.closed = true;
    }
  }

  _onDismiss() {
    this.close();
  }

  async _onConfirm() {
    const { controller, elements, remote, picker } = this;
    const {
      file_input,
      start_input,
      url_input,
      updates_input,
      message: alert,
    } = elements;
    const subscribe = updates_input?.checked;
    const paused = !start_input.checked;
    const files = [...file_input.files];
    alert.textContent = '';
    const urls = url_input.value
      .split('\n')
      .map((url) => url.trim())
      .filter(Boolean);
    const showError = (heading, message) =>
      controller.setCurrentPopup(new AlertDialog({ heading, message }));
    const failures = [];
    const prepare = async () => {
      const items = [];
      const results = await Promise.allSettled(
        files.map((file) => readTorrent(file)),
      );
      for (const result of results) {
        if (result.status === 'fulfilled') {
          items.push(result.value);
        } else {
          failures.push(result.reason.message);
        }
      }
      for (const url of urls) {
        items.push({ name: url, params: { filename: url } });
      }
      if (subscribe && (items.length !== 1 || failures.length > 0)) {
        throw new Error(
          'Choose one topic URL or torrent file per subscription.',
        );
      }
      if (items.length === 0 && failures.length > 0) {
        throw new Error(failures.join('\n'));
      }
      return items;
    };
    const send = async ({ name, params }, destination) => {
      let deadline = null;
      while (!this.closed) {
        let pending = null;
        const reply = await remote.addTorrent(
          {
            ...params,
            download_dir: destination,
            paused,
            subscribe,
          },
          (response) => {
            if (subscribe && response?.result?.status === 'resolving') {
              pending = response.result;
              return;
            }
            const message = getErrorMessage(response);
            if (message !== null) {
              const heading = `Error adding "${name}"`;
              if (useDownloadFolders) {
                // Replacing the picker now would cancel other items awaiting a retry.
                failures.push(`${heading}: ${message}`);
              } else {
                showError(heading, message);
              }
            }
          },
        );
        if (!pending || this.closed) {
          return reply;
        }
        deadline ??= Date.now() + pending.timeout_seconds * 1000;
        if (Date.now() >= deadline) {
          throw new Error(
            'Topic metadata is still unavailable. Try again later.',
          );
        }
        alert.textContent = 'Waiting for topic metadata…';
        await new Promise((resolve) => {
          setTimeout(resolve, pending.retry_seconds * 1000);
        });
        if (useDownloadFolders && !this.closed) {
          await picker.refresh();
          if (picker.value !== destination) {
            throw new Error(
              'Download folder changed. Confirm the destination again.',
            );
          }
        }
      }
      return null;
    };
    const restorePending = (pending) => {
      const transfer = new DataTransfer();
      const links = [];
      for (const { file, name } of pending) {
        if (file) {
          transfer.items.add(file);
        } else {
          links.push(name);
        }
      }
      file_input.files = transfer.files;
      url_input.value = links.join('\n');
    };
    try {
      if (await picker.submit(prepare, send, restorePending, subscribe)) {
        this.close();
        if (failures.length > 0) {
          showError('Could not add some torrents', failures.join('\n'));
        }
      } else if (!this.closed) {
        alert.textContent = failures.join('\n');
      }
    } catch (error) {
      if (!this.closed) {
        alert.textContent = error.message;
        file_input.focus();
      }
    }
  }

  _create(url) {
    const elements = createDialogContainer();
    const { confirm, root, heading, workarea } = elements;

    root.classList.add('open-torrent');
    elements.message.setAttribute('role', 'alert');
    heading.textContent = 'Add Torrents';
    confirm.textContent = 'Add';

    let input_id = makeUUID();
    let label = document.createElement('label');
    label.setAttribute('for', input_id);
    label.textContent = 'Please select torrent files to add:';
    workarea.append(label);

    let input = document.createElement('input');
    input.type = 'file';
    input.name = 'torrent-files[]';
    input.id = input_id;
    input.multiple = true;
    if (can_use_input_accept) {
      input.accept = '.torrent,application/x-bittorrent';
    }
    workarea.append(input);
    elements.file_input = input;

    input_id = makeUUID();
    label = document.createElement('label');
    label.setAttribute('for', input_id);
    label.textContent = 'Or enter a URL:';
    workarea.append(label);

    if (url.includes('\n')) {
      label.textContent = 'URLs (one per line):';
      input = document.createElement('textarea');
      input.addEventListener('keyup', (event) => event.stopPropagation());
    } else {
      input = document.createElement('input');
      input.type = 'url';
    }
    input.id = input_id;
    input.value = url;
    workarea.append(input);
    elements.url_input = input;

    this.picker = new DestinationPicker(
      elements,
      this.remote,
      this.controller.session_properties.download_dir,
      'add-dialog-folder-input',
      'Destination folder:',
    );

    const checkarea = document.createElement('div');
    workarea.append(checkarea);

    const check = document.createElement('input');
    check.type = 'checkbox';
    check.id = 'auto-start-check';
    check.checked = this.controller.shouldAddedTorrentsStart();
    checkarea.append(check);
    elements.start_input = check;

    label = document.createElement('label');
    label.id = 'auto-start-label';
    label.setAttribute('for', check.id);
    label.textContent = 'Start when added';
    checkarea.append(label);

    if (this.controller.session_properties.topic_updates === true) {
      const row = document.createElement('div');
      const updates = document.createElement('input');
      updates.type = 'checkbox';
      updates.id = makeUUID();
      const description = document.createElement('label');
      description.htmlFor = updates.id;
      description.textContent = 'Download updates automatically';
      row.title =
        'Choose one configured topic URL or matching torrent file. Remove its topic label to unsubscribe.';
      row.append(updates, description);
      workarea.append(row);
      elements.updates_input = updates;
    }

    return elements;
  }
}

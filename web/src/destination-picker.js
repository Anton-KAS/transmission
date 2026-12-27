/* @license This file may be used under GPLv2 (SPDX: GPL-2.0-only), GPLv3 (SPDX: GPL-3.0-only),
   or any future license endorsed by Mnemosyne LLC.
   License text can be found in the licenses/ folder. */

import {
  loadFolders,
  shortenPath,
  useDownloadFolders,
} from './download-folders.js';
import { Formatter } from './formatter.js';
import { deepEqual, makeUUID } from './utils.js';

function element(tag, className, text = '') {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = text;
  return node;
}

function fitPaths(entries) {
  for (const { target, contentRect } of entries) {
    if (!contentRect.width) {
      continue;
    }
    if (target.classList.contains('destination-name')) {
      target.textContent = target.title;
      if (target.scrollWidth > target.clientWidth) {
        target.textContent = `#${target.dataset.index} ${target.title}`;
      }
      continue;
    }
    // Try the selected path beside the label before using a second line.
    let node = target;
    if (target.classList.contains('destination-trigger')) {
      const field = target.parentElement;
      const path =
        field.querySelector(':scope > .destination-path') ??
        target.querySelector('.destination-path');
      path.textContent = path.title;
      target.append(path);
      if (path.scrollWidth <= path.clientWidth) {
        path.removeAttribute('tabindex');
        continue;
      }
      path.tabIndex = 0;
      field.querySelector('.destination-detail').before(path);
      node = path;
    }
    // Two paths can differ only in the portion hidden by the ellipsis.
    const format = (text) => {
      return node.dataset.index && text !== node.title
        ? `#${node.dataset.index} ${text}`
        : text;
    };
    const compact = shortenPath(node.title, (text) => {
      node.textContent = format(text);
      return node.scrollWidth <= node.clientWidth;
    });
    node.textContent = format(compact);
  }
}

export class DestinationPicker {
  observer = new ResizeObserver(fitPaths);
  panel = element('div', 'destination-picker');
  field = element('div', 'destination-field');
  space = element('span', 'destination-space');
  status = element('div', 'destination-status');
  input = document.createElement('input');
  trigger = document.createElement('button');
  list = element('div', 'destination-list');
  config = null;
  failed = false;
  request = 0;
  spaceRequest = 0;
  selected = '';
  busy = false;

  constructor({ workarea, confirm }, remote, initial, id, labelText) {
    this.remote = remote;
    this.workarea = workarea;
    this.labelText = labelText;
    this.confirm = confirm;
    const label = element('label', 'destination-label', `${labelText} `);
    label.htmlFor = id;
    this.id = id;
    this.input.type = 'text';
    this.input.value = initial;
    this.input.addEventListener('input', () => {
      this.list
        .querySelector('[aria-selected="true"]')
        ?.setAttribute('aria-selected', 'false');
      this.selected = '';
      this.status.replaceChildren();
      this.space.textContent = '';
      this.update();
    });
    this.input.addEventListener('change', () => this.freeSpace());
    label.append(this.space);
    this.status.setAttribute('role', 'status');
    this.panel.append(this.field, this.status);
    workarea.append(label, this.panel);

    // Selecting an option or retrying must not submit the parent dialog.
    this.panel.addEventListener('keyup', (event) => {
      if (event.target !== this.input) {
        event.stopPropagation();
      }
    });
    this.list.id = makeUUID();
    this.list.setAttribute('role', 'listbox');
    this.list.setAttribute('aria-label', labelText);
    this.list.hidden = true;
    this.list.addEventListener('mousedown', (event) => event.preventDefault());
    this.trigger.addEventListener('mousedown', (event) =>
      event.preventDefault(),
    );
    this.trigger.className = 'destination-trigger';
    this.trigger.setAttribute('aria-haspopup', 'listbox');
    this.trigger.setAttribute('aria-expanded', 'false');
    this.trigger.setAttribute('aria-controls', this.list.id);
    this.trigger.addEventListener('click', () => {
      this.toggle(this.list.hidden);
      if (this.list.hidden) {
        this.trigger.focus();
      }
    });
    this.panel.addEventListener('keydown', (event) => this.keyDown(event));
    this.panel.addEventListener('focusout', (event) => {
      if (
        !this.list.contains(event.relatedTarget) &&
        event.relatedTarget !== this.trigger
      ) {
        this.toggle(false);
      }
    });

    if (useDownloadFolders) {
      this.confirm.disabled = true;
      this.status.textContent = 'Loading download folders…';
      this.refresh();
      this.interval = setInterval(() => {
        if (!this.busy && !this.failed && this.config && !document.hidden) {
          this.refresh();
        }
      }, 15_000);
    } else {
      this.render({ folders: new Map(), restricted: false });
    }
  }

  close() {
    this.closed = true;
    clearInterval(this.interval);
    this.observer.disconnect();
  }

  focus() {
    if (this.failed) {
      this.status.querySelector('button').focus();
      return;
    }
    if (!this.config) {
      this.focusWhenReady = true;
      return;
    }
    (this.config.restricted ? this.trigger : this.input).focus();
  }

  get value() {
    if (this.failed || !this.config) {
      return null;
    }
    if (this.config.folders.has(this.selected)) {
      return this.selected;
    }
    return this.config.restricted ? null : this.input.value.trim() || null;
  }

  update() {
    this.confirm.disabled = this.busy || this.value === null;
  }

  async refresh() {
    const request = ++this.request;
    try {
      const config = await loadFolders();
      if (this.closed || request !== this.request) {
        return;
      }
      if (
        this.failed ||
        !deepEqual(config, this.config) ||
        !deepEqual([...config.folders.keys()], [...this.config.folders.keys()])
      ) {
        const restoreFocus =
          this.failed || this.panel.contains(document.activeElement);
        this.failed = false;
        this.render(config);
        if (restoreFocus) {
          this.focus();
        }
      }
    } catch (error) {
      if (this.closed || request !== this.request) {
        return;
      }
      // Keep the draft across a failed poll, but never submit stale settings.
      const restoreFocus =
        this.panel.contains(document.activeElement) ||
        this.failed ||
        this.focusWhenReady;
      this.failed = true;
      this.toggle(false);
      this.observer.disconnect();
      this.field.replaceChildren();
      this.space.textContent = '';
      const retry = element('button', 'destination-retry', 'Retry');
      retry.addEventListener('click', () => {
        retry.disabled = true;
        this.refresh();
      });
      const reason =
        error instanceof SyntaxError ? 'Invalid JSON.' : error.message;
      this.status.replaceChildren(
        `Cannot load download folders. ${reason} `,
        retry,
      );
      this.update();
      if (restoreFocus) {
        retry.focus();
      }
    }
  }

  // Read files before the final configuration check. Dispatch the batch in
  // one turn so that every request uses the same explicitly chosen path.
  async submit(prepare, send) {
    if (this.busy || this.value === null) {
      return false;
    }
    const path = this.value;
    this.busy = true;
    this.update();
    const { workarea } = this;
    workarea.inert = true;
    try {
      const batch = await prepare();
      if (this.closed) {
        return false;
      }
      if (useDownloadFolders) {
        await this.refresh();
      }
      if (this.closed || this.failed || !this.config) {
        return false;
      }
      for (const item of batch) {
        if (this.closed || this.value !== path) {
          return false;
        }
        send(item, path);
      }
      return true;
    } finally {
      this.busy = false;
      workarea.inert = false;
      if (!this.closed && this.value !== path) {
        this.focus();
      }
      this.update();
    }
  }

  render(config) {
    this.observer.disconnect();
    this.toggle(false);
    this.status.replaceChildren();
    this.field.replaceChildren();
    this.list.replaceChildren();
    if (
      this.config?.restricted !== config.restricted ||
      !config.folders.has(this.selected)
    ) {
      if (this.selected) {
        this.status.textContent =
          'Download folders changed. Choose a destination again.';
        this.input.value = '';
      }
      this.selected = '';
    }
    this.config = config;
    this.field.classList.toggle(
      'with-path',
      config.restricted && config.display === 'label_and_path',
    );
    this.input.id = config.restricted ? '' : this.id;
    this.trigger.id = config.restricted ? this.id : '';
    if (!config.restricted) {
      this.field.append(this.input);
    }
    if (config.folders.size > 0) {
      const preview = element('span', 'destination-preview');
      preview.setAttribute('aria-hidden', 'true');
      this.field.append(this.trigger, this.list, preview);
      for (const folder of config.folders.values()) {
        const option = element('button', 'destination-option');
        option.setAttribute('role', 'option');
        option.tabIndex = -1;
        option.setAttribute('aria-label', `${folder.label}, ${folder.path}`);
        option.title = folder.path;
        const previewPath = () => {
          preview.textContent = folder.path;
        };
        option.addEventListener('focus', previewPath);
        option.addEventListener('pointerdown', previewPath);
        this.fill(option, folder, this.list.childElementCount + 1);
        option.addEventListener('click', () => {
          this.selected = folder.path;
          this.input.value = folder.path;
          this.render(config);
          this.trigger.focus();
        });
        option.setAttribute(
          'aria-selected',
          String(this.selected === folder.path),
        );
        this.list.append(option);
      }
      this.showSelection();
    }
    this.update();
    this.freeSpace();
    if (this.focusWhenReady) {
      this.focusWhenReady = false;
      this.focus();
    }
  }

  fill(row, folder, index) {
    const { display } = this.config;
    if (folder.icon) {
      const icon = element('span', 'destination-icon', folder.icon);
      icon.setAttribute('aria-hidden', 'true');
      row.append(icon);
    }
    if (display !== 'path') {
      const name = element('span', 'destination-name', folder.label);
      name.title = folder.label;
      name.dataset.index = String(index);
      row.append(name);
      if (!folder.label.startsWith(`#${index} `)) {
        this.observer.observe(name);
      }
    }
    if (display !== 'label') {
      const path = element('span', 'destination-path', folder.path);
      path.title = folder.path;
      if (display === 'path') {
        path.dataset.index = String(index);
      }
      row.append(path);
      this.observer.observe(path);
    }
  }

  showSelection() {
    this.trigger.replaceChildren();
    this.trigger.removeAttribute('title');
    if (!this.config.restricted) {
      this.trigger.setAttribute('aria-label', 'Choose a download folder');
      return;
    }
    const folder = this.config.folders.get(this.selected);
    if (!folder) {
      this.trigger.textContent = 'Select destination…';
      this.trigger.setAttribute(
        'aria-label',
        `${this.labelText} Select destination…`,
      );
      return;
    }
    this.trigger.setAttribute(
      'aria-label',
      `${this.labelText} ${folder.label}, ${folder.path}`,
    );
    this.trigger.title = folder.path;
    this.fill(
      this.trigger,
      folder,
      [...this.config.folders.keys()].indexOf(folder.path) + 1,
    );
    const path = this.trigger.querySelector('.destination-path');
    if (path && this.config.display === 'label_and_path') {
      this.observer.unobserve(path);
      this.observer.observe(this.trigger);
      path.setAttribute('role', 'note');
      path.setAttribute('aria-label', folder.path);
      const detail = element('span', 'destination-detail', folder.path);
      detail.setAttribute('aria-hidden', 'true');
      this.field.append(path, detail);
    } else {
      const info = element('button', 'destination-info', 'ⓘ');
      info.setAttribute('aria-label', 'Show full path');
      info.title = folder.path;
      info.addEventListener('click', () => info.focus());
      const detail = element('span', 'destination-detail', folder.path);
      detail.id = makeUUID();
      info.setAttribute('aria-describedby', detail.id);
      this.field.append(info, detail);
    }
  }

  toggle(open) {
    this.list.hidden = !open;
    this.trigger.setAttribute('aria-expanded', String(open));
    if (open) {
      const rect = this.field.getBoundingClientRect();
      const below = globalThis.innerHeight - rect.bottom;
      const above =
        below < Math.min(this.list.scrollHeight, 300) && rect.top > below;
      this.list.classList.toggle('above', above);
      this.list.style.maxHeight = `${Math.max(100, (above ? rect.top : below) - 16)}px`;
      const active =
        this.list.querySelector('[aria-selected="true"]') ??
        this.list.firstElementChild;
      active.focus();
      active.scrollIntoView({ block: 'nearest' });
    }
  }

  keyDown(event) {
    const { key, target } = event;
    if (target === this.input) {
      return;
    }
    // Keep application shortcuts out of the picker. Escape still closes the
    // dialog when neither the list nor a path preview is open.
    if (key !== 'Escape') {
      event.stopPropagation();
    }
    if (this.failed || !this.config) {
      return;
    }
    if (
      key === 'Escape' &&
      target.matches('.destination-info, .destination-path')
    ) {
      this.trigger.focus();
    } else if (key === 'Escape' && !this.list.hidden) {
      this.toggle(false);
      this.trigger.focus();
    } else if (
      ['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(key) &&
      this.list.childElementCount
    ) {
      if (this.list.hidden) {
        this.toggle(true);
      } else {
        const options = [...this.list.children];
        const positions = {
          ArrowDown: options.indexOf(target) + 1,
          ArrowUp: options.indexOf(target) - 1,
          End: options.length - 1,
          Home: 0,
        };
        options[(positions[key] + options.length) % options.length].focus();
      }
    } else {
      return;
    }
    event.preventDefault();
    event.stopPropagation();
  }

  freeSpace() {
    const request = ++this.spaceRequest;
    const path = this.value;
    this.space.textContent = '';
    if (!path) {
      return;
    }
    this.remote.getFreeSpace(path, (dir, bytes) => {
      if (
        !this.closed &&
        request === this.spaceRequest &&
        path === this.value &&
        dir === path &&
        bytes >= 0
      ) {
        this.space.textContent = `${Formatter.size(bytes)} Free`;
      }
    });
  }
}

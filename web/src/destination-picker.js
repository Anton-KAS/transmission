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
    node.textContent = shortenPath(node.title, (text) => {
      node.textContent = text;
      return node.scrollWidth <= node.clientWidth;
    });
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
  request = 0;
  spaceRequest = 0;
  selected = '';
  busy = false;

  constructor({ workarea, confirm }, remote, initial, id, labelText) {
    this.remote = remote;
    this.initial = initial;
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
      this.space.textContent = '';
      this.update();
    });
    this.input.addEventListener('change', () => this.freeSpace());
    label.append(this.space);
    this.status.role = 'alert';
    this.panel.append(this.field, this.status);
    workarea.append(label, this.panel);

    // Selecting an option or retrying must not submit the parent dialog.
    this.panel.addEventListener('keyup', (event) => {
      if (event.target !== this.input) {
        event.stopPropagation();
      }
    });
    this.list.id = makeUUID();
    this.list.role = 'listbox';
    this.list.ariaLabel = labelText;
    this.list.hidden = true;
    this.list.addEventListener('mousedown', (event) => event.preventDefault());
    this.trigger.addEventListener('mousedown', (event) =>
      event.preventDefault(),
    );
    this.trigger.className = 'destination-trigger';
    this.trigger.ariaHasPopup = 'listbox';
    this.trigger.ariaExpanded = 'false';
    this.trigger.setAttribute('aria-controls', this.list.id);
    this.trigger.addEventListener('click', () => this.toggle(this.list.hidden));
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
        if (!this.busy && this.config && !document.hidden) {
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
    if (!this.config) {
      this.focusWhenReady = true;
      return;
    }
    (this.config.restricted ? this.trigger : this.input).focus();
  }

  get value() {
    if (!this.config) {
      return null;
    }
    if (this.config.folders.has(this.selected)) {
      return this.selected;
    }
    return this.config.restricted ? null : this.input.value.trim();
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
        !deepEqual(config, this.config) ||
        !deepEqual([...config.folders.keys()], [...this.config.folders.keys()])
      ) {
        this.render(config);
      }
    } catch (error) {
      if (this.closed || request !== this.request) {
        return;
      }
      this.input.value = this.initial;
      this.config = null;
      this.selected = '';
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
    const workarea = this.panel.closest('.dialog-workarea');
    workarea.inert = true;
    try {
      const batch = await prepare();
      if (this.closed) {
        return false;
      }
      if (useDownloadFolders) {
        await this.refresh();
      }
      if (this.closed || !this.config) {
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
        this.input.value = this.initial;
      }
      this.selected = '';
    }
    this.config = config;
    this.input.id = config.restricted ? '' : this.id;
    this.trigger.id = config.restricted ? this.id : '';
    if (!config.restricted) {
      this.field.append(this.input);
    }
    if (config.folders.size > 0) {
      this.field.append(this.trigger, this.list);
      for (const folder of config.folders.values()) {
        const option = element('button', 'destination-option');
        option.role = 'option';
        option.tabIndex = -1;
        option.ariaLabel = `${folder.label}, ${folder.path}`;
        option.title = folder.path;
        this.fill(option, folder);
        option.addEventListener('click', () => {
          this.selected = folder.path;
          this.input.value = folder.path;
          this.render(config);
          this.trigger.focus();
        });
        option.ariaSelected = String(this.selected === folder.path);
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

  fill(row, folder) {
    const { display } = this.config;
    if (folder.icon) {
      const icon = element('span', 'destination-icon', folder.icon);
      icon.ariaHidden = 'true';
      row.append(icon);
    }
    if (display !== 'path') {
      row.append(element('span', 'destination-name', folder.label));
    }
    if (display !== 'label') {
      const path = element('span', 'destination-path', folder.path);
      path.title = folder.path;
      row.append(path);
      this.observer.observe(path);
    }
  }

  showSelection() {
    this.trigger.replaceChildren();
    this.trigger.removeAttribute('title');
    if (!this.config.restricted) {
      this.trigger.ariaLabel = 'Choose a download folder';
      return;
    }
    const folder = this.config.folders.get(this.selected);
    if (!folder) {
      this.trigger.textContent = 'Select destination…';
      this.trigger.removeAttribute('aria-label');
      return;
    }
    this.trigger.ariaLabel = `${folder.label}, ${folder.path}`;
    this.trigger.title = folder.path;
    this.fill(this.trigger, folder);
    const path = this.trigger.querySelector('.destination-path');
    if (path && this.config.display === 'label_and_path') {
      this.observer.unobserve(path);
      this.observer.observe(this.trigger);
      path.role = 'note';
      path.ariaLabel = folder.path;
      const detail = element('span', 'destination-detail', folder.path);
      detail.ariaHidden = 'true';
      this.field.append(path, detail);
    }
  }

  toggle(open) {
    this.list.hidden = !open;
    this.trigger.ariaExpanded = String(open);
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
    if (target === this.input || !this.config) {
      return;
    }
    if (key === 'Escape' && !this.list.hidden) {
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

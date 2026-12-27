/* @license This file may be used under GPLv2 (SPDX: GPL-2.0-only), GPLv3 (SPDX: GPL-3.0-only),
   or any future license endorsed by Mnemosyne LLC.
   License text can be found in the licenses/ folder. */

import {
  loadFolders,
  shortenPath,
  useDownloadFolders,
} from './download-folders.js';
import { Formatter } from './formatter.js';
import { deepEqual, icon, makeUUID, setEnabled } from './utils.js';

function element(tag, className, textContent = '') {
  return Object.assign(document.createElement(tag), { className, textContent });
}

function fitPaths(entries) {
  for (const { target: row, contentRect } of entries) {
    if (!contentRect.width) {
      continue;
    }
    const name = row.querySelector('.destination-name');
    const prefix = `#${row.dataset.index} `;
    if (name) {
      name.textContent = name.title;
      if (
        name.scrollWidth > name.clientWidth &&
        !name.title.startsWith(prefix)
      ) {
        name.prepend(prefix);
      }
    }
    const field = row.parentElement;
    const selected = row.classList.contains('destination-trigger');
    const path =
      row.querySelector('.destination-path') ??
      (selected && field.querySelector(':scope > .destination-path'));
    if (!path) {
      continue;
    }
    // Try the selected path beside the label before using a second line.
    if (name && selected) {
      path.textContent = path.title;
      row.querySelector('svg').before(path);
      if (path.scrollWidth <= path.clientWidth) {
        path.removeAttribute('tabindex');
        continue;
      }
      path.tabIndex = 0;
      field.querySelector('.destination-detail').before(path);
    }
    // Two paths can differ only in the portion hidden by the ellipsis.
    const format = (text) => {
      return !name && text !== path.title ? prefix + text : text;
    };
    const compact = shortenPath(path.title, (text) => {
      path.textContent = format(text);
      return path.scrollWidth <= path.clientWidth;
    });
    path.textContent = format(compact);
  }
}

export class DestinationPicker {
  observer = new ResizeObserver(fitPaths);
  field = element('div', 'destination-field');
  space = element('span', 'destination-space');
  status = element('div', 'destination-status');
  input = document.createElement('input');
  trigger = element('button', 'destination-trigger');
  list = element('div', 'destination-list popup');
  preview = element('span', 'destination-preview');
  arrow = icon.speedDown();
  request = 0;
  spaceRequest = 0;

  constructor({ workarea, confirm }, remote, initial, id, labelText) {
    this.workarea = workarea;
    this.confirm = confirm;
    this.remote = remote;
    this.id = id;
    const { input, list, trigger } = this;
    const panel = element('div', 'destination-picker');
    const label = element('label', 'destination-label', labelText);
    label.htmlFor = id;
    label.append(this.space);
    this.status.role = 'status';
    panel.append(this.field, this.status);
    workarea.append(label, panel);

    input.type = 'text';
    input.value = initial;
    input.addEventListener('input', () => {
      this.select(null);
      this.space.textContent = '';
    });
    input.addEventListener('change', () => this.freeSpace());
    list.id = makeUUID();
    list.role = 'listbox';
    list.ariaLabel = labelText;
    this.preview.ariaHidden = 'true';
    trigger.ariaHasPopup = 'listbox';
    trigger.setAttribute('aria-controls', list.id);
    trigger.addEventListener('click', () => {
      this.toggle(list.hidden);
      if (list.hidden) {
        trigger.focus();
      }
    });
    // Keep focus inside the picker until the click selects an option.
    panel.addEventListener('mousedown', (event) => {
      if (event.target.closest('.destination-trigger, .destination-list')) {
        event.preventDefault();
      }
    });
    panel.addEventListener('focusout', ({ relatedTarget }) => {
      if (relatedTarget !== trigger && !list.contains(relatedTarget)) {
        this.toggle(false);
      }
    });
    panel.addEventListener('keydown', (event) => this.keyDown(event));
    panel.addEventListener('keyup', (event) => {
      if (event.target !== input) {
        event.stopPropagation();
      }
    });

    if (!useDownloadFolders) {
      this.render({ folders: new Map(), restricted: false });
      return;
    }
    this.update();
    this.status.textContent = 'Loading download folders…';
    this.refresh();
    this.interval = setInterval(() => {
      if (!workarea.inert && !this.failed && this.config && !document.hidden) {
        this.refresh();
      }
    }, 15_000);
  }

  close() {
    this.closed = true;
    clearInterval(this.interval);
    this.observer.disconnect();
  }

  focus() {
    const control =
      this.field.firstElementChild ?? this.status.firstElementChild;
    this.focusWhenReady = !control;
    control?.focus();
  }

  get value() {
    if (this.failed || !this.config) {
      return null;
    }
    return (
      this.config.folders.get(this.selected?.value)?.path ??
      (this.config.restricted ? null : this.input.value.trim() || null)
    );
  }

  update() {
    setEnabled(this.confirm, !this.workarea.inert && this.value !== null);
  }

  async refresh() {
    const request = ++this.request;
    const result = await loadFolders().catch((error) => ({ error }));
    if (this.closed || request !== this.request) {
      return;
    }
    // Each folder carries its position, so deepEqual also detects reordering.
    if (!this.failed && deepEqual(result, this.config)) {
      return;
    }
    const restoreFocus =
      this.focusWhenReady ||
      this.failed ||
      this.field.contains(document.activeElement);
    const { error } = result;
    this.failed = Boolean(error);
    if (this.failed) {
      // Retain the draft, but prevent submission until a successful retry.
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
    } else {
      this.render(result);
    }
    if (restoreFocus) {
      this.focus();
    }
  }

  // Read files before the final configuration check. Dispatch the batch in
  // one turn so that every request uses the same explicitly chosen path.
  async submit(prepare, send) {
    const path = this.value;
    if (this.workarea.inert || path === null) {
      return false;
    }
    this.workarea.inert = true;
    this.update();
    try {
      const batch = await prepare();
      if (!this.closed && useDownloadFolders) {
        await this.refresh();
      }
      for (const item of batch) {
        if (this.closed || this.value !== path) {
          return false;
        }
        send(item, path);
      }
      return !this.closed && this.value === path;
    } finally {
      this.workarea.inert = false;
      if (!this.closed && this.value !== path) {
        this.focus();
      }
      this.update();
    }
  }

  render(config) {
    const { field, input, list, trigger } = this;
    const { restricted, folders, display } = config;
    const path = this.selected?.value;
    const keep = this.config?.restricted === restricted && folders.has(path);
    this.config = config;
    this.observer.disconnect();
    field.replaceChildren();
    field.classList.toggle(
      'with-path',
      restricted && display === 'label_and_path',
    );
    input.id = restricted ? '' : this.id;
    trigger.id = restricted ? this.id : '';
    if (!restricted) {
      trigger.removeAttribute('title');
      trigger.ariaLabel = 'Choose a download folder';
      trigger.replaceChildren(this.arrow);
      field.append(input);
      if (folders.size > 0) {
        field.append(trigger, list, this.preview);
      }
    }
    list.replaceChildren();
    for (const folder of folders.values()) {
      const option = element('button', 'destination-option');
      option.role = 'option';
      option.tabIndex = -1;
      option.value = folder.path;
      option.ariaSelected = 'false';
      const preview = () => {
        this.preview.textContent = folder.path;
      };
      option.addEventListener('focus', preview);
      option.addEventListener('pointerdown', preview);
      option.addEventListener('click', () => {
        this.select(option);
        trigger.focus();
        this.freeSpace();
      });
      this.fill(option, folder);
      list.append(option);
    }
    this.select(
      keep ? list.children[folders.get(path).index - 1] : null,
      path && !keep,
    );
    this.freeSpace();
  }

  select(option, removed = false) {
    if (this.selected) {
      this.selected.ariaSelected = 'false';
    }
    this.selected = option;
    if (option) {
      option.ariaSelected = 'true';
      this.input.value = option.value;
    }
    if (removed) {
      this.input.value = '';
    }
    this.status.textContent = removed
      ? 'Download folders changed. Choose a destination again.'
      : '';
    this.toggle(false);
    this.update();
    const { trigger, field, arrow } = this;
    if (!this.config.restricted) {
      return;
    }
    field.replaceChildren(trigger, this.list, this.preview);
    this.observer.unobserve(trigger);
    trigger.replaceChildren();
    if (!option) {
      trigger.removeAttribute('title');
      trigger.append('Select destination…', arrow);
      trigger.ariaLabel = `${this.list.ariaLabel} ${trigger.textContent}`;
      return;
    }
    const folder = this.config.folders.get(option.value);
    this.fill(trigger, folder);
    trigger.append(arrow);
    const detail = element('span', 'destination-detail', folder.path);
    if (this.config.display === 'label_and_path') {
      const path = trigger.querySelector('.destination-path');
      path.role = 'note';
      path.ariaLabel = folder.path;
      detail.ariaHidden = 'true';
      field.append(path, detail);
    } else {
      const info = element('button', 'destination-info');
      info.append(icon.inspector());
      info.ariaLabel = 'Show full path';
      info.title = folder.path;
      info.addEventListener('click', () => info.focus());
      detail.id = makeUUID();
      info.setAttribute('aria-describedby', detail.id);
      field.append(info, detail);
    }
  }

  fill(row, { icon: symbol, label, path, index }) {
    const { display } = this.config;
    row.title = path;
    const prefix = row === this.trigger ? `${this.list.ariaLabel} ` : '';
    row.ariaLabel = `${prefix}${label}, ${path}`;
    if (symbol) {
      row.append(element('span', 'destination-icon', symbol));
    }
    if (display !== 'path') {
      const name = element('span', 'destination-name', label);
      name.title = label;
      row.append(name);
    }
    if (display !== 'label') {
      const node = element('span', 'destination-path', path);
      node.title = path;
      row.append(node);
    }
    row.dataset.index = index;
    this.observer.observe(row);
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
      const active = this.selected ?? this.list.firstElementChild;
      active.focus();
      active.scrollIntoView({ block: 'nearest' });
    }
  }

  keyDown(event) {
    const { key, target } = event;
    if (target === this.input) {
      return;
    }
    const { list, trigger } = this;
    if (key === 'Escape') {
      if ((list.hidden && target === trigger) || this.failed) {
        return;
      }
      this.toggle(false);
      trigger.focus();
    } else {
      event.stopPropagation();
      const next = {
        ArrowDown: target.nextElementSibling ?? list.firstElementChild,
        ArrowUp: target.previousElementSibling ?? list.lastElementChild,
        End: list.lastElementChild,
        Home: list.firstElementChild,
      };
      if (this.failed || !list.childElementCount || !Object.hasOwn(next, key)) {
        return;
      }
      if (list.hidden) {
        this.toggle(true);
      } else {
        next[key].focus();
      }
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

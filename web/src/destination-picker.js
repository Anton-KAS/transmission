/* @license This file may be used under GPLv2 (SPDX: GPL-2.0-only), GPLv3 (SPDX: GPL-3.0-only),
   or any future license endorsed by Mnemosyne LLC.
   License text can be found in the licenses/ folder. */

import {
  loadFolders,
  shortenPath,
  UnavailableError,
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
      field.querySelector('.destination-preview').before(path);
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
  loading = false;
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
    for (const type of ['focusin', 'pointerdown', 'click']) {
      list.addEventListener(type, ({ target }) => {
        const option = target.closest('.destination-option');
        if (!option) {
          return;
        }
        if (type === 'click') {
          this.select(option);
          trigger.focus();
          this.freeSpace();
        } else if (type === 'pointerdown') {
          option.focus({ preventScroll: true });
        } else {
          this.preview.textContent = option.value;
        }
      });
    }
    trigger.ariaHasPopup = 'listbox';
    trigger.setAttribute('aria-controls', list.id);
    trigger.addEventListener('click', () => {
      trigger.focus();
      this.toggle(list.hidden);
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
      // A newer request would discard a slow response that is still on its way.
      const ready = this.failed ? this.unavailable : this.config;
      if (!workarea.inert && !this.loading && ready && !document.hidden) {
        this.refresh(true);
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

  async refresh(automatic = false) {
    const request = ++this.request;
    this.loading = true;
    const result = await loadFolders().catch((error) => ({ error }));
    if (this.closed || request !== this.request) {
      return;
    }
    this.loading = false;
    this.unavailable = result.error instanceof UnavailableError;
    // Keep the last valid list while the daemon is busy.
    if (this.unavailable && this.config && !this.failed) {
      return;
    }
    // Each folder carries its position, so deepEqual also detects reordering.
    if (!this.failed && deepEqual(result, this.config)) {
      return;
    }
    const restoreFocus =
      this.focusWhenReady ||
      (this.failed && !automatic) ||
      this.field.contains(document.activeElement) ||
      this.status.contains(document.activeElement);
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
  async submit(prepare, send, restorePending, waitForResolution = false) {
    const path = this.value;
    if (this.workarea.inert || path === null) {
      return false;
    }
    this.status.textContent = '';
    this.workarea.inert = true;
    this.update();
    try {
      let batch = await prepare();
      if (!this.closed && useDownloadFolders) {
        await this.refresh();
      }
      for (let attempt = 0; attempt < 2; ++attempt) {
        if (this.closed || this.value !== path) {
          return false;
        }
        // Keep the selection, but never submit against an unconfirmed list.
        if (useDownloadFolders && this.unavailable) {
          this.status.textContent =
            'Transmission is not responding. Please try again.';
          return false;
        }
        const requests = batch.map((item) => send(item, path));
        if (!useDownloadFolders) {
          if (waitForResolution) {
            await Promise.all(requests);
          }
          return !this.closed;
        }
        // Only a 409 guarantees the daemon did not process this item.
        const responses = await Promise.all(requests);
        const pending = batch.filter((_, i) => responses[i]?.status === 409);
        if (pending.length === 0 || this.closed) {
          return !this.closed;
        }
        if (pending.length < batch.length) {
          restorePending(pending);
        }
        batch = pending;
        await this.refresh();
      }
      if (!this.closed && !this.unavailable && this.value === path) {
        this.status.textContent = 'Session changed again. Please try again.';
      }
      return false;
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
    const sameMode = this.config?.restricted === restricted;
    let selected = null;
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
      if (sameMode && folder.path === path) {
        selected = option;
      }
      this.fill(option, folder);
      list.append(option);
    }
    this.select(selected, path && !selected);
    this.freeSpace();
  }

  select(option, removed = false) {
    this.selected?.setAttribute('aria-selected', 'false');
    this.selected = option;
    if (option) {
      option.ariaSelected = 'true';
      this.input.value = option.value;
    } else if (removed) {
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
    if (this.config.display === 'label_and_path') {
      const path = trigger.querySelector('.destination-path');
      path.role = 'note';
      path.ariaLabel = folder.path;
      this.preview.before(path);
    } else {
      const info = element('button', 'destination-info');
      info.append(icon.inspector());
      info.ariaLabel = `Show full path: ${folder.path}`;
      info.title = folder.path;
      info.addEventListener('click', () => info.focus());
      this.preview.before(info);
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
    } else {
      this.preview.textContent = this.selected?.value ?? '';
    }
  }

  keyDown(event) {
    const { key, target } = event;
    const { list, trigger } = this;
    if (
      target === this.input ||
      (key === 'Escape' && list.hidden && (target === trigger || this.failed))
    ) {
      return;
    }
    event.stopPropagation();
    if (key === 'Escape') {
      this.toggle(false);
      trigger.focus();
    } else {
      const active = list.contains(target) ? target : null;
      const next = {
        ArrowDown: active?.nextElementSibling ?? list.firstElementChild,
        ArrowUp: active?.previousElementSibling ?? list.lastElementChild,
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

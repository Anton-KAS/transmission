/* @license This file Copyright © Mnemosyne LLC.
   It may be used under GPLv2 (SPDX: GPL-2.0-only), GPLv3 (SPDX: GPL-3.0-only),
   or any future license endorsed by Mnemosyne LLC.
   License text can be found in the licenses/ folder. */

import { DestinationPicker } from './destination-picker.js';
import { createDialogContainer } from './utils.js';

export class MoveDialog extends EventTarget {
  constructor(controller, remote) {
    super();

    this.controller = controller;
    this.remote = remote;
    this.elements = {};
    this.torrents = [];

    this.show();
  }

  show() {
    const torrents = this.controller.getSelectedTorrents();
    if (torrents.length === 0) {
      return;
    }

    this.torrents = torrents;
    this.elements = MoveDialog._create();
    this.elements.confirm.addEventListener('click', () => this._onConfirm());
    this.elements.dismiss.addEventListener('click', () => this._onDismiss());
    this.picker = new DestinationPicker(
      this.elements,
      this.remote,
      torrents[0].getDownloadDir(),
      'torrent-path',
      'Location:',
    );
    document.body.append(this.elements.root);

    this.picker.focus();
  }

  close() {
    this.picker.close();
    this.elements.root.remove();

    this.dispatchEvent(new Event('close'));

    delete this.controller;
    delete this.remote;
    delete this.elements;
    delete this.torrents;
  }

  _onDismiss() {
    this.close();
  }

  async _onConfirm() {
    const ids = this.torrents.map((tor) => tor.getId());
    if (
      await this.picker.submit(
        () => [ids],
        (batch, path) => this.remote.moveTorrents(batch, path),
      )
    ) {
      this.close();
    }
  }

  static _create() {
    const elements = createDialogContainer('move-dialog');
    elements.root.setAttribute('aria-label', 'Move Torrent');
    elements.heading.textContent = 'Set Torrent Location';
    elements.confirm.textContent = 'Apply';
    return elements;
  }
}

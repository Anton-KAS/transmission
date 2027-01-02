/* @license This file may be used under GPLv2 (SPDX: GPL-2.0-only), GPLv3 (SPDX: GPL-3.0-only),
   or any future license endorsed by Mnemosyne LLC.
   License text can be found in the licenses/ folder. */

export const useDownloadFolders = import.meta.downloadFolders;

function validPath(path) {
  return (
    typeof path === 'string' &&
    !path.includes('\0') &&
    !path.includes('\n') &&
    !path.includes('\r') &&
    (path.startsWith('/') ||
      /^[a-z]:[\\/]/i.test(path) ||
      /^\\\\[^\\]+\\[^\\]+/.test(path))
  );
}

export function parseFolders(data) {
  if (
    data?.version !== 1 ||
    typeof data.restricted !== 'boolean' ||
    !['label', 'path', 'label_and_path'].includes(data.display) ||
    !Array.isArray(data.folders)
  ) {
    throw new Error('Invalid download folder configuration.');
  }
  const folders = new Map();
  const labels = new Map();
  for (const item of data.folders) {
    if (
      !validPath(item?.path) ||
      (Object.hasOwn(item, 'label') && typeof item.label !== 'string') ||
      (Object.hasOwn(item, 'icon') && typeof item.icon !== 'string')
    ) {
      throw new Error('Invalid download folder. Use an absolute path.');
    }
    const { path, icon = '' } = item;
    if (!folders.has(path)) {
      const label =
        item.label?.trim() || path.split(/[\\/]/).findLast(Boolean) || path;
      labels.set(label, (labels.get(label) ?? 0) + 1);
      folders.set(path, { icon, index: folders.size + 1, label, path });
    }
  }
  if (data.restricted && folders.size === 0) {
    throw new Error('No download folders are configured.');
  }
  // Duplicate basenames may also have identical abbreviated paths.
  for (const folder of folders.values()) {
    if (labels.get(folder.label) > 1) {
      folder.label = `#${folder.index} ${folder.label}`;
    }
  }
  return { display: data.display, folders, restricted: data.restricted };
}

// The daemon did not answer, so the configuration itself may still be valid.
export class UnavailableError extends Error {}

export async function loadFolders() {
  let response = null;
  let text = '';
  try {
    // Slow disks can block the daemon for more than 20 seconds.
    response = await fetch('./download-folders.json', {
      cache: 'no-store',
      signal: AbortSignal.timeout(30_000),
    });
    text = await response.text();
  } catch (error) {
    throw new UnavailableError('Transmission is not responding.', {
      cause: error,
    });
  }
  if (response.status >= 500) {
    throw new UnavailableError('Transmission is not responding.');
  }
  if (!response.ok) {
    throw new Error('Could not load download-folders.json.');
  }
  return parseFolders(JSON.parse(text));
}

// Only abbreviate the rendered copy. Keep the final directory whenever possible.
export function shortenPath(path, fits) {
  if (fits(path)) {
    return path;
  }
  const separator = path.includes('/') ? '/' : '\\';
  const parts = path.split(separator);
  for (let count = 1; count < parts.length - 1; ++count) {
    const left = Math.ceil((parts.length - count) / 2);
    const candidate = [
      ...parts.slice(0, left),
      '…',
      ...parts.slice(left + count),
    ].join(separator);
    if (fits(candidate)) {
      return candidate;
    }
  }
  const chars = [...path];
  let low = 0;
  let high = chars.length;
  let result = '…';
  while (low < high) {
    const length = Math.ceil((low + high) / 2);
    const split = Math.floor(length / 3);
    const candidate = `${chars.slice(0, split).join('')}…${chars
      .slice(split - length)
      .join('')}`;
    if (fits(candidate)) {
      low = length;
      result = candidate;
    } else {
      high = length - 1;
    }
  }
  return result;
}

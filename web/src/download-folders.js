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
      folders.set(path, { icon, label, path });
    }
  }
  if (data.restricted && folders.size === 0) {
    throw new Error('No download folders are configured.');
  }
  // Duplicate basenames may also have identical abbreviated paths.
  let index = 0;
  for (const folder of folders.values()) {
    ++index;
    if (labels.get(folder.label) > 1) {
      folder.label = `#${index} ${folder.label}`;
    }
  }
  return { display: data.display, folders, restricted: data.restricted };
}

export async function loadFolders() {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 10_000);
  try {
    const response = await fetch('./download-folders.json', {
      cache: 'no-store',
      signal: controller.signal,
    });
    if (!response.ok) {
      throw new Error('Could not load download-folders.json.');
    }
    return parseFolders(await response.json());
  } finally {
    clearTimeout(timeout);
  }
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

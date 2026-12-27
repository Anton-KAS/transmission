import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { parseArgs } from 'node:util';

// Resolve paths from the script so CMake and npm can run from different directories.
const root = new URL('../', import.meta.url);
const read = (file) => JSON.parse(readFileSync(file, 'utf8'));
const git = (...args) => execFileSync('git', args, { cwd: root, encoding: 'utf8' }).trim();

function validate(manifest) {
  const { upstream, upstreamSha, kas, packaging } = manifest;
  if (
    Object.keys(manifest).length !== 4 ||
    typeof upstream !== 'string' || !/^(0|[1-9]\d*)(\.(0|[1-9]\d*)){2}$/.test(upstream) ||
    typeof upstreamSha !== 'string' || !/^[a-f0-9]{40}$/.test(upstreamSha) ||
    ![kas, packaging].every((n) => Number.isSafeInteger(n) && n > 0)
  ) {
    throw new Error('Invalid KAS release manifest');
  }
}

// Compare with the last published manifest, never the number of commits or CI runs.
function checkNext(current, previous) {
  validate(previous);
  const { upstream, upstreamSha, kas, packaging } = current;
  if (upstream !== previous.upstream) {
    const parts = previous.upstream.split('.').map(BigInt);
    const next = upstream.split('.').map(BigInt);
    const i = next.findIndex((part, index) => part !== parts[index]);
    if (next[i] > parts[i] && kas === 1 && packaging === 1) return;
  } else if (upstreamSha === previous.upstreamSha) {
    if (kas === previous.kas + 1 && packaging === 1) return;
    if (kas === previous.kas && packaging === previous.packaging + 1) return;
  }
  throw new Error('Invalid release increment or changed upstream tag');
}

const { values } = parseArgs({
  options: {
    previous: { type: 'string' },
    suite: { type: 'string', default: 'noble' },
  },
});
const manifest = read(new URL('release/kas.json', root));
validate(manifest);
if (values.previous !== undefined) checkNext(manifest, read(values.previous));
if (!/^[a-z][a-z0-9]*$/.test(values.suite)) throw new Error('Invalid Ubuntu suite');

const { upstream, upstreamSha, kas, packaging } = manifest;
// Standalone Web builds don't configure CMake. Read the same release fields as update-version-h.sh.
const source = readFileSync(new URL('CMakeLists.txt', root), 'utf8');
const fields = Object.fromEntries(
  Array.from(source.matchAll(/^set\(TR_VERSION_(\w+)\s+(?:"([^"]*)"|(\w+))\)/gm),
    ([, key, quoted, value]) => [key, quoted ?? value]),
);
if ([fields.MAJOR, fields.MINOR, fields.PATCH].join('.') !== upstream ||
    fields.BETA_NUMBER !== '' || fields.DEV !== 'FALSE') {
  throw new Error('Expected stable Transmission ' + upstream + ' in CMakeLists.txt');
}
const forkSha = git('rev-parse', '--verify', 'HEAD^{commit}');
if (git('rev-parse', '--verify', `refs/tags/${upstream}^{commit}`) !== upstreamSha) {
  throw new Error('Upstream tag does not match the pinned commit');
}
git('merge-base', '--is-ancestor', upstreamSha, forkSha);

const version = `${upstream}+kas.${kas}`;
console.log(JSON.stringify({
  ...manifest,
  forkSha,
  version,
  display: `${version} (${forkSha.slice(0, 10)})`,
  debianVersion: `${version}-${packaging}~${values.suite}1`,
  tag: packaging === 1 ? version : `${version}-pkg.${packaging}`,
}, null, 2));

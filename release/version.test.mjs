import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { copyFileSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';

function checkout(t) {
  const cwd = mkdtempSync(join(tmpdir(), 'kas-version-'));
  t.after(() => rmSync(cwd, { recursive: true, force: true }));
  const git = (...args) => execFileSync('git', args, { cwd, encoding: 'utf8' }).trim();
  const commit = () => {
    git('-c', 'user.name=Test', '-c', 'user.email=test@example.org',
      'commit', '--allow-empty', '--no-gpg-sign', '-qm', 'fixture');
    return git('rev-parse', 'HEAD');
  };
  git('init', '-q');
  const upstreamSha = commit();
  git('tag', '--no-sign', '4.1.5');
  const forkSha = commit();
  mkdirSync(join(cwd, 'release'));
  copyFileSync(new URL('version.mjs', import.meta.url), join(cwd, 'release/version.mjs'));
  const base = { upstream: '4.1.5', upstreamSha, kas: 1, packaging: 1 };
  function build(changes = {}, previous) {
    const args = ['release/version.mjs'];
    writeFileSync(join(cwd, 'release/kas.json'), JSON.stringify({ ...base, ...changes }));
    if (previous) {
      writeFileSync(join(cwd, 'previous.json'), JSON.stringify({ ...base, ...previous }));
      args.push('--previous', 'previous.json');
    }
    return JSON.parse(execFileSync(process.execPath, args, { cwd, stdio: 'pipe' }));
  }
  return { build, forkSha, git };
}

test('retries keep the identity and packaging increments leave the application intact', t => {
  const { build, forkSha } = checkout(t);
  const first = build();
  assert.equal(first.forkSha, forkSha);
  assert.equal(first.display, `4.1.5+kas.1 (${forkSha.slice(0, 10)})`);
  assert.equal(first.debianVersion, '4.1.5+kas.1-1~noble1');
  assert.deepEqual(build(), first);
  const repack = build({ packaging: 2 }, {});
  assert.equal(repack.version, first.version);
  assert.notEqual(repack.debianVersion, first.debianVersion);
  assert.notEqual(repack.tag, first.tag);
  assert.throws(() => build({ kas: 2, packaging: 2 }, { packaging: 2 }));
  assert.throws(() => build({ kas: 3 }, {}));
});

test('reject invalid counters, mismatched tags and non-ancestor release commits', t => {
  const { build, forkSha, git } = checkout(t);
  for (const invalid of [{ kas: 0 }, { kas: '1' }, { packaging: 1.5 }, { upstreamSha: forkSha }]) {
    assert.throws(() => build(invalid));
  }
  git('tag', '--no-sign', '4.1.6', forkSha);
  git('checkout', '--detach', '-q', '4.1.5');
  assert.throws(() => build({ upstream: '4.1.6', upstreamSha: forkSha }));
});

test('a newer upstream base resets both counters', t => {
  const { build, forkSha, git } = checkout(t);
  git('tag', '--no-sign', '4.1.6', forkSha);
  const next = { upstream: '4.1.6', upstreamSha: forkSha };
  assert.throws(() => build({ ...next, kas: 11 }, { kas: 10 }));
  assert.throws(() => build({ ...next, packaging: 2 }, { kas: 10 }));
  assert.equal(build(next, { kas: 10 }).version, '4.1.6+kas.1');
});

test('dpkg orders a migration, packaging revision, double-digit release and base change', t => {
  if (spawnSync('dpkg', ['--version']).error?.code === 'ENOENT') {
    return t.skip('dpkg is required to check package ordering');
  }
  const { build, forkSha, git } = checkout(t);
  git('tag', '--no-sign', '4.1.6', forkSha);
  const versions = [
    '4.1.5-0ppa1~noble1',
    build({ kas: 9 }).debianVersion,
    build({ kas: 9, packaging: 2 }, { kas: 9 }).debianVersion,
    build({ kas: 10 }, { kas: 9, packaging: 2 }).debianVersion,
    build({ upstream: '4.1.6', upstreamSha: forkSha }, { kas: 10 }).debianVersion,
  ];
  for (const [i, version] of versions.slice(1).entries()) {
    execFileSync('dpkg', ['--compare-versions', versions[i], 'lt', version]);
  }
});

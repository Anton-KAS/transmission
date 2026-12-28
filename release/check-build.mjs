// Exercise a real client against an isolated, empty daemon. CTest supplies the built paths.
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { once } from 'node:events';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';

const [metadata, daemon, remote] = process.argv.slice(2);
const { display } = JSON.parse(readFileSync(metadata, 'utf8'));
const version = spawnSync(daemon, ['--version'], { encoding: 'utf8' });
assert.equal(version.status, 0);
assert.ok((version.stdout + version.stderr).includes(display));

const host = '127.0.0.1';
const listener = createServer().listen(0, host);
await once(listener, 'listening');
const { port } = listener.address();
listener.close();
await once(listener, 'close');

const config = mkdtempSync(join(tmpdir(), 'kas-rpc-'));
const child = spawn(daemon, [
  '-f', '-g', config, '--log-level=info', '-r', host, '-p', String(port),
  '-i', host, '-I', '::1', '-P', '0', '-M', '-O', '-Y', '-T',
]);
let log = '';
for (const stream of [child.stdout, child.stderr]) {
  stream.setEncoding('utf8').on('data', chunk => { log += chunk; });
}
try {
  const deadline = Date.now() + 10000;
  while (!log.includes(display) && child.exitCode === null && Date.now() < deadline) {
    await delay(50);
  }
  assert.ok(log.includes(display), log);
  const info = spawnSync(remote, [host + ':' + port, '--session-info'], {
    encoding: 'utf8', timeout: 5000,
  });
  assert.equal(info.status, 0, info.stderr);
  assert.ok(info.stdout.includes(display), info.stdout);
  const rpc = info.stdout.match(/^ +RPC version: (\d+)$/m);
  assert.ok(rpc, info.stdout);
  console.log(rpc[1]);
} finally {
  if (child.exitCode === null && child.signalCode === null) {
    child.kill('SIGTERM');
    await once(child, 'close');
  }
  rmSync(config, { recursive: true, force: true });
}

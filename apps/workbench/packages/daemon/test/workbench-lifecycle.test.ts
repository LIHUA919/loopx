import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, statSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { request } from 'node:http';
import { configuredOarSessionOwner, ownerAccessUrl, serveLifecycle } from '../src/workbench-lifecycle.js';

test('lifecycle reports the owner used by the OAR adapter and rejects incomplete or legacy Core configuration', () => {
  assert.equal(configuredOarSessionOwner({}), 'standalone');
  const host = {
    LOOPX_WORKBENCH_OAR_CORE_ROOT: '/core',
    LOOPX_WORKBENCH_OAR_CORE_HOST_ENTRY: '/core/loopx/control_plane/oar/session_host_server.ts',
  };
  assert.throws(() => configuredOarSessionOwner(host), /launch environment/);
  assert.throws(
    () => configuredOarSessionOwner({ LOOPX_WORKBENCH_OAR_CORE_PYTHON: '/core/python', LOOPX_WORKBENCH_OAR_CORE_ENTRY: '/core/bridge.py', LOOPX_WORKBENCH_OAR_CORE_ENV: '{}' }),
    /Core root and session host entry/,
  );
  assert.throws(
    () => configuredOarSessionOwner({ LOOCHAT_OAR_CORE_PYTHON: '/core/python', LOOCHAT_OAR_CORE_ENTRY: '/core/bridge.py', LOOCHAT_OAR_CORE_ENV: '{}' }),
    /Core root and session host entry/,
  );
  assert.equal(configuredOarSessionOwner({ ...host, LOOPX_WORKBENCH_OAR_CORE_ENV: '{}' }), 'core');
  // Legacy LOOCHAT_OAR_CORE_* Node-host env vars remain accepted for compatibility.
  assert.equal(
    configuredOarSessionOwner({
      LOOCHAT_OAR_CORE_ROOT: '/core',
      LOOCHAT_OAR_CORE_HOST_ENTRY: '/core/loopx/control_plane/oar/session_host_server.ts',
      LOOCHAT_OAR_CORE_ENV: '{}',
    }),
    'core',
  );
});

test('the owner access URL carries the daemon token in the fragment, so the launcher signs in as the local owner, not as a shared link', () => {
  assert.equal(
    ownerAccessUrl('http://127.0.0.1:8796', 'permanent-token-0123456789'),
    'http://127.0.0.1:8796/#token=permanent-token-0123456789',
  );
  // Characters that would otherwise split the fragment are encoded; no shared `wl_` link is minted.
  assert.equal(ownerAccessUrl('http://127.0.0.1:8796', 'tok?en=1'), 'http://127.0.0.1:8796/#token=tok%3Fen%3D1');
  assert.ok(!ownerAccessUrl('http://127.0.0.1:8796', 'a'.repeat(24)).includes('wl_'));
});

test('private lifecycle fences replacement, refuses busy stop and issues the owner access URL only on demand', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'wb-life-'));
  const socketPath = join(dir, 'control.sock');
  let accesses = 0, stops = 0, running = 1;
  const server = await serveLifecycle(socketPath, { url: 'http://127.0.0.1:8796',
    appDir: dir, dataDir: join(dir, 'data'), coreUrl: 'http://127.0.0.1:1',
    running: () => running, accessUrl: async () => { accesses++; return 'owner-access'; },
    shutdown: async () => { stops++; },
  });
  const call = (path: string, method = 'GET', instance = '', origin = '') => new Promise<any>((resolve, reject) => {
    const req = request({ socketPath, path, method, headers: { 'x-loopx-instance': instance, ...(origin ? { Origin: origin } : {}) } }, res => {
      let body = ''; res.on('data', c => { body += c; });
      res.on('end', () => resolve({ status: res.statusCode, ...JSON.parse(body) }));
    }); req.on('error', reject); req.end();
  });
  try {
    assert.equal(statSync(socketPath).mode & 0o077, 0);
    const status = await call('/status');
    assert.equal(status.state, 'running');
    assert.equal(status.oar_session_owner, configuredOarSessionOwner());
    assert.equal(status.core.reachable, false);
    assert.equal(status.running_threads, 1);
    assert.equal(accesses, 0);
    assert.equal((await call('/stop', 'POST', 'stale-instance')).status, 409);
    assert.equal((await call('/stop', 'POST', status.instance_id)).status, 409);
    assert.equal(stops, 0);
    assert.equal((await call('/access', 'POST', status.instance_id, 'https://untrusted.example')).status, 403);
    assert.equal((await call('/access', 'POST', status.instance_id)).access_url, 'owner-access');
    assert.equal(accesses, 1);
    running = 0;
    assert.equal((await call('/stop', 'POST', status.instance_id)).state, 'stopping');
    assert.equal((await call('/status')).state, 'stopping');
    assert.equal(stops, 1);
    assert.equal((await call('/access', 'POST', status.instance_id)).status, 409);
  } finally {
    await new Promise<void>(resolve => server.close(() => resolve()));
    rmSync(dir, { recursive: true, force: true });
  }
});

test('force stop interrupts a busy daemon only with the observed instance', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'wb-force-'));
  let stopped = false;
  const socketPath = join(dir, 'control.sock');
  const server = await serveLifecycle(socketPath, { url: 'http://localhost:8796', appDir: dir, dataDir: dir,
    coreUrl: 'http://127.0.0.1:1', running: () => 2, accessUrl: async () => '', shutdown: async () => { stopped = true; } });
  const call = (path: string, method: string, instance = '') => new Promise<any>((resolve, reject) => {
    const req = request({ socketPath, path, method, headers: { 'x-loopx-instance': instance } }, res => {
      let body = ''; res.on('data', c => { body += c; }); res.on('end', () => resolve(JSON.parse(body)));
    }); req.on('error', reject); req.end();
  });
  try {
    const status = await call('/status', 'GET');
    assert.equal((await call('/stop?force=1', 'POST', status.instance_id)).ok, true);
    assert.equal(stopped, true);
  } finally { await new Promise<void>(resolve => server.close(() => resolve())); rmSync(dir, { recursive: true, force: true }); }
});

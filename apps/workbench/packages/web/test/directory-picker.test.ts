import { test } from 'node:test';
import assert from 'node:assert/strict';
import { ApiError } from '../src/api.js';
import { explain } from '../src/components/DirectoryPicker.js';
import { setLocale, t } from '../src/i18n/index.js';

test('a session write denial and a genuinely unreadable folder get different picker guidance', () => {
  setLocale('en');
  // The daemon refused the write because this session is a read-only link: the folder itself is
  // readable, so the browse/permission hint would send a viewer hunting for filesystem access.
  const guidance = explain(new ApiError('read-only link token cannot perform write actions', {}, 403));
  assert.notEqual(guidance, t('dir.forbidden'), 'the folder guidance must not be reused for a session denial');
  assert.match(guidance, /read-only/i);
  assert.match(guidance, /owner|operator link/i);

  // A real 403 about the folder keeps the existing browse/permission guidance.
  assert.equal(explain(new ApiError('outside the browsable area', {}, 403)), t('dir.forbidden'));

  // Neighbouring cases are unchanged.
  assert.equal(explain(new ApiError('no such directory', {}, 404)), t('dir.notFound'));
  assert.equal(explain(new ApiError('the home directory is too wide', {}, 400)), t('dir.tooWide'));
  assert.equal(explain(new Error('connection lost')), 'connection lost');
  assert.equal(explain('not an error object'), t('dir.unreadable'));
});

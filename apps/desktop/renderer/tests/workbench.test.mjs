import test from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'vite';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
const vite = await createServer({ optimizeDeps: { noDiscovery: true, include: [] }, server: { middlewareMode: true }, appType: 'custom' });
const { default: ModelPicker } = await vite.ssrLoadModule('/src/ModelPicker.jsx');
const { default: ResponseContent } = await vite.ssrLoadModule('/src/ResponseContent.jsx');
const { loadAppearance } = await vite.ssrLoadModule('/src/Personalization.jsx');
const api = await vite.ssrLoadModule('/src/services/api.js');
test.after(() => vite.close());
const store = () => ({ getItem: () => null });
globalThis.localStorage = store(); globalThis.sessionStorage = store();
globalThis.location = { protocol: 'http:', hostname: 'localhost' };

test('model picker only lists configured providers', () => {
  const html = renderToStaticMarkup(React.createElement(ModelPicker, {
    providers: [
      { name: 'groq', configured: true, display_name: 'Groq' },
      { name: 'openai', configured: false, display_name: 'OpenAI' },
    ],
    provider: 'groq',
    model: '',
    onProvider() {},
    onModel() {},
  }));
  assert.match(html, /Groq/);
  assert.doesNotMatch(html, /OpenAI|setup needed/);
});

test('engine addresses accept copied API links and reject embedded secrets', () => {
  assert.equal(api.normalizeEngineUrl(' http://localhost:8000/api/v1/ '), 'http://localhost:8000');
  assert.equal(api.normalizeEngineUrl('https://example.com/proxy/app/'), 'https://example.com/proxy');
  for (const value of ['file:///tmp', 'https://user:key@example.com', 'https://example.com?key=secret']) {
    assert.throws(() => api.normalizeEngineUrl(value));
  }
});

test('proxy HTML and network failures produce actionable errors', async () => {
  globalThis.fetch = async () => new Response('<html>error</html>', { status: 502, headers: { 'content-type': 'text/html' } });
  await assert.rejects(() => api.request('/workspace'), /without JSON/);
  globalThis.fetch = async () => { throw new TypeError('Failed to fetch'); };
  await assert.rejects(() => api.request('/workspace'), /Cannot reach the engine/);
});

test('writes are not retried and authentication errors explain the token', async () => {
  let calls = 0;
  globalThis.fetch = async () => {
    calls++;
    return new Response(JSON.stringify({ detail: 'Unauthorized' }), { status: 401, headers: { 'content-type': 'application/json' } });
  };
  await assert.rejects(() => api.request('/file', 'PUT', { path: 'x', content: 'y' }), /API token/);
  assert.equal(calls, 1);
});

test('422 validation error arrays are formatted cleanly and 403 does not blame API token', async () => {
  globalThis.fetch = async () => new Response(
    JSON.stringify({ detail: [{ loc: ['body', 'base_url'], msg: 'Remote provider connections require HTTPS' }] }),
    { status: 422, headers: { 'content-type': 'application/json' } },
  );
  await assert.rejects(() => api.request('/connectors/providers/custom_x', 'PUT', {}), /base_url: Remote provider connections require HTTPS/);

  globalThis.fetch = async () => new Response(
    JSON.stringify({ detail: 'Enable TERMINAL_ENABLED on the server' }),
    { status: 403, headers: { 'content-type': 'application/json' } },
  );
  await assert.rejects(
    () => api.request('/terminal', 'POST', { command: 'echo hi' }),
    (err) => err.message.includes('TERMINAL_ENABLED') && !err.message.includes('API token'),
  );
});

test('chat rejects a proxy page returned as a successful response and flushes trailing SSE', async () => {
  globalThis.fetch = async () => new Response('<html>login</html>', { headers: { 'content-type': 'text/html' } });
  await assert.rejects(() => api.streamChat({}, () => {}), /did not return a chat stream/);

  // Stream ending without trailing newline must still emit its final chunk.
  globalThis.fetch = async () => new Response(
    'data: {"choices":[{"delta":{"content":"hello"}}]}',
    { status: 200, headers: { 'content-type': 'text/event-stream' } },
  );
  let text = '';
  await api.streamChat({}, (chunk) => { text += chunk; });
  assert.equal(text, 'hello');
});

test('ResponseContent renders safe Markdown and unclosed streaming fences without executing HTML', () => {
  const html = renderToStaticMarkup(React.createElement(ResponseContent, {
    text: '# Step 1\n- Draw **box** with `<script>alert(1)</script>`\n\n```py\nprint(1)',
    markdown: true,
  }));
  assert.match(html, /<h1>Step 1<\/h1>/);
  assert.match(html, /<strong>box<\/strong>/);
  assert.match(html, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
  assert.match(html, /<code>print\(1\)<\/code>/);
});

test('loadAppearance validates every persisted preference key', () => {
  globalThis.localStorage = { getItem: () => JSON.stringify({ mode: 'invalid', accent: 'cobalt', theme: 'bogus' }) };
  const loaded = loadAppearance();
  assert.equal(loaded.accent, 'cobalt');
  assert.equal(loaded.mode, 'ask');
  assert.equal(loaded.theme, 'light');
  globalThis.localStorage = store();
});

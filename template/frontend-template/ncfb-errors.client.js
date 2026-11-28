// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

(function () {
  'use strict';

  // Only talk to the window that embeds us; a top-level tab has nobody to tell.
  if (window.parent === window) return;

  var DEDUPE_MS = 2000;
  var MAX_BUFFER = 20;
  var recent = new Map(); // message -> last sent time
  var parentSource = null;
  var parentOrigin = null;

  // The reply target for messages back to the embedding window. A parent
  // loaded from file:// (the packaged desktop shell) has the opaque origin
  // "null", which postMessage rejects as a target, so replies to it must use
  // "*". Replies are still addressed to the specific parent window only.
  function replyTarget(origin) {
    return origin === 'null' ? '*' : origin;
  }
  var buffer = [];        // errors that happened before the parent subscribed

  // Vite's own overlay and HMR client report their errors through the same
  // hooks; those are developer-facing and already visible in the preview.
  var IGNORE = [/^\[vite\]/i, /\bhmr\b/i, /vite\/client/];

  function normalizeStack(stack) {
    if (!stack) return '';
    // http://localhost:5173/src/App.tsx?t=1712345:45:10  ->  src/App.tsx:45:10
    return String(stack)
      .split('\n')
      .slice(0, 12)
      .map(function (line) {
        return line
          .replace(/https?:\/\/[^/\s)]+\//g, '')
          .replace(/\?[^:\s)]*(?=:\d+:\d+)/g, '')
          .replace(/^\s+/, '  ');
      })
      .join('\n');
  }

  function shouldIgnore(message, source) {
    var text = (message || '') + ' ' + (source || '');
    for (var i = 0; i < IGNORE.length; i++) if (IGNORE[i].test(text)) return true;
    return false;
  }

  function send(msg) {
    try { parentSource.postMessage(msg, parentOrigin); } catch { /* never throw from error reporting */ }
  }

  function post(payload) {
    if (shouldIgnore(payload.message, payload.source)) return;
    var key = payload.kind + ':' + payload.message;
    var now = Date.now();
    var last = recent.get(key);
    if (last && now - last < DEDUPE_MS) return;
    recent.set(key, now);
    if (recent.size > 50) recent.delete(recent.keys().next().value);

    var msg = {
      type: 'ncfb:runtime-error',
      kind: payload.kind,
      message: String(payload.message || 'Unknown error').slice(0, 2000),
      stack: normalizeStack(payload.stack).slice(0, 6000),
      source: payload.source ? String(payload.source).replace(/https?:\/\/[^/]+\//, '').replace(/\?.*$/, '') : '',
      line: payload.line || null,
      col: payload.col || null,
      time: now,
    };

    if (parentSource && parentOrigin) {
      send(msg);
    } else {
      buffer.push(msg);
      if (buffer.length > MAX_BUFFER) buffer.shift();
    }
  }

  // Parent-initiated handshake: only the embedding window that says hello
  // receives error reports, and only at its own origin.
  window.addEventListener('message', function (e) {
    if (e.source !== window.parent) return;
    if (e.data && e.data.type === 'ncfb:errors-subscribe') {
      parentSource = e.source;
      parentOrigin = replyTarget(e.origin);
      var pending = buffer; buffer = [];
      for (var i = 0; i < pending.length; i++) send(pending[i]);
    }
  });

  window.addEventListener('error', function (e) {
    var err = e.error;
    post({
      kind: 'error',
      message: (err && err.message) || e.message,
      stack: err && err.stack,
      source: e.filename,
      line: e.lineno,
      col: e.colno,
    });
  });

  window.addEventListener('unhandledrejection', function (e) {
    var reason = e.reason;
    var isErr = reason && typeof reason === 'object' && 'message' in reason;
    post({
      kind: 'unhandledrejection',
      message: isErr ? reason.message : (typeof reason === 'string' ? reason : 'Unhandled promise rejection'),
      stack: isErr ? reason.stack : '',
    });
  });
})();

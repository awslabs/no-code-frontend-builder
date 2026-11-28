// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

(function () {
  'use strict';

  // ---- State ---------------------------------------------------------------

  let enabled = false;
  let parentOrigin = null;

  // The reply target for messages back to the embedding window. A parent
  // loaded from file:// (the packaged desktop shell) has the opaque origin
  // "null", which postMessage rejects as a target, so replies to it must use
  // "*". Replies are still addressed to the specific parent window only.
  function replyTarget(origin) {
    return origin === 'null' ? '*' : origin;
  }
  let parentSource = null;
  let hoveredEl = null;

  // ---- Highlight overlay ---------------------------------------------------

  const overlay = document.createElement('div');
  Object.assign(overlay.style, {
    position: 'fixed',
    pointerEvents: 'none',
    border: '2px solid #8b5cf6',
    borderRadius: '4px',
    background: 'rgba(139, 92, 246, 0.08)',
    zIndex: '2147483647',
    display: 'none',
    transition: 'top 80ms ease, left 80ms ease, width 80ms ease, height 80ms ease',
  });
  document.documentElement.appendChild(overlay);

  // ---- Hint bar ------------------------------------------------------------

  const hint = document.createElement('div');
  Object.assign(hint.style, {
    position: 'fixed',
    top: '0',
    left: '0',
    right: '0',
    height: '32px',
    background: 'linear-gradient(90deg, #8b5cf6, #a855f7)',
    color: '#fff',
    fontSize: '12px',
    fontFamily: 'system-ui, sans-serif',
    display: 'none',
    alignItems: 'center',
    justifyContent: 'center',
    gap: '8px',
    zIndex: '2147483647',
    userSelect: 'none',
  });
  hint.innerHTML =
    '<span style="opacity:0.9">Inspector active — click an element to comment</span>' +
    '<button id="__ncfb_exit" style="background:rgba(255,255,255,0.2);border:none;color:#fff;' +
    'padding:2px 10px;border-radius:4px;cursor:pointer;font-size:11px;font-family:inherit">Exit</button>';
  document.documentElement.appendChild(hint);

  hint.querySelector('#__ncfb_exit').addEventListener('click', function () {
    if (parentSource && parentOrigin) {
      parentSource.postMessage({ type: 'ncfb:request-disable' }, parentOrigin);
    }
  });

  // ---- Element metadata ----------------------------------------------------

  function selectorFor(el) {
    if (!el || el === document.body || el === document.documentElement) return '';
    let tag = el.tagName.toLowerCase();
    if (el.id) return tag + '#' + el.id;
    const classes = Array.from(el.classList)
      .filter(function (c) { return !/^__ncfb/.test(c); })
      .slice(0, 3)
      .join('.');
    return classes ? tag + '.' + classes : tag;
  }

  function textSnippet(el) {
    // Direct text content only (no deeply nested children text)
    var text = '';
    for (var i = 0; i < el.childNodes.length; i++) {
      if (el.childNodes[i].nodeType === 3) text += el.childNodes[i].textContent;
    }
    text = text.trim().replace(/\s+/g, ' ');
    return text.length > 120 ? text.slice(0, 117) + '...' : text;
  }

  function componentChain(el) {
    // Walk React 19 dev-mode fiber via __reactFiber$ key
    var names = [];
    try {
      var fiberKey = Object.keys(el).find(function (k) { return k.startsWith('__reactFiber$'); });
      if (!fiberKey) return '';
      var fiber = el[fiberKey];
      var seen = 0;
      while (fiber && seen < 10) {
        if (fiber.type && typeof fiber.type === 'function') {
          var name = fiber.type.displayName || fiber.type.name;
          if (name && name !== 'Fragment' && names.indexOf(name) === -1) {
            names.unshift(name);
          }
        }
        // Prefer _debugOwner (React dev mode) over return for a clean chain
        fiber = fiber._debugOwner || fiber.return;
        seen++;
      }
    } catch {
      // Graceful fallback: return empty string
    }
    return names.join(' > ');
  }

  function elementPayload(el) {
    var rect = el.getBoundingClientRect();
    // Source tags come from ncfb-source-tags.mjs (dev server only). The clicked
    // element may be a text node's parent that has its own tag, or an untagged
    // child of a tagged component root — prefer the element, fall back upward.
    var tagged = el.hasAttribute('data-ncfb-loc') ? el : el.closest('[data-ncfb-loc]');
    return {
      type: 'ncfb:element-selected',
      selector: selectorFor(el),
      text: textSnippet(el),
      componentChain: componentChain(el),
      loc: tagged ? tagged.getAttribute('data-ncfb-loc') : null,
      locIsAncestor: !!tagged && tagged !== el,
      textKind: el.getAttribute('data-ncfb-text') || null,
      placeholder: el.getAttribute('placeholder') || '',
      rect: { top: rect.top, left: rect.left, width: rect.width, height: rect.height },
    };
  }

  // ---- Inline text editing -------------------------------------------------
  //
  // The parent asks us to make a tagged element editable. We only ever edit the
  // element's own text nodes (the plugin marked it data-ncfb-text="children"), and
  // we report the result back; the parent performs the source edit.

  var editingEl = null;
  var editingOriginal = '';
  // Echoed back on ncfb:text-edited so the parent can tie the reply to its request.
  var editingNonce = null;

  function directText(el) {
    var t = '';
    for (var i = 0; i < el.childNodes.length; i++) {
      if (el.childNodes[i].nodeType === 3) t += el.childNodes[i].textContent;
    }
    return t;
  }

  function finishEdit(commit) {
    if (!editingEl) return;
    var el = editingEl;
    var newText = el.textContent.replace(/\s+/g, ' ').trim();
    var oldText = editingOriginal.replace(/\s+/g, ' ').trim();
    // Removing contenteditable can synchronously blur the focused element.
    el.removeEventListener('keydown', onEditKey, true);
    el.removeEventListener('blur', onEditBlur, true);
    editingEl = null;
    var nonce = editingNonce;
    editingNonce = null;
    el.removeAttribute('contenteditable');
    el.style.outline = '';
    el.style.outlineOffset = '';
    if (!commit || newText === oldText || !newText) {
      el.textContent = editingOriginal;
      if (parentSource && parentOrigin) {
        parentSource.postMessage({ type: 'ncfb:text-edit-cancelled' }, parentOrigin);
      }
      return;
    }
    // Optimistically keep the new text; the parent will reload if the edit fails.
    if (parentSource && parentOrigin) {
      parentSource.postMessage({
        type: 'ncfb:text-edited',
        loc: el.getAttribute('data-ncfb-loc'),
        kind: 'children',
        old: oldText,
        new: newText,
        nonce: nonce,
      }, parentOrigin);
    }
  }

  function onEditKey(e) {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); e.stopPropagation(); finishEdit(true); }
    else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); finishEdit(false); }
    else { e.stopPropagation(); }
  }

  function onEditBlur() { finishEdit(true); }

  function beginEdit(loc, nonce) {
    if (editingEl) finishEdit(false);
    editingNonce = typeof nonce === 'string' ? nonce : null;
    var el = document.querySelector('[data-ncfb-loc="' + loc.replace(/"/g, '') + '"]');
    if (!el || el.getAttribute('data-ncfb-text') !== 'children') {
      if (parentSource && parentOrigin) {
        parentSource.postMessage({ type: 'ncfb:text-edit-cancelled', reason: 'not-editable' }, parentOrigin);
      }
      return;
    }
    editingEl = el;
    editingOriginal = directText(el);
    el.setAttribute('contenteditable', 'plaintext-only');
    el.style.outline = '2px solid #22c55e';
    el.style.outlineOffset = '2px';
    el.addEventListener('keydown', onEditKey, true);
    el.addEventListener('blur', onEditBlur, true);
    el.focus();
    try {
      var range = document.createRange();
      range.selectNodeContents(el);
      var sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
    } catch {
      // Selecting the text is a convenience only; editing works without it.
    }
  }

  // ---- Event handlers (only while enabled) ---------------------------------

  function onMouseMove(e) {
    if (!enabled) return;
    var el = document.elementFromPoint(e.clientX, e.clientY);
    if (!el || el === overlay || el === hint || hint.contains(el)) return;
    if (el === hoveredEl) return;
    hoveredEl = el;
    var r = el.getBoundingClientRect();
    Object.assign(overlay.style, {
      display: 'block',
      top: r.top + 'px',
      left: r.left + 'px',
      width: r.width + 'px',
      height: r.height + 'px',
    });
  }

  function onClick(e) {
    if (!enabled) return;
    if (editingEl && editingEl.contains(e.target)) return;
    // Clicks on the hint bar (its Exit button) must reach their own handler;
    // this capture-phase listener would otherwise swallow them.
    if (hint.contains(e.target)) return;
    e.preventDefault();
    e.stopPropagation();
    e.stopImmediatePropagation();
    var el = document.elementFromPoint(e.clientX, e.clientY);
    if (!el || el === overlay || el === hint || hint.contains(el)) return;
    if (parentSource && parentOrigin) {
      parentSource.postMessage(elementPayload(el), parentOrigin);
    }
  }

  // ---- Enable / Disable ---------------------------------------------------

  function enable(source, origin) {
    parentSource = source;
    parentOrigin = origin;
    enabled = true;
    overlay.style.display = 'none';
    hint.style.display = 'flex';
    document.addEventListener('mousemove', onMouseMove, true);
    document.addEventListener('click', onClick, true);
  }

  function disable() {
    if (editingEl) finishEdit(false);
    enabled = false;
    parentSource = null;
    parentOrigin = null;
    hoveredEl = null;
    overlay.style.display = 'none';
    hint.style.display = 'none';
    document.removeEventListener('mousemove', onMouseMove, true);
    document.removeEventListener('click', onClick, true);
  }

  // ---- Preview controls: theme override, navigation mirror, route reports ---
  // These do not depend on the inspector being enabled. They still only accept
  // messages from window.parent, and route reports go only to the parent that
  // subscribed (recorded from the subscribe message, like the inspector).

  var routeParent = null;
  var routeParentOrigin = null;
  var historyPatched = false;

  // A fingerprint of the page's surface colours: body/root/first-content
  // background and text colours. Compared before and after a theme change
  // so the builder can tell whether the app actually has styles for the
  // requested scheme (generated apps are asked to key everything off the
  // 'dark' class on <html>; older or off-contract apps may not).
  function surfaceColors() {
    var els = [document.documentElement, document.body, document.getElementById('root'),
               document.querySelector('main'), document.querySelector('#root > *')];
    var out = [];
    for (var i = 0; i < els.length; i++) {
      if (!els[i]) continue;
      var cs = getComputedStyle(els[i]);
      out.push(cs.backgroundColor + '/' + cs.color);
    }
    return out.join('|');
  }

  // The scheme the app started in (index.html sets it). Requesting that
  // scheme is always "supported"; the question only arises for the other one.
  var initialDark = document.documentElement.classList.contains('dark');

  function applyTheme(mode, source, origin) {
    var html = document.documentElement;
    var dark = mode === 'dark';
    if (mode !== 'dark' && mode !== 'light') { mode = null; dark = initialDark; }
    var before = surfaceColors();
    var hadDark = html.classList.contains('dark');
    // The 'dark' class on <html> is the contract for generated apps; the
    // library-specific hooks remain for apps built before it existed
    // (Chakra v2 data-theme/body class, Cloudscape body class).
    html.classList.toggle('dark', dark);
    if (mode) { html.setAttribute('data-theme', mode); } else { html.removeAttribute('data-theme'); }
    html.style.colorScheme = mode || '';
    if (document.body) {
      document.body.classList.toggle('awsui-dark-mode', dark);
      document.body.classList.toggle('chakra-ui-dark', dark);
      document.body.classList.toggle('chakra-ui-light', mode === 'light');
    }
    if (!source || !origin) return;
    // JS-configured libraries (MUI, Ant) re-render asynchronously after the
    // class flips; give them two frames before judging.
    requestAnimationFrame(function () { requestAnimationFrame(function () {
      var changed = surfaceColors() !== before;
      var supported = dark === initialDark || hadDark === dark || changed;
      source.postMessage({ type: 'ncfb:theme-applied', mode: mode, changed: supported }, origin);
    }); });
  }

  // Report colour-scheme flips to the builder so it can re-score
  // accessibility: contrast depends on the scheme. Observing the <html>
  // class covers both the app's own toggle and the builder's override with
  // one mechanism — the 'dark' class is the contract generated apps follow.
  var lastDark = document.documentElement.classList.contains('dark');
  function watchTheme() {
    if (typeof MutationObserver !== 'function') return;
    new MutationObserver(function () {
      var dark = document.documentElement.classList.contains('dark');
      if (dark === lastDark) return;
      lastDark = dark;
      if (routeParent && routeParentOrigin) {
        routeParent.postMessage({ type: 'ncfb:theme-changed', dark: dark }, routeParentOrigin);
      }
    }).observe(document.documentElement, { attributes: true, attributeFilter: ['class', 'data-theme'] });
  }
  watchTheme();

  function currentPath() {
    return location.pathname + location.search + location.hash;
  }

  function reportRoute() {
    if (routeParent && routeParentOrigin) {
      routeParent.postMessage({ type: 'ncfb:route-changed', path: currentPath() }, routeParentOrigin);
    }
  }

  function subscribeRoutes(source, origin) {
    routeParent = source;
    routeParentOrigin = origin;
    if (!historyPatched) {
      historyPatched = true;
      var origPush = history.pushState;
      var origReplace = history.replaceState;
      history.pushState = function () { var r = origPush.apply(this, arguments); setTimeout(reportRoute, 0); return r; };
      history.replaceState = function () { var r = origReplace.apply(this, arguments); setTimeout(reportRoute, 0); return r; };
      window.addEventListener('popstate', function () { setTimeout(reportRoute, 0); });
      window.addEventListener('hashchange', function () { setTimeout(reportRoute, 0); });
    }
    reportRoute();
    // The current scheme too, not just later flips: the builder captures
    // screenshots in whatever the preview is showing, which is index.html's
    // default until something toggles it.
    lastDark = document.documentElement.classList.contains('dark');
    source.postMessage({ type: 'ncfb:theme-changed', dark: lastDark }, origin);
  }

  function navigateTo(path) {
    // Same-origin, absolute, in-app path only: no scheme, no host, no
    // protocol-relative form. React Router listens to popstate.
    if (typeof path !== 'string' || path.length > 2000) return;
    if (path.charAt(0) !== '/' || path.charAt(1) === '/' || path.charAt(1) === '\\') return;
    if (path === currentPath()) return;
    history.pushState({}, '', path);
    window.dispatchEvent(new PopStateEvent('popstate', { state: {} }));
  }

  // ---- Message listener (handshake) ----------------------------------------

  window.addEventListener('message', function (e) {
    // Only accept messages from the parent window
    if (e.source !== window.parent) return;

    if (e.data && e.data.type === 'ncfb:set-theme') {
      applyTheme(e.data.mode, e.source, replyTarget(e.origin));
    }
    if (e.data && e.data.type === 'ncfb:subscribe-routes') {
      subscribeRoutes(e.source, replyTarget(e.origin));
    }
    if (e.data && e.data.type === 'ncfb:navigate') {
      navigateTo(e.data.path);
    }

    if (e.data && e.data.type === 'ncfb:enable') {
      enable(e.source, replyTarget(e.origin));
    }
    if (e.data && e.data.type === 'ncfb:disable') {
      disable();
    }
    if (e.data && e.data.type === 'ncfb:edit-text' && enabled && typeof e.data.loc === 'string') {
      beginEdit(e.data.loc, e.data.nonce);
    }
    if (e.data && e.data.type === 'ncfb:cancel-edit-text') {
      if (editingEl) finishEdit(false);
    }
  });
})();

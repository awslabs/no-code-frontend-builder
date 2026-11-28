// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

(function () {
  'use strict';

  // One shared load: concurrent scan requests (page load + badge click) all
  // await the same promise instead of the second one failing with "loading".
  let axeReady = null;
  function loadScript() {
    return new Promise((resolve) => {
      const script = document.createElement('script');
      script.src = '/node_modules/axe-core/axe.min.js';
      script.onload = () => resolve(!!window.axe);
      script.onerror = () => resolve(false);
      document.head.appendChild(script);
    });
  }
  function ensureAxe() {
    if (window.axe) return Promise.resolve(true);
    if (!axeReady) {
      axeReady = import('/node_modules/axe-core/axe.min.js')
        .then(() => !!window.axe)
        .catch(() => false)
        .then((ok) => ok || loadScript())
        .then((ok) => { if (!ok) axeReady = null; return ok; });
    }
    return axeReady;
  }

  // The reply target for messages back to the embedding window. A parent
  // loaded from file:// (the packaged desktop shell) has the opaque origin
  // "null", which postMessage rejects as a target, so replies to it must use
  // "*". Replies are still addressed to the specific parent window only.
  function replyTarget(origin) {
    return origin === 'null' ? '*' : origin;
  }

  // Score like Lighthouse: the share of applicable rules that pass, with a
  // failing rule weighted by its impact (a critical failure counts as four
  // failed rules, serious three, moderate two, minor one). Per-element counts
  // are reported but do not multiply the penalty, so one low-contrast style
  // repeated across a page no longer zeroes the score.
  const RULE_WEIGHT = { critical: 4, serious: 3, moderate: 2, minor: 1 };
  function scoreOf(passes, violations) {
    const passed = passes.length;
    const failedWeight = violations.reduce((sum, v) => sum + (RULE_WEIGHT[v.impact] || 1), 0);
    if (passed + failedWeight === 0) return 100;
    return Math.round(100 * passed / (passed + failedWeight));
  }

  // axe refuses to start while a run is in flight, so requests are chained:
  // a click on the badge during the page-load scan waits for it, then runs.
  let chain = Promise.resolve();
  window.addEventListener('message', (e) => {
    if (e.source !== window.parent) return;
    if (!e.data || e.data.type !== 'ncfb:run-a11y') return;
    chain = chain.then(() => scan(e)).catch(() => {});
  });

  async function scan(e) {
    const path = location.pathname + location.search;

    const loaded = await ensureAxe();
    if (!loaded || !window.axe) {
      e.source?.postMessage({
        type: 'ncfb:a11y-results',
        path,
        error: 'axe-core failed to load',
      }, replyTarget(e.origin));
      return;
    }

    try {
      const results = await window.axe.run(document, {
        resultTypes: ['violations', 'passes'],
      });

      const violations = (results.violations || []).map((v) => ({
        id: v.id,
        impact: v.impact,
        description: v.description,
        help: v.help,
        helpUrl: v.helpUrl,
        nodes: v.nodes.length,
        targets: v.nodes.slice(0, 3).map((n) => n.target?.[0] || ''),
      }));
      const passes = results.passes || [];

      e.source?.postMessage({
        type: 'ncfb:a11y-results',
        path,
        score: scoreOf(passes, violations),
        passedRules: passes.length,
        violationCount: violations.length,
        violations,
      }, replyTarget(e.origin));
    } catch (err) {
      e.source?.postMessage({
        type: 'ncfb:a11y-results',
        path,
        error: String(err),
      }, replyTarget(e.origin));
    }
  }
})();

// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

const fs = require('node:fs');
const { parse } = require('./babel-parser.cjs');

function walk(node, visit) {
  if (!node || typeof node.type !== 'string') return;
  // Even JSX inside a template interpolation belongs to a string construction.
  if (node.type === 'TemplateLiteral' || visit(node) === false) return;
  for (const [key, value] of Object.entries(node)) {
    if (['loc', 'extra', 'comments', 'leadingComments', 'trailingComments', 'innerComments'].includes(key)) continue;
    if (Array.isArray(value)) value.forEach(child => walk(child, visit));
    else if (value && typeof value.type === 'string') walk(value, visit);
  }
}

function nameOf(node) {
  if (node?.type === 'JSXIdentifier' || node?.type === 'Identifier') return node.name;
  if (node?.type === 'JSXMemberExpression') return `${nameOf(node.object)}.${nameOf(node.property)}`;
  return null;
}

function attributes(open) {
  const attrs = new Map();
  for (const attr of open.attributes) {
    // Spreads and duplicates can override a literal at runtime.
    if (attr.type !== 'JSXAttribute' || attr.name.type !== 'JSXIdentifier'
        || attrs.has(attr.name.name)) return null;
    attrs.set(attr.name.name, attr.value);
  }
  return attrs;
}

function literalAt(ast, source, line, column, kind) {
  let result = null;
  walk(ast, node => {
    if (node.type !== 'JSXElement') return;
    const open = node.openingElement;
    if (open.loc.start.line !== line || open.loc.start.column !== column) return;
    const attrs = attributes(open);
    if (!attrs || open.name.type === 'JSXNamespacedName') return;
    let literal;
    if (kind === 'children') {
      if (attrs.has('children') || attrs.has('dangerouslySetInnerHTML')
          || node.children.length !== 1 || node.children[0].type !== 'JSXText') return;
      literal = node.children[0];
    } else if (kind === 'placeholder') {
      if (!['input', 'textarea'].includes(nameOf(open.name))) return;
      literal = attrs.get('placeholder');
      if (literal?.type !== 'StringLiteral') return;
    }
    if (!literal || !literal.value.trim()) return;
    // Babel uses UTF-16 offsets; Python edits UTF-8 bytes. Keep the conversion
    // here so astral characters before the tagged column cannot shift an edit.
    result = {
      start: Buffer.byteLength(source.slice(0, literal.start), 'utf8'),
      end: Buffer.byteLength(source.slice(0, literal.end), 'utf8'),
      value: literal.value,
    };
  });
  return result;
}

function expression(node) {
  return node?.type === 'JSXExpressionContainer' ? node.expression : node;
}

function componentOf(attrs) {
  const element = expression(attrs.get('element'));
  if (element?.type === 'JSXElement') return nameOf(element.openingElement.name);
  const component = expression(attrs.get('Component'));
  return component?.type === 'Identifier' ? component.name : null;
}

function joinRoute(parent, child) {
  const normalized = child.replace(/\/+/g, '/');
  if (normalized.startsWith('/')) {
    if (parent !== '/' && normalized !== parent && !normalized.startsWith(`${parent}/`)) return null;
    return normalized.replace(/\/$/, '') || '/';
  }
  return `${parent.replace(/\/$/, '')}/${normalized}`.replace(/\/$/, '') || '/';
}

function routesIn(ast) {
  const routes = [];

  function route(node, parent) {
    const attrs = attributes(node.openingElement);
    if (!attrs) return;
    const path = expression(attrs.get('path'));
    const indexValue = expression(attrs.get('index'));
    const index = attrs.has('index') && (indexValue === null
      || (indexValue?.type === 'BooleanLiteral' && indexValue.value));
    if (attrs.has('index') && !index
        && !(indexValue?.type === 'BooleanLiteral' && !indexValue.value)) return;
    if (attrs.has('path') && path?.type !== 'StringLiteral') return;
    if (index && attrs.has('path')) return;
    const resolved = path ? joinRoute(parent, path.value) : parent;
    if (resolved === null) return;

    // Children first makes an index/empty-path screen win over its layout when
    // callers deduplicate the flat API by URL.
    if (!index) node.children.forEach(child => childRoutes(child, resolved));
    if (path || index) routes.push({ path: resolved, component: componentOf(attrs) });
  }

  function childRoutes(node, parent) {
    if (node.type === 'JSXElement' && nameOf(node.openingElement.name) === 'Route') {
      route(node, parent);
    } else if (node.type === 'JSXFragment') {
      node.children.forEach(child => childRoutes(child, parent));
    } else if (node.type === 'JSXExpressionContainer') {
      // Literal JSX in braces is static; calls/maps/conditionals are not.
      childRoutes(node.expression, parent);
    }
  }

  walk(ast, node => {
    if (node.type === 'JSXElement' && nameOf(node.openingElement.name) === 'Route') {
      route(node, '/');
      return false;
    }
  });
  return routes;
}

const MAX_SOURCE_BYTES = 1024 * 1024;
const PARSE_OPTIONS = {
  sourceType: 'unambiguous',
  plugins: ['jsx', 'typescript'],
  errorRecovery: false,
  attachComment: false,
};

function parseSource(source) {
  if (typeof source !== 'string' || Buffer.byteLength(source, 'utf8') > MAX_SOURCE_BYTES) {
    throw new Error('Invalid source');
  }
  return parse(source, PARSE_OPTIONS);
}

let response;
try {
  const request = JSON.parse(fs.readFileSync(0, 'utf8'));
  if (request.operation === 'routes-batch') {
    if (!Array.isArray(request.sources)) throw new Error('Invalid batch');
    // Files are parsed one at a time and each AST is dropped before the next,
    // so memory tracks the largest file rather than the batch. A syntax error
    // in one file must not hide the routes found in the others.
    response = {
      ok: true,
      results: request.sources.map(source => {
        try {
          return { ok: true, routes: routesIn(parseSource(source)) };
        } catch {
          return { ok: false };
        }
      }),
    };
  } else {
    const ast = parseSource(request.source);
    if (request.operation === 'literal') {
      response = { ok: true, literal: literalAt(ast, request.source, request.line, request.column, request.kind) };
    } else if (request.operation === 'routes') {
      response = { ok: true, routes: routesIn(ast) };
    } else {
      throw new Error('Invalid operation');
    }
  }
} catch {
  // Never return source fragments or parser stack traces across the boundary.
  response = { ok: false, error: 'invalid_source' };
}
process.stdout.write(JSON.stringify(response));

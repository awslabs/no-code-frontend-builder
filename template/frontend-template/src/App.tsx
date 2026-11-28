// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { NavLink, Route, Routes } from 'react-router-dom'
import './index.css'

// Demo data belongs in ../data/*.json (one file per entity, e.g.
// ../data/customers.json) and is imported with
// `import customers from '../data/customers.json'` so it can be edited in
// the builder's Data panel without touching code.
function Home() {
  return (
    <section className="panel">
      <p className="eyebrow">Frontend starter</p>
      <h1>Start building your experience</h1>
      <p>
        Replace this starter with the pages, data, and interactions described
        in the project requirements.
      </p>
    </section>
  )
}

function About() {
  return (
    <section className="panel">
      <p className="eyebrow">Project details</p>
      <h1>Local-first prototype</h1>
      <p>This starter uses mocked data and runs entirely in the browser.</p>
    </section>
  )
}

export default function App() {
  return (
    <div className="app-shell">
      <header className="app-header">
        <strong>Generated Frontend</strong>
        <nav aria-label="Primary">
          <NavLink to="/">Home</NavLink>
          <NavLink to="/about">About</NavLink>
        </nav>
      </header>
      <main>
        <Routes>
          <Route path="/" element={<Home />} />
          <Route path="/about" element={<About />} />
        </Routes>
      </main>
    </div>
  )
}

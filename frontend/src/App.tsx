import { NavLink, Route, Routes } from 'react-router-dom'
import { Health } from './routes/Health'

export function App() {
  return (
    <>
      <header>
        <span className="brand">MigrationGuard</span>
        <nav aria-label="Main navigation">
          <NavLink to="/" end>Overview</NavLink>
          <NavLink to="/health">Service health</NavLink>
        </nav>
      </header>
      <main>
        <Routes>
          <Route path="/" element={<h1>MigrationGuard overview</h1>} />
          <Route path="/health" element={<Health />} />
          <Route path="*" element={<h1>Page not found</h1>} />
        </Routes>
      </main>
    </>
  )
}

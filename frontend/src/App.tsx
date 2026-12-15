import { NavLink, Route, Routes } from 'react-router-dom'
import { CredentialsScreen, InvitationScreen, RequireSession, SignOut } from './features/auth/screens'
import { SessionProvider, useSession } from './features/auth/session'
import { Projects } from './features/projects/Projects'
import { JobRoute } from './features/jobs/Jobs'
import { ReportRoute } from './features/reports/Report'
import { Health } from './routes/Health'

export function App() {
  return <SessionProvider><AppRoutes /></SessionProvider>
}

function AppRoutes() {
  const { session } = useSession()
  return (
    <>
      <header>
        <span className="brand">MigrationGuard</span>
        <nav aria-label="Main navigation">
          {session.status === 'ready' && <NavLink to="/" end>Overview</NavLink>}
          {session.status === 'ready' && <NavLink to="/projects">Projects</NavLink>}
          {session.status === 'ready' && <NavLink to="/dependencies">Dependencies</NavLink>}
          {session.status === 'ready' && <NavLink to="/migrations">Migrations and jobs</NavLink>}
          <NavLink to="/health">Service health</NavLink>
        </nav>
        {session.status === 'ready' && <SignOut />}
      </header>
      <main>
        <Routes>
          <Route element={<RequireSession />}>
            <Route path="/" element={<Overview />} />
            <Route path="/projects" element={<Projects />} />
            <Route path="/dependencies" element={<Projects view="dependencies" />} />
            <Route path="/migrations" element={<Projects view="migrations" />} />
            <Route path="/jobs/:jobId" element={<JobRoute />} />
            <Route path="/reports/:reportId" element={<ReportRoute />} />
          </Route>
          <Route path="/login" element={<CredentialsScreen key="login" />} />
          <Route path="/register" element={<CredentialsScreen key="register" register />} />
          <Route path="/invite" element={<InvitationScreen />} />
          <Route path="/health" element={<Health />} />
          <Route path="*" element={<h1>Page not found</h1>} />
        </Routes>
      </main>
    </>
  )
}

function Overview() {
  const { session } = useSession()
  if (session.status !== 'ready') return null
  const { email, memberships } = session.account
  return <>
    <h1>MigrationGuard overview</h1>
    <p className="account-email">{email}</p>
    <section className="organizations" aria-labelledby="organizations-title">
      <h2 id="organizations-title">Organizations</h2>
      {memberships.length ? <ul>
        {memberships.map(({ org_id, org_slug, role }) => <li key={org_id}>
          <NavLink to={`/projects?org=${encodeURIComponent(org_slug)}`}>{org_slug}</NavLink>
          <span>{role}</span>
        </li>)}
      </ul> : <p>You do not have any organization memberships yet.</p>}
      <NavLink to="/invite">Accept an invitation</NavLink>
    </section>
  </>
}

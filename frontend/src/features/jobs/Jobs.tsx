import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { ApiError } from '../../api/client'
import { jobHref, jobRequestMessage, jobs, reportHref } from '../../api/jobs'
import type { Job } from '../../api/jobs'
import { DataView, useInventoryData } from '../projects/data'

const pollInterval = 2_000
const pollWindow = 60_000
const stateLabel: Record<Job['state'], string> = {
  QUEUED: 'Queued', RUNNING: 'Running', COMPLETED: 'Completed', FAILED: 'Failed',
}

function retryDelay(header: string | undefined) {
  if (!header) return 5_000
  const delay = /^\d+$/.test(header) ? Number(header) * 1_000 : Date.parse(header) - Date.now()
  return Number.isNaN(delay) ? 5_000 : Math.max(pollInterval, delay)
}

export function JobHistory({ environment }: { environment: string }) {
  const load = useCallback((signal: AbortSignal) => jobs.list(environment, signal), [environment])
  const history = useInventoryData(load)
  return <section className="inventory-panel" aria-label="Analysis jobs">
    <h3>Analysis jobs</h3>
    {history.state.status === 'ready' && <button type="button" className="secondary-button"
      onClick={history.retry}>Refresh jobs</button>}
    <DataView {...history} label="analysis jobs">{rows => rows.length === 0 ? <p>No analysis jobs yet.</p> :
      <div className="inventory-table"><table aria-label="Analysis job history">
        <thead><tr><th>Job</th><th>Submitted</th><th>Status</th><th>Report</th></tr></thead>
        <tbody>{rows.map(job => <tr key={job.job_id}>
          <td><Link to={jobHref(job.job_id)}>{job.job_id}</Link></td>
          <td><time dateTime={job.created_at}>{new Date(job.created_at).toLocaleString()}</time></td>
          <td>{stateLabel[job.state]}</td>
          <td>{job.report_id && <Link to={reportHref(job.report_id)}>View report</Link>}</td>
        </tr>)}</tbody>
      </table></div>}
    </DataView>
  </section>
}

export function JobRoute() {
  const { jobId } = useParams()
  const [params] = useSearchParams()
  return jobId && <JobPage key={jobId} id={jobId} follow={params.get('follow') === '1'} />
}

function JobPage({ id, follow }: { id: string; follow: boolean }) {
  const navigate = useNavigate()
  const [job, setJob] = useState<Awaited<ReturnType<typeof jobs.get>>>()
  const [refresh, setRefresh] = useState(0)
  const [watch, setWatch] = useState<{ message: string; retry: boolean; error?: boolean }>()
  const [rerun, setRerun] = useState<{ pending: boolean; error?: string }>({ pending: false })
  const rerunRequest = useRef<AbortController | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    const deadline = Date.now() + pollWindow
    let timer: ReturnType<typeof setTimeout>
    const pause = () => setWatch({ message: 'Automatic updates paused. Check again for the latest status.', retry: true })

    function schedule(delay: number, rateLimited = false) {
      if (Date.now() + delay < deadline) {
        timer = setTimeout(read, delay)
        return
      }
      if (!rateLimited) { pause(); return }
      timer = setTimeout(() => setWatch({ message: 'You can check the job status again.', retry: true }),
        Math.min(delay, 2_147_483_647))
    }

    async function read() {
      if (Date.now() >= deadline) { pause(); return }
      try {
        const next = await jobs.get(id, AbortSignal.any([
          controller.signal, AbortSignal.timeout(Math.min(10_000, deadline - Date.now())),
        ]))
        if (controller.signal.aborted) return
        setJob(next)
        setWatch(undefined)
        if (next.state === 'QUEUED' || next.state === 'RUNNING') schedule(pollInterval)
        if (next.report_id && follow) navigate(reportHref(next.report_id), { replace: true })
      } catch (error) {
        if (controller.signal.aborted) return
        if (error instanceof ApiError && error.status === 429) {
          setWatch({ message: 'Status checks are rate limited. Waiting to check again.', retry: false })
          schedule(retryDelay(error.retryAfter), true)
        } else {
          setWatch({ message: jobRequestMessage(error, 'Could not check the job status.'), retry: true, error: true })
        }
      }
    }

    void read()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [follow, id, navigate, refresh])

  useEffect(() => () => rerunRequest.current?.abort(), [])

  async function startRerun() {
    if (rerunRequest.current) return
    const controller = new AbortController()
    rerunRequest.current = controller
    setRerun({ pending: true })
    try {
      const { job_id } = await jobs.rerun(id, controller.signal)
      if (!controller.signal.aborted) navigate(`${jobHref(job_id)}?follow=1`)
    } catch (error) {
      if (!controller.signal.aborted) {
        setRerun({ pending: false, error: jobRequestMessage(error, 'Could not confirm the rerun. Check job history before retrying.') })
      }
    } finally {
      rerunRequest.current = null
    }
  }

  return <div className="inventory-page">
    <h1>Analysis job</h1>
    <Link to="/migrations">Migrations and jobs</Link>
    {!job && !watch && <p role="status">Loading job…</p>}
    {job && <section className="inventory-panel" aria-label="Job details">
      <p role="status">{stateLabel[job.state]}{job.phase && <> · {job.phase}</>}</p>
      <dl className="environment-metadata">
        <div><dt>Job ID</dt><dd><code>{job.job_id}</code></dd></div>
        <div><dt>Worker attempt</dt><dd>{job.attempt}</dd></div>
        <div><dt>Last updated</dt><dd><time dateTime={job.updated_at}>{new Date(job.updated_at).toLocaleString()}</time></dd></div>
      </dl>
      {job.state === 'FAILED' && <p>Analysis failed. Review job history or rerun if your role allows it.</p>}
      {job.state === 'COMPLETED' && (job.report_id ? <p><Link to={reportHref(job.report_id)}>View report</Link></p> :
        <p>No report is available for this job. <button type="button" onClick={() => setRefresh(value => value + 1)}>Check again</button></p>)}
      {job.can_rerun && <button type="button" disabled={rerun.pending} onClick={() => { void startRerun() }}>
        {rerun.pending ? 'Requesting rerun…' : 'Rerun analysis'}
      </button>}
      {rerun.error && <p role="alert">{rerun.error}</p>}
    </section>}
    {watch && <p role={watch.error ? 'alert' : 'status'}>{watch.message}</p>}
    {watch?.retry && <button type="button" className="secondary-button" onClick={() => {
      setWatch(undefined)
      setRefresh(value => value + 1)
    }}>Retry status check</button>}
  </div>
}

export function ReportRoute() {
  const { reportId } = useParams()
  return reportId && <ReportPage key={reportId} id={reportId} />
}

function ReportPage({ id }: { id: string }) {
  const load = useCallback((signal: AbortSignal) => jobs.report(id, signal), [id])
  const report = useInventoryData(load)
  return <div className="inventory-page">
    <h1>Analysis report</h1>
    <DataView {...report} label="report">{row => <>
      <Link to={jobHref(row.job_id)}>Back to analysis job</Link>
      <dl className="environment-metadata">
        <div><dt>Verdict</dt><dd>{row.verdict}</dd></div>
        <div><dt>Highest severity</dt><dd>{row.max_severity}</dd></div>
        <div><dt>Rehearsal</dt><dd>{row.rehearsal}</dd></div>
      </dl>
    </>}</DataView>
  </div>
}

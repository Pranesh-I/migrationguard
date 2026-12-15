import { useCallback, useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { inventory } from '../../api/inventory'
import type { Environment, Snapshot } from '../../api/inventory'
import { jobHref, jobRequestMessage, jobs } from '../../api/jobs'
import { JobHistory } from '../jobs/Jobs'
import { DataView, useInventoryData } from '../projects/data'

const maxFiles = 32
const maxBytes = 256 * 1024
const sqlName = /^[a-z0-9_-][a-z0-9_.-]*\.sql$/i

function validateSelection(files: File[]) {
  if (!files.length || files.length > maxFiles) return `Select 1 to ${maxFiles} SQL files.`
  if (files.some(file => file.name.length > 255 || !sqlName.test(file.name) || !file.size)) {
    return 'Choose nonempty .sql files with plain filenames.'
  }
  if (new Set(files.map(file => file.name.toLowerCase())).size !== files.length) {
    return 'Every SQL file must have a unique name.'
  }
  if (files.reduce((total, file) => total + file.size, 0) > maxBytes) {
    return 'The SQL files must total 256 KiB or less.'
  }
}

async function readSql(file: File) {
  const bytes = await file.arrayBuffer()
  const sql = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bytes)
  if (!sql.trim() || sql.includes('\0')) throw new Error('Invalid SQL text')
  return { path: file.name, sql }
}

export function MigrationWorkspace({ environment, canUpload }: { environment: Environment; canUpload: boolean }) {
  return <section className="environment-workspace" aria-label={environment.name}>
    <h2>{environment.name}</h2>
    <p>Target database <code>{environment.target_key}</code></p>
    {canUpload ? <BaselineReview environment={environment} /> : <p>Migration uploads are unavailable in this scope.</p>}
    <JobHistory environment={environment.id} />
  </section>
}

function BaselineReview({ environment }: { environment: Environment }) {
  const load = useCallback((signal: AbortSignal) => inventory.snapshots(environment.id, signal), [environment.id])
  const snapshots = useInventoryData(load)
  return <section className="inventory-panel" aria-label="Migration upload">
    <h3>Upload migration</h3>
    {!environment.baseline_snapshot_id ? <p>Select a baseline in Projects before uploading a migration.</p> :
      <DataView {...snapshots} label="baseline snapshot">{rows => {
        const baseline = rows.find(row => row.id === environment.baseline_snapshot_id)
        return baseline ? <UploadForm key={baseline.id} environment={environment.id} baseline={baseline} /> :
          <p>The selected baseline is unavailable. Review the baseline in Projects.</p>
      }}</DataView>}
  </section>
}

function UploadForm({ environment, baseline }: { environment: string; baseline: Snapshot }) {
  const navigate = useNavigate()
  const [files, setFiles] = useState<File[]>([])
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string>()
  const [uploaded, setUploaded] = useState<{ id: string; key: string }>()
  const controller = useRef<AbortController | null>(null)
  useEffect(() => () => {
    controller.current?.abort()
    controller.current = null
  }, [])

  function move(index: number, offset: number) {
    setFiles(current => {
      const reordered = [...current]
      const destination = index + offset
      reordered[index] = current[destination]
      reordered[destination] = current[index]
      return reordered
    })
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (controller.current) return
    const problem = validateSelection(files)
    if (problem) { setError(problem); return }

    const request = new AbortController()
    controller.current = request
    setPending(true)
    setError(undefined)
    let migration = uploaded
    try {
      if (!migration) {
        const inputs = await Promise.all(files.map(readSql)).catch(() => null)
        if (request.signal.aborted) return
        if (!inputs) { setError('SQL files must contain nonempty UTF-8 text without NUL characters.'); return }
        const key = crypto.randomUUID()
        const { id } = await jobs.upload(environment, inputs, request.signal)
        if (request.signal.aborted) return
        migration = { id, key }
        setUploaded(migration)
      }
      const { job_id } = await jobs.submit(migration.id, baseline.id, migration.key, request.signal)
      if (!request.signal.aborted) navigate(`${jobHref(job_id)}?follow=1`)
    } catch (failure) {
      if (request.signal.aborted) return
      const message = jobRequestMessage(failure, 'The request could not be completed. Try again.')
      setError(migration ? `Files uploaded. Analysis could not be started. ${message}` : message)
    } finally {
      if (controller.current === request) {
        controller.current = null
        setPending(false)
      }
    }
  }

  return <form className="inventory-form migration-upload" onSubmit={submit}>
    <p>Baseline captured <time dateTime={baseline.created_at}>{new Date(baseline.created_at).toLocaleString()}</time>
      <br /><code>{baseline.sha256}</code></p>
    <fieldset disabled={pending}>
      <label>SQL files <input type="file" accept=".sql" multiple onChange={event => {
        const selection = Array.from(event.target.files ?? [])
        setFiles(selection)
        setUploaded(undefined)
        setError(selection.length ? validateSelection(selection) : undefined)
      }} /></label>
      {files.length > 0 && <>
        <p>Review the order in which the files will be analyzed.</p>
        <ol className="migration-files">{files.map((file, index) => <li key={index}>
          <span>{file.name}</span>{' '}
          <button type="button" className="secondary-button" disabled={index === 0 || !!uploaded}
            aria-label={`Move ${file.name} up`} onClick={() => move(index, -1)}>Move up</button>{' '}
          <button type="button" className="secondary-button" disabled={index === files.length - 1 || !!uploaded}
            aria-label={`Move ${file.name} down`} onClick={() => move(index, 1)}>Move down</button>
        </li>)}</ol>
      </>}
      <button disabled={!files.length || !!validateSelection(files)}>
        {pending ? 'Submitting…' : uploaded ? 'Retry analysis' : 'Upload and analyze'}
      </button>
    </fieldset>
    {error && <p role="alert" className="form-error">{error}</p>}
  </form>
}

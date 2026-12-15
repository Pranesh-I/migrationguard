import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, test, vi } from 'vitest'
import { ApiError } from '../src/api/client'
import { DataView, InventoryForm } from '../src/features/projects/data'

test('loading and failure are announced and retry works from the keyboard', async () => {
  const retry = vi.fn()
  const user = userEvent.setup()
  const view = render(<DataView label="projects" state={{ status: 'loading' }} retry={retry}>
    {() => <p>No projects yet.</p>}
  </DataView>)
  expect(screen.getByRole('status')).toHaveTextContent('Loading projects')

  view.rerender(<DataView label="projects" state={{ status: 'error', error: new ApiError(403) }} retry={retry}>
    {() => <p>No projects yet.</p>}
  </DataView>)
  expect(screen.queryByRole('status')).toBeNull()
  expect(screen.getByRole('alert')).toHaveTextContent('This action is unavailable')
  await user.tab()
  expect(screen.getByRole('button', { name: 'Retry projects' })).toHaveFocus()
  await user.keyboard('{Enter}')
  expect(retry).toHaveBeenCalledOnce()
})

test('a labeled field retains its value on validation failure and announces recovery', async () => {
  const save = vi.fn<(data: FormData) => Promise<void>>()
    .mockRejectedValueOnce(new ApiError(422))
    .mockResolvedValueOnce(undefined)
  const user = userEvent.setup()
  render(<InventoryForm label="Create project" onSave={save}>
    <label>Project slug <input name="slug" required /></label>
  </InventoryForm>)
  const input = screen.getByRole('textbox', { name: 'Project slug' })
  await user.type(input, 'shopsphere')
  await user.keyboard('{Enter}')
  expect(await screen.findByRole('alert')).toHaveTextContent('Check the entered values')
  expect(input).toHaveValue('shopsphere')

  await user.click(screen.getByRole('button', { name: 'Create project' }))
  expect(await screen.findByRole('status')).toHaveTextContent('Create project completed')
  expect(screen.queryByRole('alert')).toBeNull()
})

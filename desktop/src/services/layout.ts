import { api } from '../api'

/** `left_width`, `finecut_left_width`, and `finecut_single_width` are widths in pixels; null means default. */
export type WorkspaceLayout = {
  left_width: number | null
  finecut_left_width?: number | null
  finecut_single_width?: number | null
  projects_tasks_pinned: boolean
}

let cachedLayout: WorkspaceLayout | null = null
let inflightLayout: Promise<WorkspaceLayout> | null = null

export function getCachedWorkspaceLayout(): WorkspaceLayout | null {
  return cachedLayout
}

export function preloadWorkspaceLayout(): Promise<WorkspaceLayout> {
  if (cachedLayout) return Promise.resolve(cachedLayout)
  if (!inflightLayout) {
    inflightLayout = api<WorkspaceLayout>('/settings/workspace-layout')
      .then((layout) => {
        cachedLayout = layout
        return layout
      })
      .finally(() => {
        inflightLayout = null
      })
  }
  return inflightLayout
}

export const workspaceLayoutApi = {
  get: () =>
    api<WorkspaceLayout>('/settings/workspace-layout').then((layout) => {
      cachedLayout = layout
      return layout
    }),
  save: (leftWidth: number | null) => {
    if (cachedLayout) cachedLayout = { ...cachedLayout, left_width: leftWidth }
    return api<WorkspaceLayout>('/settings/workspace-layout', 'PUT', { left_width: leftWidth }).then((layout) => {
      cachedLayout = layout
      return layout
    })
  },
  saveFinecutLeftWidth: (leftWidth: number | null) => {
    if (cachedLayout) cachedLayout = { ...cachedLayout, finecut_left_width: leftWidth }
    return api<WorkspaceLayout>('/settings/workspace-layout', 'PUT', { finecut_left_width: leftWidth }).then((layout) => {
      cachedLayout = layout
      return layout
    })
  },
  saveFinecutSingleWidth: (singleWidth: number | null) => {
    if (cachedLayout) cachedLayout = { ...cachedLayout, finecut_single_width: singleWidth }
    return api<WorkspaceLayout>('/settings/workspace-layout', 'PUT', { finecut_single_width: singleWidth }).then((layout) => {
      cachedLayout = layout
      return layout
    })
  },
  saveProjectsTasksPinned: (pinned: boolean) => {
    if (cachedLayout) cachedLayout = { ...cachedLayout, projects_tasks_pinned: pinned }
    return api<WorkspaceLayout>('/settings/workspace-layout', 'PUT', { projects_tasks_pinned: pinned }).then((layout) => {
      cachedLayout = layout
      return layout
    })
  },
}

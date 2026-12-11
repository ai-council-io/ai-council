import { useState } from 'react'
import { useNavigate } from 'react-router'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { useCreateProject } from '../api/use-create-project'
import { useDirectories, type DirectoryEntry } from '../api/use-directories'
import { extractApiError } from '@/lib/api-errors'
import { toast } from 'sonner'
import { Loader2, Folder, FolderGit, ChevronRight, CornerLeftUp } from 'lucide-react'

interface CreateProjectDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
}

export function DirectoryPicker({
  selected,
  onSelect,
}: {
  selected: string
  onSelect: (path: string, name: string) => void
}) {
  const [subpath, setSubpath] = useState('')
  const { data, isLoading } = useDirectories(subpath)

  const handleNavigate = (dir: DirectoryEntry) => {
    // Strip "/projects/" prefix to get subpath
    const sub = dir.path.replace(/^\/projects\//, '')
    setSubpath(sub)
  }

  const handleGoUp = () => {
    const parts = subpath.split('/').filter(Boolean)
    parts.pop()
    setSubpath(parts.join('/'))
  }

  const handleSelect = (dir: DirectoryEntry) => {
    onSelect(dir.path, dir.name)
  }

  return (
    <div className="rounded-md border">
      {/* Current path */}
      <div className="flex items-center gap-1 border-b bg-muted/30 px-3 py-1.5 text-xs text-muted-foreground">
        <Folder className="h-3 w-3" />
        <span className="font-mono">/{subpath || ''}</span>
      </div>

      <div className="h-48 overflow-y-auto">
        {isLoading ? (
          <div className="flex items-center justify-center py-8">
            <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" />
          </div>
        ) : (
          <div className="py-1">
            {/* Go up button */}
            {subpath && (
              <button
                type="button"
                className="flex w-full items-center gap-2 px-3 py-1.5 text-sm hover:bg-accent/50 text-muted-foreground"
                onClick={handleGoUp}
              >
                <CornerLeftUp className="h-3.5 w-3.5" />
                <span>..</span>
              </button>
            )}

            {data?.directories.map((dir) => {
              const isSelected = dir.path === selected
              return (
                <div
                  key={dir.path}
                  className={`flex items-center gap-2 px-3 py-1.5 text-sm ${isSelected ? 'bg-accent text-accent-foreground' : 'hover:bg-accent/50'}`}
                >
                  {dir.has_git ? (
                    <FolderGit className="h-3.5 w-3.5 text-orange-500 shrink-0" />
                  ) : (
                    <Folder className="h-3.5 w-3.5 text-muted-foreground shrink-0" />
                  )}
                  <button
                    type="button"
                    className="flex-1 text-left truncate font-medium"
                    onClick={() => handleSelect(dir)}
                  >
                    {dir.name}
                  </button>
                  <button
                    type="button"
                    className="shrink-0 rounded p-0.5 hover:bg-muted"
                    onClick={() => handleNavigate(dir)}
                    title="Browse into"
                  >
                    <ChevronRight className="h-3.5 w-3.5 text-muted-foreground" />
                  </button>
                </div>
              )
            })}

            {!isLoading && data?.directories.length === 0 && (
              <div className="px-3 py-4 text-center text-xs text-muted-foreground">
                No subdirectories found
              </div>
            )}
          </div>
        )}
      </div>

      {/* Selected indicator */}
      {selected && (
        <div className="border-t bg-muted/30 px-3 py-1.5 text-xs">
          Selected: <span className="font-mono font-medium">{selected}</span>
        </div>
      )}
    </div>
  )
}

export function CreateProjectDialog({ open, onOpenChange }: CreateProjectDialogProps) {
  const navigate = useNavigate()
  const createProject = useCreateProject()

  const [name, setName] = useState('')
  const [selectedPath, setSelectedPath] = useState('')
  const [description, setDescription] = useState('')

  const resetForm = () => {
    setName('')
    setSelectedPath('')
    setDescription('')
  }

  const handleDirectorySelect = (path: string, dirName: string) => {
    setSelectedPath(path)
    if (!name) {
      setName(dirName)
    }
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()

    try {
      const project = await createProject.mutateAsync({
        name,
        // Empty selection → a code-less project (ADR-046); repositories
        // can be added later from the project's Repositories panel.
        ...(selectedPath ? { repository_url: selectedPath } : {}),
        description: description || undefined,
      })
      toast.success(`Project "${name}" created`)
      resetForm()
      onOpenChange(false)
      navigate(`/projects/${project.id}`)
    } catch (err) {
      // Show what the server said (a 409 names the project already holding
      // the repository, a 402 names the cap it reached) — the bare title alone
      // leaves the user with nothing to act on.
      toast.error('Could not create project', {
        description: extractApiError(err),
      })
      console.error(err)
    }
  }

  const isValid = name.trim().length > 0

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>New Project</DialogTitle>
          <DialogDescription>
            A project is a container of repositories. Pick a local directory
            to start with one, or create the project without code and add
            repositories later.
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={handleSubmit} className="space-y-4">
          <div className="space-y-2">
            <Label>Repository directory (optional)</Label>
            <DirectoryPicker
              selected={selectedPath}
              onSelect={handleDirectorySelect}
            />
            <p className="text-xs text-muted-foreground">
              Skip this to create the project without code — knowledge,
              conventions and chat work right away; add repositories later
              in the project's Repositories panel.
            </p>
          </div>

          <div className="space-y-2">
            <Label htmlFor="name">Project Name *</Label>
            <Input
              id="name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="my-project"
            />
          </div>

          <div className="space-y-2">
            <Label htmlFor="description">Description</Label>
            <Input
              id="description"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Optional description"
            />
          </div>

          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={!isValid || createProject.isPending}>
              {createProject.isPending && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
              {selectedPath ? 'Create Project' : 'Create without code'}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

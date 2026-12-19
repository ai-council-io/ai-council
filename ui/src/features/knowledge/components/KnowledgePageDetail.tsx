import type { Ref } from 'react'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { CopyToProjectDialog } from '@/features/transfer/components/CopyToProjectDialog'
import type { EntryDeletion, KnowledgePageModel } from '../lib/use-knowledge-page'
import { DetailPanel } from './DetailPanel'

interface PageProps {
  page: KnowledgePageModel
}

/**
 * The open entry, beside the list. It does not need the listing to hold the entry: a link names it
 * by its address, and another branch, a filter or a page not loaded yet are ordinary reasons the
 * listing cannot. Whether it is deleted is known from its card — the detail read does not say.
 */
export function EntryPane({ page, focusRef }: PageProps & { focusRef: Ref<HTMLDivElement> }) {
  const { selectedFqn, detail, editing, deletion, lifecycle } = page
  const card = selectedFqn ? page.listing.entryByFqn.get(selectedFqn) : undefined
  return (
    <div ref={focusRef} tabIndex={-1} className="h-full min-h-0 min-w-0">
      <DetailPanel
        detail={detail.detail}
        isLoading={detail.isLoading}
        pendingTitle={card?.title}
        isDeleted={!!card?.deleted_at}
        editing={page.canEdit && editing.editing}
        readOnly={!page.canEdit}
        isSaving={editing.isSaving}
        saveError={editing.saveError}
        error={detail.errorText}
        address={selectedFqn ?? undefined}
        onClose={editing.close}
        onStartEdit={editing.startEdit}
        onCancelEdit={editing.cancelEdit}
        onSave={editing.handleSave}
        onDelete={() => {
          if (selectedFqn) deletion.handleDelete(selectedFqn)
        }}
        onRestore={() => {
          if (selectedFqn) lifecycle.handleRestore(selectedFqn)
        }}
      />
    </div>
  )
}

/**
 * Knowledge has no permanent delete: an entry in the trash is offered Restore, never a second
 * "delete" that promised to drop it for good and only re-stamped its deletion time.
 */
export function DeleteConfirmation({ deletion }: { deletion: EntryDeletion }) {
  const { pendingDelete } = deletion
  return (
    <ConfirmDialog
      open={pendingDelete !== null}
      onOpenChange={(open) => {
        if (!open) deletion.dismiss()
      }}
      title="Delete this knowledge entry?"
      description={
        <>
          The <span className="font-medium text-foreground">{pendingDelete?.type}</span> entry will be moved to the
          trash and hidden from MCP tools and hooks.
        </>
      }
      itemHint="Knowledge entry"
      itemName={pendingDelete?.title}
      confirmLabel="Delete entry"
      reversibilityNote='You can restore it from the "Show deleted" view.'
      isPending={deletion.isPending}
      onConfirm={deletion.confirmDelete}
    />
  )
}

export function CopyDialog({ page }: PageProps) {
  const { copy } = page
  return (
    <CopyToProjectDialog
      open={copy.copyDialogOpen}
      onOpenChange={copy.setCopyDialogOpen}
      sourceProjectId={page.projectId}
      itemKind="knowledge"
      selectedFqns={Array.from(copy.selectedForCopy)}
      onCopied={copy.copied}
    />
  )
}

import { cn } from "@/lib/utils"

/** The one loading block. A span, so it can stand in for text inside a paragraph or a cell. */
function Skeleton({ className, ...props }: React.ComponentProps<"span">) {
  return <span data-slot="skeleton" className={cn("bg-muted block motion-safe:animate-pulse", className)} {...props} />
}

/** Rows that have not loaded, each the height of a table row, so the list lands where they were. */
function SkeletonRows({ rows = 5, className }: { rows?: number; className?: string }) {
  return (
    <div role="status" aria-label="Loading" aria-busy="true" className={className}>
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} aria-hidden className="flex h-10 items-center gap-6 border-b last:border-b-0">
          <Skeleton className={cn("h-3", ["w-2/5", "w-1/3", "w-1/2"][i % 3])} />
          <Skeleton className="ml-auto h-3 w-20" />
        </div>
      ))}
    </div>
  )
}

/** A page that has not loaded: its title, its intro line, then rows. */
function SkeletonPage({ rows = 8, title = true }: { rows?: number; title?: boolean }) {
  return (
    <div>
      {title && (
        <div aria-hidden className="mb-6">
          <Skeleton className="mb-3 h-8 w-64 max-w-full" />
          <Skeleton className="h-3 w-1/2" />
        </div>
      )}
      <SkeletonRows rows={rows} />
    </div>
  )
}

export { Skeleton, SkeletonRows, SkeletonPage }

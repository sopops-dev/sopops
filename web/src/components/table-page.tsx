import { useQuery } from "@tanstack/react-query";
import { Fragment, useState } from "react";
import { type PageParams, readPage } from "@/lib/api";
import { Button } from "./ui/button";
import { Pagination, PaginationContent, PaginationEllipsis, PaginationItem } from "./ui/pagination";

const PAGE_SIZE = 10;
type Result<T> = Promise<{ data?: T; error?: unknown; response?: Response }>;

/** Keep each page under the collection's query key so writes invalidate every cached page. */
export function useTablePage<T>(key: readonly unknown[], fetchPage: (params: PageParams) => Result<T>, enabled = true, refetchInterval?: number | false | ((updates: number) => number | false)) {
  const scope = JSON.stringify([key, enabled]);
  const [position, setPosition] = useState<{ scope: string; offset: number; previousTotal?: number }>({ scope, offset: 0 });
  const offset = position.scope === scope ? position.offset : 0;
  if (position.scope !== scope) setPosition({ scope, offset: 0 });
  const query = useQuery({
    queryKey: [...key, "page", offset, PAGE_SIZE],
    enabled,
    refetchInterval: typeof refetchInterval === "function" ? (q) => refetchInterval(q.state.dataUpdateCount) : refetchInterval,
    queryFn: () => readPage(fetchPage, { limit: PAGE_SIZE, offset, include_total: true }),
  });
  const current = offset / PAGE_SIZE + 1;
  const total = query.data ? query.data.total : position.scope === scope ? position.previousTotal : undefined;
  const last = total == null ? current + Number(query.data?.next != null) : Math.max(1, Math.ceil(total / PAGE_SIZE));
  const move = (page: number) => setPosition({ scope, offset: (page - 1) * PAGE_SIZE, previousTotal: total });
  if (total != null && current > last) move(last);

  const start = Math.max(1, Math.min(current - 2, last - 4));
  const numbers = new Set([1, last]);
  for (let page = start; page <= Math.min(last, start + 4); page++) numbers.add(page);
  const pages = [...numbers].sort((a, b) => a - b);
  const controls = enabled && (query.isSuccess || offset > 0 || total != null) ? (
    <Pagination aria-label="Table pages" className="my-3 flex-wrap items-center justify-end gap-1">
      {total != null && total > 0 && (
        <span className="text-muted-foreground mr-auto text-sm tabular-nums" aria-live="polite">
          {offset + 1} to {Math.min(offset + PAGE_SIZE, total)} of {total}
        </span>
      )}
      <PaginationContent className="max-w-full flex-wrap justify-end">
        <PaginationItem>
          <Button type="button" variant="outline" size="sm" disabled={current === 1} onClick={() => move(current - 1)}>Previous</Button>
        </PaginationItem>
        {pages.map((page, index) => (
          <Fragment key={page}>
            {index > 0 && page > pages[index - 1] + 1 && <PaginationItem><PaginationEllipsis /></PaginationItem>}
            <PaginationItem>
              <Button type="button" variant={page === current ? "secondary" : "outline"} size="sm" className="min-w-8 px-2 tabular-nums"
                aria-label={`Page ${page}`} aria-current={page === current ? "page" : undefined} onClick={() => move(page)}>
                {page}
              </Button>
            </PaginationItem>
          </Fragment>
        ))}
        <PaginationItem>
          <Button type="button" variant="outline" size="sm" disabled={query.data ? query.data.next == null : current >= last} onClick={() => move(current + 1)}>Next</Button>
        </PaginationItem>
      </PaginationContent>
    </Pagination>
  ) : null;
  return { ...query, data: query.data?.value, total, offset, pageSize: PAGE_SIZE, controls };
}

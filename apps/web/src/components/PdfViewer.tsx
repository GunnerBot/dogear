/**
 * Minimal PDF source viewer built on react-pdf (PDF.js). Renders a single page
 * from a URL and supports jumping to a page - the reference-following surface
 * for the split source view. Stub URLs are fine at this stage.
 */
import {useCallback, useEffect, useMemo, useRef, useState} from 'react';
import {Document, Page, pdfjs} from 'react-pdf';
import 'react-pdf/dist/Page/AnnotationLayer.css';
import 'react-pdf/dist/Page/TextLayer.css';
import {Icon} from './Icon';
import {locatePassage, type ItemRange} from './pdfHighlight';
import {pdfLoadOptions} from './pdfLoadOptions';
import styles from './PdfViewer.module.css';

// Serve the PDF.js worker from the installed package via Vite's URL handling,
// so no CDN dependency and the version always matches react-pdf's pdfjs.
pdfjs.GlobalWorkerOptions.workerSrc = new URL(
  'pdfjs-dist/build/pdf.worker.min.mjs',
  import.meta.url,
).toString();

/** Horizontal padding of `.canvas`, in px - kept in step with the stylesheet. */
const CANVAS_PADDING = 20;

export interface PdfViewerProps {
  /** URL of the PDF to render. */
  fileUrl: string;
  /** Human title shown in the toolbar. */
  title: string;
  /** 1-based page to display. */
  page: number;
  /**
   * Cited passage to indicate, if any. The viewer rings the page range and, when
   * `snippet` is given, locates that text in the page's text layer and paints a
   * highlighter mark over the exact passage, scrolling it into view.
   */
  highlight?: {page: number; endPage?: number; snippet?: string};
  /** Called when the user navigates to a different page. */
  onPageChange: (page: number) => void;
  /** Called when the viewer is dismissed. */
  onClose: () => void;
}

export function PdfViewer({
  fileUrl,
  title,
  page,
  highlight,
  onPageChange,
  onClose,
}: PdfViewerProps) {
  const [numPages, setNumPages] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Text runs of the page currently on screen, indexed as PDF.js hands them to
  // `customTextRenderer`; null until the text layer resolves.
  const [pageItems, setPageItems] = useState<string[] | null>(null);
  const pageRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLDivElement>(null);
  // Render the page at the panel's width so the cited page is readable whole -
  // a fixed width overflows the split panel and clips the margins.
  const [pageWidth, setPageWidth] = useState<number | null>(null);

  useEffect(() => {
    const el = canvasRef.current;
    if (!el) {
      return;
    }
    // `clientWidth` (not the observed content rect) so a vertical scrollbar is
    // already discounted and the page never overflows the panel.
    const observer = new ResizeObserver(() => {
      setPageWidth(Math.max(240, el.clientWidth - CANVAS_PADDING * 2));
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  // Clamp the requested page once we know the document length.
  useEffect(() => {
    if (numPages && page > numPages) {
      onPageChange(numPages);
    }
  }, [numPages, page, onPageChange]);

  // A new page (or document) means new text; drop the stale runs.
  useEffect(() => {
    setPageItems(null);
  }, [page, fileUrl]);

  const snippet = highlight?.snippet;
  // Per-item highlight ranges for the cited passage on the current page.
  const passage = useMemo(
    () => (snippet && pageItems ? locatePassage(pageItems, snippet) : null),
    [snippet, pageItems],
  );
  const rangeByItem = useMemo(() => {
    const map = new Map<number, ItemRange>();
    passage?.ranges.forEach((r) => map.set(r.item, r));
    return map;
  }, [passage]);

  // Wrap the matched slice of each text item in a <mark>; leaves other items
  // (and every item when there is no match) as plain, escaped text.
  const customTextRenderer = useMemo(
    () =>
      snippet
        ? ({str, itemIndex}: {str: string; itemIndex: number}) => {
            const range = rangeByItem.get(itemIndex);
            if (!range) {
              return escapeHtml(str);
            }
            return (
              escapeHtml(str.slice(0, range.start)) +
              `<mark class="${styles.mark}">` +
              escapeHtml(str.slice(range.start, range.end)) +
              '</mark>' +
              escapeHtml(str.slice(range.end))
            );
          }
        : undefined,
    [snippet, rangeByItem],
  );

  // Bring the highlighted passage into view once the marks are painted.
  const scrollToPassage = useCallback(() => {
    const mark = pageRef.current?.querySelector(`.${styles.mark}`);
    if (mark) {
      const reduce = window.matchMedia(
        '(prefers-reduced-motion: reduce)',
      ).matches;
      mark.scrollIntoView({block: 'center', behavior: reduce ? 'auto' : 'smooth'});
    }
  }, []);

  const goto = (next: number) => {
    if (!numPages) {
      return;
    }
    onPageChange(Math.min(Math.max(1, next), numPages));
  };

  // Whether the page on screen falls within the cited range.
  const citedEnd = highlight?.endPage ?? highlight?.page;
  const onCitedPage =
    highlight != null && page >= highlight.page && page <= citedEnd!;
  const citedLabel =
    highlight != null
      ? highlight.endPage && highlight.endPage > highlight.page
        ? `Cited p.${highlight.page}-${highlight.endPage}`
        : `Cited p.${highlight.page}`
      : '';

  return (
    <section className={styles.viewer} aria-label="Source viewer">
      <header className={styles.toolbar}>
        <span className={styles.title} title={title}>
          {title}
        </span>
        {highlight != null && (
          <span
            className={onCitedPage ? styles.citeBadgeActive : styles.citeBadge}
            title={onCitedPage ? undefined : 'Go to the cited page'}
          >
            {citedLabel}
          </span>
        )}
        <div className={styles.pager}>
          <input
            className={styles.pageInput}
            id="pdf-page"
            name="pdf-page"
            type="number"
            min={1}
            max={numPages ?? undefined}
            value={page}
            aria-label="Page number"
            onChange={(e) => {
              const value = Number(e.target.value);
              if (!Number.isNaN(value)) {
                goto(value);
              }
            }}
          />
          <span>/ {numPages ?? '-'}</span>
        </div>
        <button
          className={styles.closeButton}
          onClick={onClose}
          aria-label="Close source viewer"
          title="Close"
        >
          <Icon name="close" size={18} />
        </button>
      </header>

      <div className={styles.canvas} ref={canvasRef}>
        {error ? (
          <p className={`${styles.status} ${styles.error}`}>{error}</p>
        ) : (
          <Document
            file={fileUrl}
            options={pdfLoadOptions}
            onLoadSuccess={({numPages: n}) => {
              setNumPages(n);
              setError(null);
            }}
            onLoadError={(e) => setError(e.message)}
            loading={<p className={styles.status}>Loading document...</p>}
            error={
              <p className={`${styles.status} ${styles.error}`}>
                Could not load this document.
              </p>
            }
          >
            <div
              className={onCitedPage ? styles.pageCited : styles.page}
              ref={pageRef}
            >
              {/* Wait for the measured width: rendering at a guess and then
                  re-rendering cancels the in-flight text layer. */}
              {pageWidth !== null && (
                <Page
                  pageNumber={page}
                  width={pageWidth}
                  renderAnnotationLayer
                  renderTextLayer
                  customTextRenderer={customTextRenderer}
                  onGetTextSuccess={({items}) =>
                    setPageItems(
                      items.map((item) =>
                        'str' in item ? (item as {str: string}).str : '',
                      ),
                    )
                  }
                  onRenderTextLayerSuccess={scrollToPassage}
                />
              )}
            </div>
          </Document>
        )}
      </div>
    </section>
  );
}

const HTML_ESCAPES: Record<string, string> = {
  '&': '&amp;',
  '<': '&lt;',
  '>': '&gt;',
  '"': '&quot;',
};

/** Escape page text before it is set as innerHTML by the text layer. */
function escapeHtml(text: string): string {
  return text.replace(/[&<>"]/g, (char) => HTML_ESCAPES[char]);
}

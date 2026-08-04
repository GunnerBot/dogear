/**
 * Renders a streamed assistant answer as markdown, turning each inline
 * `[[cite:NODE_ID]]` marker into a clickable citation chip mapped to its
 * reference. A marker whose node has no reference renders as nothing.
 *
 * The marker->chip transform is a remark plugin (`remarkCitations`) that rewrites
 * markers into `cite:`-scheme link nodes; the `a` component override below maps
 * that scheme back to a chip. Markdown is sanitized by react-markdown's default
 * (raw HTML is not rendered), so answer text is safe to display.
 */
import {useMemo} from 'react';
import ReactMarkdown, {
  defaultUrlTransform,
  type Components,
} from 'react-markdown';
import type {PluggableList} from 'unified';
import type {Reference} from '../api';
import {Icon} from '../components/Icon';
import {CITE_SCHEME, remarkCitations, stripPartialMarker} from './chatCitations';
import styles from './AnswerMarkdown.module.css';

interface AnswerMarkdownProps {
  /** Answer markdown, including `[[cite:NODE_ID]]` markers. */
  content: string;
  /** References for this answer; markers resolve against these by node id. */
  references: Reference[];
  /** Id of the reference currently open in the viewer, to mark its chip. */
  activeReferenceId: string | null;
  /** Resolve a document's display name from the loaded library. */
  docNameFor: (documentId: string) => string;
  /** Open a reference in the split source viewer. */
  onOpenSource: (ref: Reference) => void;
  /** While true, a partial trailing marker is hidden so it never flashes raw. */
  streaming?: boolean;
}

export function AnswerMarkdown({
  content,
  references,
  activeReferenceId,
  docNameFor,
  onOpenSource,
  streaming,
}: AnswerMarkdownProps) {
  // A node id is only unique within a document - the engine numbers every tree
  // from "0000" - so one marker can resolve to several documents. Keep them all
  // (in the engine's order) and show a chip each rather than silently picking
  // one and attributing the claim to the wrong document.
  const byNode = useMemo(() => {
    const map = new Map<string, Reference[]>();
    for (const reference of references) {
      const group = map.get(reference.nodeId);
      if (group) {
        group.push(reference);
      } else {
        map.set(reference.nodeId, [reference]);
      }
    }
    return map;
  }, [references]);

  // Dedupe adjacent chips by cited source (document + page range) so different
  // node ids landing on the same page collapse to one chip; unresolved markers
  // fall back to their node id (they render as nothing anyway).
  const remarkPlugins = useMemo<PluggableList>(() => {
    const keyOf = (nodeId: string) => {
      const [ref] = byNode.get(nodeId) ?? [];
      return ref ? `${ref.documentId}|${ref.page}|${ref.endPage ?? ''}` : nodeId;
    };
    return [[remarkCitations, {keyOf}]];
  }, [byNode]);

  const components = useMemo<Components>(
    () => ({
      a({href, children, ...props}) {
        if (href && href.startsWith(CITE_SCHEME)) {
          const nodeId = decodeURIComponent(href.slice(CITE_SCHEME.length));
          const group = byNode.get(nodeId);
          if (!group) {
            return null; // Unmatched marker -> drop it.
          }
          return (
            <span className={styles.chipGroup}>
              {group.map((reference) => (
                <CitationChip
                  key={reference.id}
                  reference={reference}
                  name={
                    reference.documentName || docNameFor(reference.documentId)
                  }
                  active={reference.id === activeReferenceId}
                  onOpen={() => onOpenSource(reference)}
                />
              ))}
            </span>
          );
        }
        return (
          <a href={href} target="_blank" rel="noreferrer" {...props}>
            {children}
          </a>
        );
      },
    }),
    [byNode, activeReferenceId, docNameFor, onOpenSource],
  );

  const text = streaming ? stripPartialMarker(content) : content;

  return (
    <div className={styles.markdown}>
      <ReactMarkdown
        remarkPlugins={remarkPlugins}
        urlTransform={(url) =>
          url.startsWith(CITE_SCHEME) ? url : defaultUrlTransform(url)
        }
        components={components}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}

interface CitationChipProps {
  reference: Reference;
  name: string;
  active: boolean;
  onOpen: () => void;
}

/** Inline citation chip: source document + cited page, opens the passage. */
function CitationChip({reference, name, active, onOpen}: CitationChipProps) {
  return (
    <button
      type="button"
      className={active ? styles.chipActive : styles.chip}
      onClick={onOpen}
      title={
        reference.snippet
          ? `${name}, ${reference.label} - "${reference.snippet}"`
          : `${name}, ${reference.label}`
      }
      aria-label={`Open ${name}, ${reference.label}`}
    >
      <Icon name="sources" size={11} />
      <span className={styles.chipName}>{name}</span>
      <span className={styles.chipPage}>{reference.label}</span>
    </button>
  );
}

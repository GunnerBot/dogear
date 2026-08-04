/**
 * Running reasoning-trace panel and follow-up suggestion chips for the chat
 * answer, PageIndex-style.
 *
 * `TracePanel` shows the assistant's steps as they stream in (a subtle working
 * pulse on the latest step while running), grouped by source document. It stays
 * expanded while the answer streams and collapses to a one-line summary once the
 * answer lands; the user can toggle it either way. `FollowUps` renders the
 * suggested next questions as clickable chips that submit as a new turn.
 *
 * `FollowUps` is intentionally hook-free so it can be unit-tested by invoking it
 * as a plain function.
 */
import {useEffect, useRef, useState} from 'react';
import {Icon, type IconName} from '../components/Icon';
import {groupTraceSteps, summarizeTrace} from './chat';
import type {TraceStep} from '../api';
import styles from './TracePanel.module.css';

/** Icon per known trace-step kind; a neutral glyph for anything unrecognized. */
function traceIcon(type: string): IconName {
  switch (type) {
    case 'read_structure':
      return 'outline';
    case 'read_pages':
      return 'file';
    case 'thought':
      return 'search';
    default:
      return 'chat';
  }
}

interface TracePanelProps {
  steps: TraceStep[];
  /** True while the trace is still growing; drives the running state. */
  streaming: boolean;
}

export function TracePanel({steps, streaming}: TracePanelProps) {
  // Expanded while running, collapsed once the answer is in; the effect below
  // performs the one-time auto-collapse and the user can toggle freely after.
  const [open, setOpen] = useState(streaming);
  const wasStreaming = useRef(streaming);
  useEffect(() => {
    if (wasStreaming.current && !streaming) {
      setOpen(false);
    }
    wasStreaming.current = streaming;
  }, [streaming]);

  const groups = groupTraceSteps(steps);

  return (
    <section className={styles.panel} aria-label="Reasoning trace">
      <button
        type="button"
        className={styles.header}
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        <span
          className={streaming ? styles.headIconLive : styles.headIcon}
          aria-hidden="true"
        >
          <Icon name="search" size={15} />
        </span>
        <span className={styles.headText}>
          {streaming ? 'Reasoning' : summarizeTrace(steps)}
          {streaming && <span className={styles.ellipsis} aria-hidden="true" />}
        </span>
        <span
          className={open ? styles.chevronOpen : styles.chevron}
          aria-hidden="true"
        >
          <Icon name="chevron" size={14} />
        </span>
      </button>

      {open && (
        <ol className={styles.groups}>
          {groups.map((group, gi) => (
            <li key={gi} className={styles.group}>
              {group.document && (
                <div className={styles.groupHead}>
                  <Icon name="file" size={13} />
                  <span className={styles.groupName} title={group.document}>
                    {group.document}
                  </span>
                </div>
              )}
              <ul
                className={group.document ? styles.stepsIndented : styles.steps}
              >
                {group.steps.map((step, si) => {
                  // The very last step, while running, shows the working state.
                  const working =
                    streaming &&
                    gi === groups.length - 1 &&
                    si === group.steps.length - 1;
                  return (
                    <li
                      key={`${gi}-${si}`}
                      className={working ? styles.stepWorking : styles.step}
                    >
                      <span className={styles.stepIcon} aria-hidden="true">
                        <Icon name={traceIcon(step.type)} size={14} />
                      </span>
                      <span className={styles.stepLabel}>{step.label}</span>
                    </li>
                  );
                })}
              </ul>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}

interface FollowUpsProps {
  followUps: string[];
  /** Submit the picked question as the next turn. */
  onAsk: (question: string) => void;
  /** Disabled while another turn is streaming. */
  disabled?: boolean;
}

export function FollowUps({followUps, onAsk, disabled}: FollowUpsProps) {
  if (followUps.length === 0) {
    return null;
  }
  return (
    <div className={styles.followUps}>
      <div className={styles.followLabel}>
        <Icon name="chat" size={14} />
        Ask a follow-up
      </div>
      <div className={styles.followChips}>
        {followUps.map((q, i) => (
          <button
            key={i}
            type="button"
            className={styles.followChip}
            disabled={disabled}
            onClick={() => onAsk(q)}
          >
            {q}
            <span className={styles.followArrow} aria-hidden="true">
              <Icon name="send" size={13} />
            </span>
          </button>
        ))}
      </div>
    </div>
  );
}

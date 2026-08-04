import {describe, expect, it, vi} from 'vitest';
import type {ReactElement} from 'react';
import {FollowUps} from './TracePanel';

/** Flatten a React element tree into a list of its element nodes. */
function walk(node: unknown, out: ReactElement[] = []): ReactElement[] {
  if (Array.isArray(node)) {
    node.forEach((n) => walk(n, out));
    return out;
  }
  if (!node || typeof node !== 'object') {
    return out;
  }
  const el = node as ReactElement<{children?: unknown}>;
  out.push(el);
  walk(el.props?.children, out);
  return out;
}

describe('FollowUps (suggestion chips)', () => {
  it('renders one chip per follow-up', () => {
    const tree = FollowUps({followUps: ['Why?', 'How?'], onAsk: vi.fn()});
    const buttons = walk(tree).filter((el) => el.type === 'button');
    expect(buttons).toHaveLength(2);
  });

  it('submits the chip question as a new turn when clicked', () => {
    const onAsk = vi.fn();
    const tree = FollowUps({followUps: ['What drove revenue?'], onAsk});
    const button = walk(tree).find((el) => el.type === 'button');
    (button!.props as {onClick: () => void}).onClick();
    expect(onAsk).toHaveBeenCalledWith('What drove revenue?');
  });

  it('renders nothing when there are no follow-ups', () => {
    expect(FollowUps({followUps: [], onAsk: vi.fn()})).toBeNull();
  });
});

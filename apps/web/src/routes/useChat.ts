/**
 * Drives a single streaming chat turn: opens the SSE stream, folds events into
 * a live answer via the pure `reduceAnswer`, and exposes the running state so
 * the view can render tokens as they arrive.
 */
import {useCallback, useRef, useState} from 'react';
import {ApiError, streamChat, type ChatRequest} from '../api';
import {EMPTY_ANSWER, reduceAnswer, type StreamingAnswer} from './chat';

export interface UseChat {
  /** The live answer while a turn is in flight, else null. */
  answer: StreamingAnswer | null;
  /** True while tokens are still arriving. */
  streaming: boolean;
  /** Open a stream; resolves with the final answer (which may carry an error). */
  send: (req: ChatRequest) => Promise<StreamingAnswer>;
  /** Abort any in-flight stream and clear the live answer. */
  reset: () => void;
}

export function useChat(): UseChat {
  const [answer, setAnswer] = useState<StreamingAnswer | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const send = useCallback(async (req: ChatRequest): Promise<StreamingAnswer> => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    let state = EMPTY_ANSWER;
    setAnswer(state);
    try {
      for await (const event of streamChat(req, {signal: controller.signal})) {
        state = reduceAnswer(state, event);
        setAnswer(state);
        if (state.done) {
          break;
        }
      }
    } catch (err) {
      if (controller.signal.aborted) {
        return {...state, done: true};
      }
      state = {...state, error: errorMessage(err), done: true};
      setAnswer(state);
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = null;
      }
    }
    return state;
  }, []);

  const reset = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    setAnswer(null);
  }, []);

  return {answer, streaming: answer !== null && !answer.done, send, reset};
}

function errorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    return err.message;
  }
  return 'The answer stream failed. Please try again.';
}
